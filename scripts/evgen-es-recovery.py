#!/usr/bin/env python3
"""Read the events every earlier attempt of an EVGEN Event Service task left
unread, one new attempt over each unread segment of each file
(swf_epicprod/evgen_es.py, recovery; docs/NERSC_PERLMUTTER.md, EVGEN input in
production). A segment is what the attempts of the PCS task leave of each file's
catalog event count: events PanDA has not credited, that no available output
file holds by its job's filed record, and that no running attempt was given
(pcs/earlier_tries.py, spans_taken). Events PanDA credited whose file is lost
are not among them. A segment already carried by an attempt is not submitted again,
nor one with events in a recorded file that is not in the catalog: its
registration may still be owed.

Run in the monitor Django environment with the testbed venv and ~/.env:

    evgen-es-recovery.py <composed task name> [--dry-run]
    evgen-es-recovery.py <composed task name> --by swf-1 --reason TEXT [--only LFN:OFFSET] [--limit N]

--dry-run   lists each segment and its PanDA spec; submits nothing (the default without --by)
--only      submits the one segment of that file at that zero-based offset
--limit     submits at most N segments
--remake    also takes the segments with uncredited events in recorded files that
            are not in the catalog, once those files are known to be lost
"""
import argparse
import json
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django
django.setup()

from types import SimpleNamespace

from pcs import services
from pcs.commands import build_evgen_task_params, sample_since
from pcs.earlier_tries import events_within, spans_taken
from pcs.models import ProdTask
from swf_epicprod import evgen_es

SPEC_KEYS = ('inputDataset', 'inputFiles', 'nFilesPerJob', 'nEventsPerInputFile', 'nEventsPerJob',
             'nJobs', 'nEvents', 'fineGrainedRangeEvents')


def carried(task):
    """``{(file, offset)}`` of the segments earlier recovery attempts carry."""
    out = set()
    for meta in (task.panda_tasks.filter(try_number__gte=sample_since(task))
                 .values_list('metadata', flat=True)):
        es = (meta or {}).get('event_service') or {}
        if 'input_offset' in es:
            out.add((es['input_files'][0], es['input_offset']))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('task', help="the task's composed name")
    parser.add_argument('--by')
    parser.add_argument('--reason')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--only', metavar='LFN:OFFSET')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--remake', action='store_true')
    args = parser.parse_args()
    submit = bool(args.by) and not args.dry_run
    if submit and not args.reason:
        parser.error('--by needs --reason')
    task = ProdTask.objects.get(name=args.task)
    try:
        taken, owed = spans_taken(task)
        shapes = evgen_es.recovery(task, taken)
    except (ValueError, services.ServiceError) as exc:
        raise SystemExit(str(exc))
    done = carried(task)
    pending = [s for s in shapes if (s['input_files'][0], s['input_offset']) not in done]
    print(f'{args.task}: {len(shapes)} unread segments, {sum(s["events"] for s in shapes):,} events; '
          f'{len(shapes) - len(pending)} already carried')
    ready = []
    for shape in pending:
        lfn, offset = shape['input_files'][0], shape['input_offset']
        waiting = events_within(owed.get(lfn, []), offset, shape['events'])
        if waiting:
            print(f'{lfn} from {offset:,}: {waiting:,} of its {shape["events"]:,} events are in recorded files '
                  f'that are not in the catalog' + ('' if args.remake else '; left out (--remake takes it)'))
        if args.remake or not waiting:
            ready.append(shape)
    pending = ready
    if args.only:
        lfn, _, offset = args.only.rpartition(':')
        pending = [s for s in pending if s['input_files'][0] == lfn and s['input_offset'] == int(offset)]
        if not pending:
            raise SystemExit(f'{args.task}: no pending segment {args.only}')
    if submit and pending:
        from pcs.commands import pinned_site
        if pinned_site(task) == 'NERSC_Perlmutter_epic_es':
            # Image admission reads the launcher's report, which refreshes only
            # while something reads it (NERSC_PERLMUTTER.md, Admission).
            from swf_epicprod.perlmutter_pilots import capability
            capability(refresh=True)
            if capability().get('mode') != 'bound':
                raise SystemExit('The Perlmutter launcher report is stale and this tree cannot store its '
                                 'refresh (a development tree never writes cached products): refresh it '
                                 'from the deployed monitor (the page\'s Update) and run again within 15 minutes')
    for shape in pending[:args.limit] if args.limit else pending:
        where = f'{shape["input_files"][0]} from {shape["input_offset"]:,}, {shape["events"]:,} events'
        if not submit:
            spec = build_evgen_task_params(task, panda_tasks=SimpleNamespace(metadata={'event_service': shape}))
            print(where, json.dumps({k: spec.get(k) for k in SPEC_KEYS}, default=str))
            continue
        attempt = services.prodtask_submit_tail(task=task, event_service=shape, changed_by=args.by,
                                                source='evgen_es_recovery')
        print(f'{where}: queued as {attempt.task_name}; reason: {args.reason}')


if __name__ == '__main__':
    main()
