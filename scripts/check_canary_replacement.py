#!/usr/bin/env python3
"""What a canary of a rerun left in the catalog: which files its dataset
holds, and what became of the ones it replaced. Read-only; any JLab Rucio
account will do, inside the production container.

The rerun canary writes into an earlier canary's dataset as try N (docs/
DEVELOPING_THE_PAYLOAD.md, A canary of a rerun). The names of the tries
before N follow from the name of the file that replaced them, so each is
looked up by name: whether the dataset ever held it (its content history),
whether it has left, the rule that keeps it, and its copies on disk.

Usage: check_canary_replacement.py STAMP     (epic:/TEST/canary/STAMP)

Exits 0 when every earlier try was in the dataset and has left it, 1 when one
is still there, was never there, or nothing was replaced, 2 when the dataset cannot be read.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from swf_epicprod.payload.replace_earlier import available_at, output_name  # noqa: E402

SCOPE = 'epic'


def earlier_names(work, number):
    """The names tries 1 to ``number`` - 1 of this output carry."""
    dataset, stem, chunk, suffix = work
    return [f"{dataset}/{stem}.{chunk}{f'.try{n}' if n > 1 else ''}{suffix}" for n in range(1, number)]


def fate(client, name):
    """What became of a file that has left its dataset, in words."""
    where = available_at(client, SCOPE, name)
    if not where:
        return 'deleted: no available copy'
    kept = '; '.join(f"rule at {r['rse_expression']} until {r.get('expires_at') or 'further notice'}"
                     for r in client.list_did_rules(SCOPE, name))
    return f"still at {', '.join(where)}: {kept or 'no rule holds it, so it is due for deletion'}"


def check(client, dataset, say=print):
    """Report on the dataset. True when at least one file replaced an
    earlier try, and every earlier try was attached once and is no more. A
    name the dataset never held shows no replacement: its canary wrote
    nothing here."""
    once = {c['name'] for c in client.list_content_history(SCOPE, dataset)}
    held = {}
    for name in sorted(f['name'] for f in client.list_files(SCOPE, dataset)):
        held[name] = output_name(name)
        say(f"in the dataset: {name.rpartition('/')[2]} "
            f"(at {', '.join(available_at(client, SCOPE, name)) or 'no storage'})")
    latest = {}
    for work, number in filter(None, held.values()):
        latest[work] = max(number, latest.get(work, 0))
    replaced, left = 0, 0
    for work, number in sorted(latest.items()):
        for name in earlier_names(work, number):
            short = name.rpartition('/')[2]
            if name in held:
                left += 1
                say(f'NOT REPLACED: {short} is still in the dataset')
            elif name not in once:
                left += 1
                say(f'NEVER THERE: {short}: the dataset has not held it')
            else:
                replaced += 1
                say(f'replaced: {short}: {fate(client, name)}')
    if not replaced and not left:
        say('no file here is a later try, so nothing was to be replaced')
    return bool(replaced) and not left


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('stamp', help="the first canary's stamp")
    args = ap.parse_args()
    from rucio.client import Client
    try:
        done = check(Client(), f'/TEST/canary/{args.stamp}')
    except Exception as exc:  # noqa: BLE001
        print(f'not read: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 2
    print('PASS: every earlier try has left the dataset' if done else 'FAIL: see above')
    return 0 if done else 1


if __name__ == '__main__':
    sys.exit(main())
