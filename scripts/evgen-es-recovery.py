#!/usr/bin/env python3
"""Read the events every earlier attempt of an EVGEN Event Service task left
unread, one new attempt over each unread segment of each file
(swf_epicprod/evgen_es.py, recovery; docs/NERSC_PERLMUTTER.md, EVGEN input in
production). A segment is what is left of each file's catalog event count once
these are taken off (pcs/earlier_tries.py, spans_taken): events PanDA has
credited, events an available output file holds, and events given to an attempt
that still runs or is still to be sent. Two more are left out and printed:

- events made whose file is not there. It may yet be registered; --remake
  takes them once it is known to be lost;
- events that may be in a file no job record accounts for. They stay out until
  that file has left the dataset.

Run in the monitor Django environment with the testbed venv and ~/.env:

    evgen-es-recovery.py <composed task name> [--dry-run]
    evgen-es-recovery.py <composed task name> --by swf-1 --reason TEXT [--only LFN:OFFSET] [--limit N]

--dry-run   lists each segment and its PanDA spec; submits nothing (the default without --by)
--only      submits the one segment of that file at that zero-based offset
--limit     submits at most N segments
--remake    also takes the events made, credited or not, whose file is not there
"""
import argparse
import json
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django
django.setup()

from types import SimpleNamespace

from pcs import services
from pcs.commands import build_evgen_task_params
from pcs.earlier_tries import spans_taken, total
from pcs.models import ProdTask
from swf_epicprod import evgen_es

SPEC_KEYS = ('inputDataset', 'inputFiles', 'nFilesPerJob', 'nEventsPerInputFile', 'nEventsPerJob',
             'nJobs', 'nEvents', 'fineGrainedRangeEvents')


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
        found = spans_taken(task, remake=args.remake)
        pending = evgen_es.recovery(task, found.taken)
    except (ValueError, services.ServiceError) as exc:
        raise SystemExit(str(exc))
    print(f'{args.task}: {len(pending)} segments to read, {sum(s["events"] for s in pending):,} events')
    if found.given:
        print(f'left out: {total(found.given):,} events given to attempts that run or are still to be sent '
              f'(tries {", ".join(map(str, found.open))})')
    if found.owed:
        print(f'{"taken" if args.remake else "left out"}: {total(found.owed):,} events made whose file is not there'
              + ('' if args.remake else ' (--remake takes them, once it is known to be lost)'))
    if found.unexplained:
        print(f'left out: {total(found.doubt):,} events that may be in {len(found.unexplained)} files no job record '
              f'accounts for (first {found.unexplained[0]})')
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
