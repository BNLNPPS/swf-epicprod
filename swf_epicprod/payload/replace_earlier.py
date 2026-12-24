#!/usr/bin/env python3
"""Take the copies this job's output replaces out of its dataset.

A rerun that writes into the original datasets (docs/EPICPROD_RETRIES.md,
Where a rerun writes) makes a chunk again under a name of its own,
``<stem>.<chunk>.tryN``. PCS lists at submission the earlier copies each
manifest row replaces, and the dispatcher hands the job its own row's
list. run.sh calls this once an output is registered, with that output.

Nothing here searches for what to remove. A copy leaves the dataset only
when all of this holds:

- the job's own output has an available replica at the storage it wrote
  to, and the catalog carries the event count the job read from the file;
- the copy is on the list, and its name is that of the same dataset,
  stem, chunk and level, from an earlier try;
- the copy, where it has data, holds no more events than the new one.

A copy with data is first given a rule of its own for ``--keep`` seconds,
where it lies: a file no rule holds is deleted at once. A copy without an
available replica (a ghost) has nothing to keep.

Usage:
  replace_earlier.py --scope S --own DID --rse RSE --events N
      --list FILE [--keep SECONDS] [--out FILE]

``--list`` is a JSON list of DID names; ``--out`` gets one JSON line per
call, for the payload report. Exits 0 whatever happens: the output is
delivered, and a copy left in place is reported, never a failure.
"""
import argparse
import json
import re
import sys

KEEP_S = 2 * 86400
# More earlier copies of one chunk than reruns and retries make: a list
# that is not what it should be, so nothing is taken out.
MOST_COPIES = 20

LEVEL_SUFFIXES = ('.eicrecon.edm4eic.root', '.edm4hep.root')
_NAME_RE = re.compile(r'^(?P<stem>.+)\.(?P<chunk>\d{4,})(?:\.try(?P<number>\d+))?(?:\.p\w+)?$')


def output_name(did):
    """``((dataset, stem, chunk, level suffix), try)`` of a FULL or RECO
    output's DID, or None for any other name. The first part names the
    work, the same whichever try or diverted registration made the file;
    the try is 1 for a name that carries none."""
    dataset, _, name = str(did).rpartition('/')
    for suffix in LEVEL_SUFFIXES:
        if name.endswith(suffix):
            m = _NAME_RE.match(name[:-len(suffix)])
            if m and dataset:
                return (dataset, m['stem'], m['chunk'], suffix), int(m['number'] or 1)
            return None
    return None


def available_at(client, scope, name):
    """The storages holding an available replica of the file, sorted."""
    states = {}
    for replica in client.list_replicas([{'scope': scope, 'name': name}], all_states=True):
        states.update(replica.get('states') or {})
    return sorted(rse for rse, state in states.items() if state == 'AVAILABLE')


def events_of(client, scope, name):
    """The event count the catalog carries for the file, or None."""
    value = client.get_metadata(scope, name).get('events')
    return None if value is None else int(value)


def replace(client, scope, own, rse, events, listed, keep_s=KEEP_S, say=print):
    """Take the ``listed`` copies that ``own`` replaces out of their
    dataset. Returns ``{'own', 'taken_out': [name], 'kept_for_s',
    'left': {name: reason}}``; ``left`` holds every listed copy of this
    output's level still in the dataset, with why."""
    result = {'own': own, 'taken_out': [], 'kept_for_s': keep_s, 'left': {}}

    def leave(names, reason):
        for name in names:
            say(f'replace: {name} left in place: {reason}')
            result['left'][name] = reason
        return result

    mine = output_name(own)
    if mine is None:
        return leave(listed, f'{own} is not an output name')
    work, number = mine
    # The other level's copies on the row's list are the other call's.
    level = [n for n in dict.fromkeys(listed) if str(n).endswith(work[3])]
    copies, strangers = [], []
    for name in level:
        theirs = output_name(name)
        ours = theirs is not None and theirs[0] == work and theirs[1] < number
        (copies if ours else strangers).append(name)
    leave(strangers, 'not an earlier try of this output')
    if not copies:
        return result
    if len(level) > MOST_COPIES:
        return leave(copies, f'{len(level)} copies listed for one output')

    try:
        where = available_at(client, scope, own)
        recorded = events_of(client, scope, own)
    except Exception as exc:  # noqa: BLE001
        return leave(copies, f'the new file could not be checked: {exc}')
    if rse not in where:
        return leave(copies, f'the new file has no available replica at {rse}')
    if not events or recorded != events:
        return leave(copies, f'the new file carries {recorded} events in the catalog, '
                             f'and the job counted {events}')

    dataset = work[0]
    for name in copies:
        try:
            held = available_at(client, scope, name)
            if held:
                before = events_of(client, scope, name)
                if before is not None and before > events:
                    leave([name], f'it holds {before} events and the new file {events}')
                    continue
                if keep_s > 0:
                    disks = [r for r in held if 'TAPE' not in r]
                    where_kept = rse if rse in held else (disks or held)[0]
                    keep(client, scope, name, where_kept, keep_s, own)
            client.detach_dids(scope, dataset, [{'scope': scope, 'name': name}])
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == 'DataIdentifierNotFound':
                say(f'replace: {name} is no longer in {dataset}')
                continue
            leave([name], f'{type(exc).__name__}: {exc}')
            continue
        say(f'replace: {name} taken out of {dataset}, replaced by {own}'
            + (f'; kept {keep_s} s at {where_kept}' if held and keep_s > 0 else ''))
        result['taken_out'].append(name)
    return result


def keep(client, scope, name, rse, seconds, own):
    """A rule of its own on the replaced copy where it lies, so nothing
    moves and it outlives the dataset's rule by ``seconds``. A rule an
    earlier attempt of this job made stands."""
    try:
        client.add_replication_rule([{'scope': scope, 'name': name}], copies=1, rse_expression=rse,
                                    lifetime=int(seconds), comment=f'replaced by {own}')
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ != 'DuplicateRule':
            raise


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--scope', required=True)
    ap.add_argument('--own', required=True, help="this job's registered output")
    ap.add_argument('--rse', required=True, help='the storage the output was written to')
    ap.add_argument('--events', default='', help='the event count the job read from the output')
    ap.add_argument('--list', required=True, help="JSON list of the copies the job's row replaces")
    ap.add_argument('--keep', default='', help=f'seconds a replaced copy is kept (default {KEEP_S})')
    ap.add_argument('--out', default='', help='file to append the outcome to, one JSON line')
    args = ap.parse_args()
    try:
        with open(args.list) as handle:
            listed = json.load(handle)
        if not isinstance(listed, list):
            raise ValueError('not a list')
        # Only a plain number shortens the default.
        keep_s = int(args.keep) if args.keep.strip().isdigit() else KEEP_S
        events = int(args.events) if args.events.strip().isdigit() else None
        import tokens
        result = replace(tokens.rucio_client(), args.scope, args.own, args.rse, events, listed, keep_s)
    except Exception as exc:  # noqa: BLE001
        print(f'replace: nothing taken out: {type(exc).__name__}: {exc}', file=sys.stderr)
        result = {'own': args.own, 'taken_out': [], 'error': f'{type(exc).__name__}: {exc}'}
    if args.out:
        try:
            with open(args.out, 'a') as handle:
                handle.write(json.dumps(result) + '\n')
        except OSError as exc:
            print(f'replace: outcome not written: {exc}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
