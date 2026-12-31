#!/usr/bin/env python3
"""Check that a particle-gun group of the Event Service is an ordinary npsim
job: the campaign run.sh's own command with the group's seed. Run inside a
campaign image.

    validate-gun-seeds.py --compact XML --work NEW_DIR

One resident simulation makes several groups, one of them twice. An ordinary
npsim process makes each group with the same --random.seed,
--random.enableEventSeed, event count and event-number offset. Every simulated
and reconstructed value is compared, event by event; only the header's time
stamp is left out. No two events may have the same fired particle. Writes
NEW_DIR/result.json; exit 0 when all agree.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

# name: [first event, events]; the seed is the payload's (resident_unit.identity).
GROUPS = {'g1': [0, 4], 'g2': [4, 3], 'g3': [100, 4], 'g4': [0, 4]}
HASH, MODULUS = 0x0f3a9c1, 2147483647


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fired(path):
    import uproot
    tree = uproot.open(f'{path}:events')
    keys = [f'MCParticles.{k}' for k in ('generatorStatus', 'momentum.x', 'momentum.y', 'momentum.z')]
    a = tree.arrays(keys, library='np')
    out = []
    for i in range(tree.num_entries):
        at = [j for j, status in enumerate(a[keys[0]][i]) if status == 1]
        if len(at) != 1:
            raise RuntimeError(f'{path}: event {i} has {len(at)} fired particles')
        out.append(tuple(float(a[k][i][at[0]]) for k in keys[1:]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--compact', required=True)
    ap.add_argument('--work', type=Path, required=True)
    args = ap.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    here = Path(__file__).resolve()
    kit = here.parents[1] / 'swf_epicprod/payload/es'
    content = load(here.with_name('validate-any-ranges.py')).content
    sim = load(kit / 'resident_sim.py')
    steering = work / 'gun.steer'
    steering.write_text('from DDSim.DD4hepSimulation import DD4hepSimulation\n'
                        'from g4units import GeV, degree\nSIM = DD4hepSimulation()\n'
                        'SIM.gun.energy = 1*GeV\nSIM.gun.particle = "pi+"\n'
                        'SIM.gun.position = (0., 0., 0.)\nSIM.gun.direction = (0., 0., 1.)\n'
                        'SIM.gun.distribution = "cos(theta)"\n'
                        'SIM.gun.thetaMin = 3*degree\nSIM.gun.thetaMax = 50*degree\n')

    def command(name, output):
        first, events = GROUPS[name]
        return ['--random.seed', str((HASH * 10000 + first + 1) % MODULUS), '--random.enableEventSeed',
                '--printLevel', 'WARNING', '--filter.tracker', 'edep0', '--numberOfEvents', str(events),
                '--compactFile', args.compact, '--outputFile', str(output), '--meta.eventNumberOffset', str(first),
                '--runType', 'run', '--enableGun', '--steeringFile', str(steering)]

    def resident():
        run, sock, replies = work / 'run-resident', f'/tmp/gun-seeds-{os.getpid()}.sock', {}
        run.mkdir()
        try:
            for name in GROUPS:
                subprocess.run([sys.executable, str(kit / 'resident_sim.py'), 'request', '--socket', sock,
                                '--state-dir', str(work / 'resident'), '--reply', str(work / f'{name}.json'), '--']
                               + command(name, work / f'{name}.edm4hep.root'), cwd=run, check=True, stdout=subprocess.DEVNULL)
                replies[name] = json.loads((work / f'{name}.json').read_text())
        finally:
            if Path(sock).exists():
                sim.exchange(sock, {'command': 'stop'}, 10)
        return replies

    def ordinary(name):
        run = work / f'run-{name}'
        run.mkdir()
        with open(work / f'ordinary-{name}.log', 'w') as log:
            subprocess.run(['npsim'] + command(name, work / f'ordinary-{name}.edm4hep.root'),
                           cwd=run, check=True, stdout=log, stderr=subprocess.STDOUT)

    def reconstruct(name):
        run = work / f'reco-{name}'
        run.mkdir()
        with open(work / f'{name}.reco.log', 'w') as log:
            subprocess.run(['eicrecon', f'-Pdd4hep:xml_files={args.compact}',
                            f'-Ppodio:output_file={work}/{name}.edm4eic.root', '-Pjana:nevents=0',
                            '-Pjana:warmup_timeout=0', '-Pjana:timeout=0', f'{work}/{name}.edm4hep.root'],
                           cwd=run, check=True, stdout=log, stderr=subprocess.STDOUT)

    jobs = [n for n in GROUPS if n != 'g4']                 # g4 is g1 again, after other requests
    with ThreadPoolExecutor(8) as pool:
        made = pool.submit(resident)
        list(pool.map(ordinary, jobs))
        replies = made.result()
        list(pool.map(reconstruct, [*GROUPS, *(f'ordinary-{n}' for n in jobs)]))
    result = {'modes': sorted({r['seed_mode'] for r in replies.values()}),
              'one_process': len({r['pid'] for r in replies.values()}) == 1, 'stages': {}}
    ok = result['modes'] == ['npsim-event-seed'] and result['one_process']
    for stage, suffix in (('simulation', 'edm4hep'), ('reconstruction', 'edm4eic')):
        differ, compared, apart = {}, 0, 0
        for name, (first, events) in GROUPS.items():
            found, _ = content(work / f'{name}.{suffix}.root')
            official, _ = content(work / f'ordinary-{"g1" if name == "g4" else name}.{suffix}.root')
            if not sorted(found) == sorted(official) == list(range(first, first + events)):
                differ.setdefault('event numbers', []).append(f'{name}: {sorted(found)} {sorted(official)}')
            for number, row in found.items():
                compared += 1
                other = official.get(number, {})
                for branch in sorted(set(row) | set(other)):
                    if row.get(branch) != other.get(branch):
                        differ.setdefault(branch, []).append(f'event {number} of {name}')
            rows = list(official.values())
            apart = sum(rows[0].get(b) != rows[1].get(b) for b in rows[0])
        result['stages'][stage] = {'compared': compared, 'values_per_event': len(rows[0]),
                                   'apart_between_two_events': apart, 'differ': differ}
        ok = ok and compared == sum(n for _, n in GROUPS.values()) and apart > 0 and not differ
    particles = [p for n in jobs for p in fired(work / f'{n}.edm4hep.root')]
    result['fired'], result['fired_distinct'] = len(particles), len(set(particles))
    ok = ok and result['fired'] == result['fired_distinct']
    result['ok'] = ok
    (work / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    print(json.dumps(result, indent=1)[:5000])
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
