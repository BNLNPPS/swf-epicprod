#!/usr/bin/env python3
"""Read the events every earlier attempt of an EVGEN Event Service task left
unread, one new attempt over each unread segment of each file
(swf_epicprod/evgen_es.py, recovery; docs/NERSC_PERLMUTTER.md, EVGEN input in
production). A segment is what is left of each file's catalog event count once
these are taken off (pcs/earlier_tries.py, spans_taken): events PanDA has
credited, events an available output file holds, and events given to an attempt
that still runs or is still to be sent. Three more are left out and printed:

- events made whose file is not there. It may yet be registered; --remake
  takes them once it is known to be lost;
- events that may be in a file its job's record does not account for. They
  stay out until that file has left the dataset, or, where it has no replica,
  with --remake;
- fatal events: they failed the same way every time (EPICPROD_PAYLOAD.md), so a
  new attempt over them would most likely fail as well. --fatal takes them, for
  example once a release has the crash fixed.

Run in the monitor Django environment with the testbed venv and ~/.env:

    evgen-es-recovery.py <composed task name> [--remake] [--fatal]
    evgen-es-recovery.py <composed task name> --by swf-1 --reason TEXT [--only LFN:OFFSET] [--limit N] [--remake]
                         [--fatal]

Without --by, or with --dry-run, it lists each segment and its PanDA spec and
submits nothing. One run at a time submits for a task.

--only      submits the one segment of that file at that zero-based offset
--limit     submits at most N segments
--remake    also takes the events made, credited or not, whose file is not there
--fatal     also takes the events that failed the same way every time
"""
import argparse
import json
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django
django.setup()

from types import SimpleNamespace

from django.db import Error as DatabaseError, connection

from pcs import services
from pcs.commands import build_evgen_task_params
from pcs.earlier_tries import less, spans_taken, total
from pcs.models import ProdTask
from swf_epicprod import evgen_es

SPEC_KEYS = ('inputDataset', 'inputFiles', 'nFilesPerJob', 'nEventsPerInputFile', 'nEventsPerJob',
             'nJobs', 'nEvents', 'fineGrainedRangeEvents')
LOCK = 73728    # the advisory locks of this script, one a task
MOST = 20       # names or ranges printed of one kind


def at_least_one(text):
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f'{number} is no number of segments')
    return number


def segment(text):
    """LFN:OFFSET, the offset as this script prints it or plain."""
    lfn, _, offset = text.rpartition(':')
    offset = offset.replace(',', '')
    if not lfn or not offset.isdigit():
        raise argparse.ArgumentTypeError(f'{text} is not LFN:OFFSET')
    return lfn, int(offset)


def listing(lines):
    for line in lines[:MOST]:
        print(f'    {line}')
    if len(lines) > MOST:
        print(f'    and {len(lines) - MOST:,} more')


def ranges(part):
    """The events of a {input file: spans}, one-based, a line each."""
    return [f'{name} events {first:,} to {last:,}' for name, spans in sorted(part.items()) for first, last in spans]


def report(found, remake, fatal=False):
    """What is left out, and why."""
    if found.open:
        print(f'left out: {total(found.given):,} events given to attempts that run or are still to be sent')
        listing([f'try {number}: PanDA task {jedi}' if jedi else
                 f'try {number}: not in PanDA' + (f', made {made:%Y-%m-%d %H:%M} UTC' if made else '')
                 for number, jedi, made in found.open])
    if found.owed:
        kept = total(found.owed) - total(less(found.owed, found.doubt))
        print(f'{"taken" if remake else "left out"}: {total(found.owed):,} events made whose file is not there'
              + ('' if not remake else f', but for {kept:,} that may be in the files below' if kept else '')
              + ('' if remake else ' (--remake takes them, once it is known to be lost)'))
        listing(ranges(found.owed))
        listing([f'of {name}' for name in found.lost])
    if found.unexplained:
        print(f'left out: {total(found.doubt):,} events that may be in {len(found.unexplained):,} files their jobs\' '
              'records do not account for (NERSC_PERLMUTTER.md, EVGEN input in production)')
        listing([f'try {number}, job {job or "unknown"}: {name}' for name, number, job in found.unexplained])
    if found.fatal:
        print(f'{"taken" if fatal else "left out"}: {total(found.fatal):,} events that failed the same way every time'
              + ('' if fatal else ' (--fatal takes them, once what makes them fail is fixed)'))
        listing(ranges(found.fatal))
    if found.unsent:
        print(f'never reached PanDA, nothing left out: tries {", ".join(map(str, found.unsent))}')
    if found.unlisted:
        print('PanDA no longer says what it credited to the aborted tries '
              f'{", ".join(map(str, found.unlisted))}: events of theirs that no file and no record names are offered')


