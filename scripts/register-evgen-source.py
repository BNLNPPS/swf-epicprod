#!/usr/bin/env python3
"""register-evgen-source.py — name the registered dataset on imported EVGEN records.

A task runs from its registered EVGEN input only when its EVGEN-stage record
names that dataset: ``metadata.source`` of kind ``rucio`` with its ``did``
(swf_epicprod/evgen_es.py, ``registered_input``). A record imported from the
request CSV carries kind ``csv_manifest`` and no ``did``, also when the
assimilation has matched it to its Rucio dataset, so the front cannot start
its task on a queue that reads registered inputs.

For each task named, this writes the matched dataset into the record's source.
The location, the generator release and the Rucio match stay as they are. A
task is refused unless its tags name one EVGEN record, the record is an
imported one matched to one dataset, the dataset's path is the record's own
location, and a disk copy is complete. The identity history records each
change under the actor and reason. Dry run by default; ``--apply`` writes.

    cd /data/wenauseic/github/swf-monitor/src
    ../../swf-testbed/.venv/bin/python ../../swf-epicprod/scripts/register-evgen-source.py \\
        --by NAME --reason TEXT <task composed name> ... [--apply]
"""
import argparse
import json
import os
import sys

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.environ.get('SWF_MONITOR_SRC',
                                  os.path.join(THIS_DIR, '..', '..', 'swf-monitor', 'src')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django  # noqa: E402
django.setup()

from monitor_app.epicprod_logging import log_epicprod_action  # noqa: E402
from pcs.models import Dataset, ProdTask  # noqa: E402
from pcs.permanence import identity_change  # noqa: E402
from swf_epicprod.evgen_es import registered_input  # noqa: E402


def tail(path):
    """The path below ``EVGEN/``, of a dataset name or a door path."""
    return str(path or '').split('/EVGEN/', 1)[-1].strip('/')


def plan(name):
    """The record and dataset for one task, or the reason it is refused."""
    entry = {'task': name}
    tasks = list(ProdTask.objects.filter(dataset__composed_name=name).select_related('dataset'))
    if len(tasks) != 1:
        return dict(entry, refused=f'{len(tasks)} tasks of that name')
    edition = tasks[0].dataset
    if registered_input(tasks[0]):
        return dict(entry, refused='already names a registered input')
    records = [r for r in Dataset.objects.filter(metadata__stage='evgen',
                                                 physics_tag_id=edition.physics_tag_id,
                                                 evgen_tag_id=edition.evgen_tag_id)
               if (r.sample_name or '') == (edition.sample_name or '')]
    if len(records) != 1:
        return dict(entry, refused=f'{len(records)} EVGEN records for its tags')
    metadata = records[0].metadata or {}
    source = metadata.get('source') or {}
    matched = (metadata.get('rucio') or {}).get('matched') or []
    entry.update(record=records[0].pk, record_name=records[0].composed_name)
    if source.get('kind') != 'csv_manifest':
        return dict(entry, refused=f"source kind is {source.get('kind')!r}")
    if len(matched) != 1:
        return dict(entry, refused=f'{len(matched)} matched datasets')
    did = matched[0].get('did') or ''
    if not did or tail(did) != tail(source.get('location')):
        return dict(entry, refused=f"{did!r} is not the record's location {source.get('location')!r}")
    disk = [r['rse'] for r in matched[0].get('rses') or []
            if r.get('complete') and 'TAPE' not in str(r.get('rse')).upper()]
    if not disk:
        return dict(entry, refused='no complete disk copy')
    return dict(entry, did=did, disk=disk, events=matched[0].get('events'))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('tasks', nargs='+', help='composed name of each task')
    ap.add_argument('--by', required=True, help='who makes the change')
    ap.add_argument('--reason', required=True, help='why, recorded in the identity history')
    ap.add_argument('--apply', action='store_true', help='write; without this nothing is written')
    args = ap.parse_args()
    entries = [plan(name) for name in args.tasks]
    for entry in entries:
        print(json.dumps(entry))
    refused = [e for e in entries if e.get('refused')]
    if refused or not args.apply:
        print(json.dumps({'applied': False, 'refused': len(refused)}))
        return 1 if refused else 0
    with identity_change(args.by, args.reason):
        for entry in entries:
            row = Dataset.objects.select_for_update().get(pk=entry['record'])
            metadata = dict(row.metadata or {})
            metadata['source'] = dict(metadata.get('source') or {}, kind='rucio', did=entry['did'])
            Dataset.objects.filter(pk=row.pk).update(metadata=metadata)
    for entry in entries:
        log_epicprod_action(
            'script', 'task_evgen_input', subject_type='prod_task', subject_key=entry['task'],
            username=args.by, sublevel='normal', live_default=False,
            message=(f"EVGEN record {entry['record_name']} of {entry['task']} names its "
                     f"registered dataset {entry['did']}"),
            did=entry['did'], input_edition=entry['record_name'], reason=args.reason)
    print(json.dumps({'applied': True, 'refused': 0}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
