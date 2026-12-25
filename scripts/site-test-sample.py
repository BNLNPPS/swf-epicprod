#!/usr/bin/env python3
"""site-test-sample.py: a particle-gun sample for a queue's Event Service canary.

An Event Service canary runs the first events of a gun sample with a
registered generation plan (site-canary docs/IMPLEMENTATION.md, Payload
canaries), and its task passes the same image admission as production. The
sample is therefore made anew when the campaign moves to a release the
queue's pilots now serve (docs/NERSC_PERLMUTTER.md, Campaign image).

Composes the sample from the current campaign's edition of the feeders' gun
task (swf_epicprod.google_production.reserve) in the queue's production
shape, marks it a test so that no campaign counts it
(scripts/mark-test-sample.py), and registers its generation plan. Submits
nothing. Prints the composed task name for swf-monitor
scripts/canary-probe-config.py --payload-task. Dry run by default.

    cd /data/wenauseic/github/swf-monitor/src
    ../../swf-testbed/.venv/bin/python ../../swf-epicprod/scripts/site-test-sample.py \\
        NERSC_Perlmutter_epic_es --events 100000 --by NAME --reason TEXT --decision-ref REF [--apply]
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, os.environ.get('SWF_MONITOR_SRC', str(HERE.parents[1] / 'swf-monitor' / 'src')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django  # noqa: E402
django.setup()

from swf_epicprod.gke_pilots import settings as gke_settings  # noqa: E402
from swf_epicprod.google_production import register_plan, reserve, source_task  # noqa: E402
from swf_epicprod.production_es import feeder_shape  # noqa: E402

PREFIX = 'cES'
MARKER = 'site_test'


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('queue')
    ap.add_argument('--events', type=int, default=100000,
                    help="the sample's planned events, at least the canary's")
    ap.add_argument('--by', required=True, help='who makes it')
    ap.add_argument('--reason', required=True, help='why, recorded on the sample')
    ap.add_argument('--decision-ref', required=True)
    ap.add_argument('--apply', action='store_true', help='write; without this nothing is written')
    args = ap.parse_args()
    shape = dict(feeder_shape(args.queue), events_per_job=args.events)
    source = source_task()
    plan = {'queue': args.queue, 'source': source.composed_name, 'events': args.events,
            'image': source.get_effective_config().get('container_image')}
    if not args.apply:
        print(json.dumps(dict(plan, applied=False)))
        return 0
    task = reserve(PREFIX, args.events, shape, args.queue, MARKER, args.decision_ref)
    subprocess.run([sys.executable, str(HERE / 'mark-test-sample.py'), '--by', args.by,
                    '--reason', args.reason, '--apply', task.composed_name],
                   check=True, stdout=subprocess.DEVNULL)
    task.refresh_from_db()
    register_plan(task, gke_settings()['proxy'], MARKER)
    print(json.dumps(dict(plan, applied=True, task=task.composed_name)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