def refresh_launcher_report():
    """Image admission reads the launcher's report, which refreshes only while
    something reads it (NERSC_PERLMUTTER.md, Admission)."""
    from swf_epicprod.perlmutter_pilots import capability
    capability(refresh=True)
    if capability().get('mode') != 'bound':
        raise SystemExit('The Perlmutter launcher report is stale and this tree cannot store its '
                         'refresh (a development tree never writes cached products): refresh it '
                         'from the deployed monitor (the page\'s Update) and run again within 15 minutes')


def run(args, submit):
    task = ProdTask.objects.get(name=args.task)
    if submit:
        # Two runs at once would each offer what the other is submitting. Held
        # until this process ends.
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s, %s)', [LOCK, task.pk])
            if not cursor.fetchone()[0]:
                raise SystemExit(f'{args.task}: another run is submitting for this task')
    found = spans_taken(task, remake=args.remake, fatal=args.fatal)
    pending = evgen_es.recovery(task, found.taken)
    print(f'{args.task}: {len(pending)} segments to read, {sum(s["events"] for s in pending):,} events')
    report(found, args.remake, args.fatal)
    if args.only:
        lfn, offset = args.only
        pending = [s for s in pending if s['input_files'][0] == lfn and s['input_offset'] == offset]
        if not pending:
            raise SystemExit(f'{args.task}: no pending segment {lfn}:{offset}')
    if submit and pending:
        from pcs.commands import pinned_site
        if pinned_site(task) == 'NERSC_Perlmutter_epic_es':
            refresh_launcher_report()
    queued = 0
    for shape in pending[:args.limit]:
        where = f'{shape["input_files"][0]} from {shape["input_offset"]:,}, {shape["events"]:,} events'
        if not submit:
            spec = build_evgen_task_params(task, panda_tasks=SimpleNamespace(metadata={'event_service': shape}))
            print(where, json.dumps({k: spec.get(k) for k in SPEC_KEYS}, default=str))
            continue
        try:
            attempt = services.prodtask_submit_tail(task=task, event_service=shape, changed_by=args.by,
                                                    source='evgen_es_recovery')
        except (ValueError, services.ServiceError, DatabaseError) as exc:
            raise SystemExit(f'{where}: not queued: {exc}\n{queued} segments were queued before it; '
                             'a further run offers the rest')
        queued += 1
        print(f'{where}: queued as {attempt.task_name}; reason: {args.reason}')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('task', help="the task's composed name")
    parser.add_argument('--by')
    parser.add_argument('--reason')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--only', metavar='LFN:OFFSET', type=segment)
    parser.add_argument('--limit', type=at_least_one)
    parser.add_argument('--remake', action='store_true')
    parser.add_argument('--fatal', action='store_true')
    args = parser.parse_args()
    submit = bool(args.by) and not args.dry_run
    if submit and not args.reason:
        parser.error('--by needs --reason')
    try:
        run(args, submit)
    except ProdTask.DoesNotExist:
        raise SystemExit(f'{args.task}: no such task')
    except (ValueError, services.ServiceError, DatabaseError) as exc:
        raise SystemExit(f'{args.task}: {exc}')


if __name__ == '__main__':
    main()
