#!/usr/bin/env python3
"""Check that the Event Service makes an EVGEN event exactly as an ordinary
npsim job does, whatever unit, order or process makes it. Run inside a campaign
image.

    validate-any-ranges.py --input SOURCE --compact XML --work NEW_DIR

The reference is one npsim process over the source file from its start, with
the campaign run.sh's own seeding (--random.seed 1 --random.enableEventSeed).
The payload's resident simulation makes the same events in different units, in
two processes. Every simulated and reconstructed value is compared with the
reference, event by event; only the header's time stamp, the clock time an event
was written at, is left out. Writes NEW_DIR/result.json; exit 0 when all agree.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

# [position, events] of each unit; the letter is the resident process.
UNITS = {'a1': [[0, 2], [4, 2], [8, 2]], 'a2': [[8, 2]], 'a3': [[4, 2], [12, 2]],
         'a4': [[0, 2]], 'b1': [[12, 2], [0, 2]], 'b2': [[8, 2], [4, 2]]}
REFERENCE, REFERENCE_EVENTS = 'ordinary', 14
CLOCK = 'EventHeader/EventHeader.timeStamp'


def content(path):
    """{event number: {branch: hash of its values}} of a podio file."""
    import uproot
    tree = uproot.open(f'{path}:events')
    out = {}
    names = [b.name for b in tree.branches]
    rows = [dict() for _ in range(tree.num_entries)]
    for branch in tree.branches:
        for leaf in ([branch] if not branch.branches else branch.branches):
            try:
                values = leaf.array(library='np')
            except Exception as error:                               # noqa: BLE001
                values = [f'unreadable: {type(error).__name__}'] * tree.num_entries
            for row, value in zip(rows, values):
                value = value.tolist() if hasattr(value, 'tolist') else value
                if f'{branch.name}/{leaf.name}' == CLOCK:
                    continue
                row[f'{branch.name}/{leaf.name}'] = hashlib.sha256(repr(value).encode()).hexdigest()[:16]
    numbers = tree['EventHeader/EventHeader.eventNumber'].array(library='np')
    for row, number in zip(rows, numbers):
        out[int(number[0])] = row
    return out, len(names)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--input', required=True)
    ap.add_argument('--compact', required=True)
    ap.add_argument('--work', type=Path, required=True)
    args = ap.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    kit = Path(__file__).resolve().parents[1] / 'swf_epicprod/payload/es'
    sys.path.insert(0, str(kit))
    spec = importlib.util.spec_from_file_location('resident_sim', kit / 'resident_sim.py')
    sim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sim)
    source_id = json.dumps({'LFN': Path(args.input).name, 'GUID': 'any-ranges'})

    def process(letter):
        run = work / f'run-{letter}'
        run.mkdir()
        sock, replies = f'/tmp/any-ranges-{os.getpid()}-{letter}.sock', {}
        for name, ranges in UNITS.items():
            if name[0] != letter:
                continue
            first = min(at for at, _ in ranges)
            code = ('import json, sys; from types import SimpleNamespace as N; import resident_sim as r; '
                    'from pathlib import Path; a = json.loads(sys.argv[1]); a["reply"] = Path(a["reply"]); r.request(N(**a))')
            ask = {'socket': sock, 'state_dir': str(work / f'resident-{letter}'), 'reply': str(work / f'{name}.json'),
                   'startup_timeout': 900, 'request_timeout': 900, 'source_id': source_id, 'ranges': ranges,
                   'npsim_args': ['--runType', 'batch', '--compactFile', args.compact, '--filter.tracker', 'edep0',
                                  '--printLevel', 'WARNING', '--random.seed', '1',
                                  '--random.enableEventSeed', '--numberOfEvents', str(sum(n for _, n in ranges)),
                                  '--outputFile', str(work / f'{name}.edm4hep.root'), '--hepmc3.useHepMC3', 'true',
                                  '--inputFiles', args.input, '--skipNEvents', str(first)]}
            subprocess.run([sys.executable, '-c', code, json.dumps(ask)], cwd=run, check=True,
                           stdout=subprocess.DEVNULL, env=dict(os.environ, PYTHONPATH=f'{kit}:' + os.environ.get('PYTHONPATH', '')))
            replies[name] = json.loads((work / f'{name}.json').read_text())
        sim.exchange(sock, {'command': 'stop'}, 10)
        return replies

    def ordinary():
        run = work / 'run-ordinary'
        run.mkdir()
        with open(work / 'ordinary.log', 'w') as log:
            subprocess.run(['npsim', '--runType', 'batch', '--random.seed', '1', '--random.enableEventSeed',
                            '--printLevel', 'WARNING', '--filter.tracker', 'edep0',
                            '--numberOfEvents', str(REFERENCE_EVENTS), '--compactFile', args.compact,
                            '--outputFile', str(work / f'{REFERENCE}.edm4hep.root'), '--hepmc3.useHepMC3', 'true',
                            '--inputFiles', args.input, '--skipNEvents', '0'],
                           cwd=run, check=True, stdout=log, stderr=subprocess.STDOUT)

    def reconstruct(name):
        run = work / f'reco-{name}'
        run.mkdir()
        with open(work / f'{name}.reco.log', 'w') as log:
            subprocess.run(['eicrecon', f'-Pdd4hep:xml_files={args.compact}',
                            f'-Ppodio:output_file={work}/{name}.edm4eic.root', '-Pjana:nevents=0', '-Pjana:warmup_timeout=0',
                            '-Pjana:timeout=0', f'{work}/{name}.edm4hep.root'],
                           cwd=run, check=True, stdout=log, stderr=subprocess.STDOUT)

    with ThreadPoolExecutor(8) as pool:
        reference = pool.submit(ordinary)
        replies = {k: v for part in pool.map(process, 'ab') for k, v in part.items()}
        reference.result()
        list(pool.map(reconstruct, [REFERENCE, *UNITS]))
    result = {'modes': sorted({r['seed_mode'] for r in replies.values()}), 'stages': {}}
    ok = result['modes'] == ['npsim-event-seed']
    for stage, suffix in (('simulation', 'edm4hep'), ('reconstruction', 'edm4eic')):
        reference, _ = content(work / f'{REFERENCE}.{suffix}.root')
        differ, compared = {}, 0
        for name, ranges in UNITS.items():
            found, _ = content(work / f'{name}.{suffix}.root')
            # The source numbers its events by position.
            if sorted(found) != sorted(at + i for at, n in ranges for i in range(n)):
                differ.setdefault('event numbers', []).append(f'{name}: {sorted(found)}')
            for number, row in found.items():
                compared += 1
                official = reference.get(number, {})
                for branch in sorted(set(row) | set(official)):
                    if row.get(branch) != official.get(branch):
                        differ.setdefault(branch, []).append(f'event {number} of {name}')
        # Two different events must not agree: the comparison sees differences.
        rows = list(reference.values())
        apart = sum(rows[0].get(b) != rows[1].get(b) for b in rows[0])
        result['stages'][stage] = {'reference_events': len(reference), 'compared': compared,
                                   'values_per_event': len(rows[0]), 'apart_between_two_events': apart, 'differ': differ}
        ok = ok and compared == sum(n for u in UNITS.values() for _, n in u) and apart > 0 and not differ
    result['ok'] = ok
    (work / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    print(json.dumps(result, indent=1)[:6000])
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
