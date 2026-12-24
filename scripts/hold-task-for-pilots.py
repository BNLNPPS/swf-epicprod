#!/usr/bin/env python3
"""Hold a test task until its own bound pilots are running
(docs/NATIVE_PILOT_CANARY.md, OSG Event Service test).

Task binding keeps a test pilot to its task but does not keep other pilots
from the task's jobs. `pause` waits for the task to appear in JEDI and
queues its pause with the operations agent; `resume` waits until --pilots
of the cohort --tag run on osgsub01, then queues the resume, so the first
pilots to ask are the bound ones. Run with the deployed monitor's Python:

    /opt/swf-monitor/current/.venv/bin/python scripts/hold-task-for-pilots.py pause --task 42400
    ... submit-native-cohort.py --task 42400 --tag TAG --submit   (on osgsub01)
    /opt/swf-monitor/current/.venv/bin/python scripts/hold-task-for-pilots.py resume --task 42400 --tag TAG --pilots 3
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

DEPLOYED = Path('/opt/swf-monitor/current/src')
HARVESTER = Path(__file__).resolve().parents[2] / 'distcomp-services/bin/on_harvester.py'


def running(tag):
    out = subprocess.run([sys.executable, str(HARVESTER), 'osgsub01',
                          f"condor_q -allusers -constraint 'EpicprodNative == \"{tag}\"' -af JobStatus"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        print('condor_q: ' + out.stderr.strip()[-200:], flush=True)
    return out.stdout.split().count('2')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('operation', choices=['pause', 'resume'])
    ap.add_argument('--task', type=int, required=True)
    ap.add_argument('--tag', help='resume: the cohort tag of the bound pilots')
    ap.add_argument('--pilots', type=int, default=1, help='resume: how many must be running')
    ap.add_argument('--by', default='swf-1', help='who asks, on the operation record')
    ap.add_argument('--wait', type=int, default=1800, help='seconds before giving up')
    args = ap.parse_args()
    if args.operation == 'resume' and not args.tag:
        ap.error('resume needs --tag')
    sys.path.insert(0, str(DEPLOYED))
    os.chdir(DEPLOYED)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')
    import django
    django.setup()
    from django.db import connections
    from monitor_app.panda.operations import PandaTaskOperationError, queue_task_operation
    from monitor_app.panda.queries import get_task_operation_targets
    end = time.time() + args.wait
    while time.time() < end:
        if args.operation == 'pause':
            ready, why = True, 'held until the bound test pilots run'
        else:
            n = running(args.tag)
            ready, why = n >= args.pilots, f'{n} bound test pilots of {args.tag} running'
        target = get_task_operation_targets([args.task]) if ready else None
        connections['panda'].close()
        if target:
            try:
                result = queue_task_operation(task=target[0], operation=args.operation, requested_by=args.by,
                                              source='manual', evidence={'reason': why},
                                              site='BNL_OSG_PanDA_1', reason=f'Test task: {why}')
            except PandaTaskOperationError as error:
                # an earlier operation on the task still under way, as its own pause
                print(time.strftime('%H:%M:%S'), args.operation, args.task, f'refused, asked again: {error}', flush=True)
                time.sleep(15)
                continue
            print(time.strftime('%H:%M:%S'), args.operation, args.task, 'queued:', result, flush=True)
            return 0
        time.sleep(5 if args.operation == 'pause' else 15)
    print(f'gave up after {args.wait} s: {args.operation} {args.task} not queued')
    return 1


if __name__ == '__main__':
    sys.exit(main())
