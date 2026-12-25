"""Count manifest rows delivered more than once across a sample's tries.

A rerun writes either into the original dataset, its try in the file name
(RECO/<ver>/<config>/<tail>/<stem>.<chunk>.tryN...), or under its try
segment (RECO/<ver>/<config>/tryN/<tail>, TAG_PREFIX), and until
2026-10-06 the residual did not credit a rerun's files to their rows
(pcs.commands._delivered_row_keys), so a later residual could regenerate
rows a rerun had already delivered. For every tail a rerun wrote to in a
campaign version, this lists the base dataset at <tail> and every tryN
dataset of the tail in JLab Rucio, keys each file as the residual does
(tail, stem, chunk), and reports the rows delivered by more than one try
with their events. The copy of the latest try stands for a row, as the
delivery record counts it (delivery_daily.count_each_row_once), so the
extra events are those of the earlier tries' copies.

Keep this script in step with the delivery record. It follows the
record's try order, so when the rule for which try stands changes,
change pcs.commands.latest_try_first (the order used below) with it.
It follows the try order only, and differs from the record in five
places:

- a copy at a location no task output maps never stands in the record;
  here the latest try's copy stands wherever it is;
- a copy registered on the day the record is built supersedes nothing
  there until the next build; here it stands at once;
- a copy with no measured events never stands over a measured copy in
  the record; here the latest try's copy stands, measured or not;
- two copies of a row of one try in one dataset (a diverted registration
  beside the plain one) are one row here and are not reported; the
  record leaves one out and counts it in duplicate_row_copies;
- a sample made again under names no row matches (delivery_daily
  .count_one_sample: Event Service, chunks cut otherwise) stands whole or
  not at all in the record; here only the rows the two share by number show.

In the first three the number of rows reported is the record's and only
the copy whose events are called extra differs.

A task with an output prefix (a background-mixed task) writes
its tries under RECO/<ver>/<config>/<prefix>/tryN/<tail>; the prefixes
come from the PCS tasks of the version and configuration
(pcs.commands.output_prefix), and those files are keyed with their
prefix. Read-only; nothing is written.

    cd <swf-monitor>/src && source ~/.env
    <venv>/bin/python <swf-epicprod>/scripts/check_try_duplicates.py [--version 26.07.1]
"""

import argparse
import os
from collections import defaultdict

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'swf_monitor_project.settings')

import django  # noqa: E402

django.setup()

from pcs.commands import (latest_try_first, output_prefix,  # noqa: E402
                          reco_row_try)
from pcs.models import ProdTask  # noqa: E402
from pcs.services import (_jlab_rucio_auth, _jlab_rucio_get,  # noqa: E402
                          _ndjson, fetch_jlab_rucio_did_files)


def try_datasets(root):
    """Every dataset under <root>/try*, from the JLab catalog's search."""
    token = _jlab_rucio_auth()
    found = _ndjson(_jlab_rucio_get('/dids/epic/dids/search', token,
                                    type='dataset', name=root + '/try*'))
    return sorted(n if isinstance(n, str) else n.get('name') for n in found)


def try_file_datasets(root):
    """Every dataset path under <root> that holds a file carrying its try
    in its name, from the JLab catalog's search."""
    token = _jlab_rucio_auth()
    found = _ndjson(_jlab_rucio_get('/dids/epic/dids/search', token, type='file',
                                    name=root + '/*.try*.eicrecon.edm4eic.root'))
    names = (n if isinstance(n, str) else n.get('name') for n in found)
    return sorted({n.rpartition('/')[0] for n in names})


def task_prefixes(version, config):
    """The output prefixes of the PCS tasks of a version and
    configuration, sorted; empty when no task writes under one."""
    found = set()
    for task in (ProdTask.objects
                 .filter(dataset__detector_version=version,
                         dataset__detector_config=config)
                 .select_related('prod_config', 'dataset__physics_tag',
                                 'dataset__evgen_tag',
                                 'dataset__background_tag')):
        prefix = output_prefix(task)
        if prefix:
            found.add(prefix)
    return sorted(found)


def keys_of(did_name, prefix=''):
    """{(tail, stem, chunk): {try: events}} for one RECO dataset's files,
    keyed with the owning task's output prefix."""
    out = {}
    for f in fetch_jlab_rucio_did_files('epic', did_name):
        key, number = reco_row_try(str(f.get('name') or ''), prefix)
        if key is not None:
            out.setdefault(key[2:], {})[number] = f.get('events')
    return out


def copies_in_order(datasets, keys):
    """{row: [(dataset, events), ...]} over the datasets read, the copy of
    the latest try first. ``datasets`` are in ``latest_try_first`` order,
    which settles two copies of one try; ``keys`` is {dataset: keys_of}."""
    found = defaultdict(list)
    for place, ds in enumerate(datasets):
        for row, tries in keys.get(ds, {}).items():
            for number, events in tries.items():
                found[row].append((-number, place, ds, events))
    return {row: [(ds, events) for _n, _p, ds, events in sorted(copies, key=lambda c: c[:2])]
            for row, copies in found.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--version', default='26.07.1')
    parser.add_argument('--config', default='epic_craterlake')
    args = parser.parse_args()

    root = f'/RECO/{args.version}/{args.config}'
    prefixes = task_prefixes(args.version, args.config)
    report(root, '', skip=prefixes)
    for prefix in prefixes:
        report(f'{root}/{prefix}', prefix)


def report(root, prefix, skip=()):
    """The rows delivered more than once among the tries under ``root``
    (the configuration, or the configuration and a task's prefix). The
    tails under a prefix of ``skip`` are left to that prefix's report."""
    tries = try_datasets(root)
    tails = defaultdict(set)
    for name in tries:
        rest = name[len(root) + 1:]
        _try, _, tail = rest.partition('/')
        tails[tail].add(name)
    for name in try_file_datasets(root):
        tail = name[len(root) + 1:]
        if not any(tail.startswith(f'{p}/') for p in skip):
            tails.setdefault(tail, set())
    for tail, names in sorted(tails.items()):
        base = f'{root}/{tail}'
        # The standing copy first: v[0] of a row's holders below.
        datasets = latest_try_first(list(names) + [base], root)
        read, sizes = {}, {}
        for ds in datasets:
            try:
                read[ds] = keys_of(ds, prefix)
            except Exception as exc:  # a base that does not exist is normal
                sizes[ds] = f'unreadable ({exc.__class__.__name__})'
                continue
            sizes[ds] = len(read[ds])
        dup = {k: v for k, v in copies_in_order(datasets, read).items() if len(v) > 1}
        extra = [e for v in dup.values() for _d, e in v[1:]]
        extra_events = sum(e for e in extra if e is not None)
        uncounted = sum(1 for e in extra if e is None)
        print(f'{tail}')
        for ds in datasets:
            print(f'    {sizes.get(ds)!s:>8}  {ds}')
        print(f'    rows delivered more than once: {len(dup)}'
              + (f', extra events {extra_events}'
                 + (f' plus {uncounted} copies with no recorded event count'
                    if uncounted else '') if dup else ''))


if __name__ == '__main__':
    main()
