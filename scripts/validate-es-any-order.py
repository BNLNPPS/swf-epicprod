#!/usr/bin/env python3
"""Run the whole Event Service path on one host over event ranges in scrambled
order, and check its registered RECO against ordinary npsim and eicrecon jobs
seeded as the campaign's run.sh seeds them. Off the queues: the harness reads
its ranges from a file, and a copy of the payload keeps each merged file in
WORK/registered instead of registering it. Units are any of the scattered
ranges (EPICPROD_SWITCH_ES_ANY_RANGES), or with --consecutive runs of
consecutive events, the switch off.

    validate-es-any-order.py --release 26.12.1 --input FILE --env ENV.json --work NEW_DIR

ENV.json is the payload environment of a real task (segfaults.repro_environment).
Needs apptainer and CVMFS. Exit 0 when every event is delivered once and every
reconstructed value equals the ordinary job's, but for the RICH hits and angles
of ORDER_DEPENDENT, which are listed: in 26.12.1 EICrecon itself gives an event
another few of them when the events before it in the process are others.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

STEP = 10
STARTS = [161, 21, 101, 1, 181, 61, 121, 41]       # one-based, as handed out
CONSECUTIVE = [31, 1, 61, 21, 51, 11, 71, 41]
ORDER_DEPENDENT = ('PFRICHIrt', 'DRICHIrt')
SWITCHES = {'EPICPROD_SWITCH_' + k: v for k, v in {
    'RESIDENT_SIM': '1', 'RESIDENT_EVGEN': '1', 'ES_RESIDENT_UNIT': '1', 'ES_BATCH_CHANNEL': '1',
    'ES_ANY_RANGES': '1', 'ES_RECO_POOL': '2', 'ES_RECO_ASYNC': '1', 'ES_RECO_RESTART_MB': '4000',
    'ES_HANDOFF_IN_PLACE': '1', 'ES_FAST_MERGE': '1', 'ES_INPUT_NAMES': '1'}.items()}
KEEP = '''import argparse, os, shutil
p = argparse.ArgumentParser(); p.add_argument('-f'); a, _ = p.parse_known_args()
shutil.copy(a.f, os.environ['EPICPROD_KEEP_DIR']); print('kept', a.f)
'''


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--release', required=True)
    ap.add_argument('--input', type=Path, required=True)
    ap.add_argument('--env', type=Path, required=True)
    ap.add_argument('--work', type=Path, required=True)
    ap.add_argument('--consecutive', action='store_true', help='units of consecutive events, the switch off')
    ap.add_argument('--compare', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.consecutive:
        STARTS[:] = CONSECUTIVE
        SWITCHES['EPICPROD_SWITCH_ES_ANY_RANGES'] = '0'
    work, root = args.work.resolve(), Path(__file__).resolve().parents[1]
    if args.compare:
        return compare(work, root)
    work.mkdir(parents=True)
    image = f'/cvmfs/singularity.opensciencegrid.org/eicweb/eic_xl:{args.release}-stable'
    payload, sandbox, kept = work / 'payload', work / 'sandbox', work / 'registered'
    shutil.copytree(root / 'swf_epicprod/payload', payload)
    (payload / 'register_to_rucio.py').write_text(KEEP)
    sandbox.mkdir(), kept.mkdir()
    (sandbox / 'payload').symlink_to(payload, target_is_directory=True)
    env = dict(json.loads(args.env.read_text()), **SWITCHES, EPICPROD_KEEP_DIR=str(kept),
               COPYFULL='false', COPYRECO='true', COPYLOG='false', COPYEVGEN='false',
               USERUCIO='true')
    env.pop('TRIAL_OUTPUT_ROOT', None)
    (sandbox / 'environment-loopback.sh').write_text(
        ''.join(f'export {k}={shlex.quote(str(v))}\n' for k, v in env.items()))
    stem = args.input.name.removesuffix('.hepmc3.tree.root')
    (sandbox / 'loopback.csv').write_text(f'EVGEN/ORDER/{stem},hepmc3.tree.root,20,0000\n')
    # Attempts differ within a unit, as PanDA's do after a lost job.
    (work / 'ranges.json').write_text(json.dumps([
        {'eventRangeID': f'1-2-3-{at}-{1 + i % 2}', 'startEvent': at, 'lastEvent': at + STEP - 1,
         'LFN': args.input.name, 'GUID': 'any-order'} for i, at in enumerate(STARTS)]))

    def harness():
        with open(work / 'harness.log', 'w') as log:
            return subprocess.run(
                [sys.executable, str(payload / 'es/es_harness.py'), '--slots', '2', '--work', str(work / 'harness'),
                 '--sandbox', str(sandbox), '--payload', str(payload), '--csv-base', 'loopback', '--image', image,
                 '--stamp', 'anyorder', '--ranges-file', str(work / 'ranges.json'), '--input', str(args.input.resolve()),
                 '--events-per-unit', '20', '--close-s', '45', '--deadline-s', '1500', '--margin-s', '300',
                 '--summary', str(work / 'summary.json')] + [x for k, v in env.items() for x in ('--env', f'{k}={v}')],
                stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, **SWITCHES)).returncode

    def inside(command, log, cwd):
        cwd.mkdir(exist_ok=True)
        with open(log, 'w') as out:
            subprocess.run(['apptainer', 'exec', '--cleanenv', '--bind', f'{work},{args.input.resolve().parent}',
                            '--pwd', str(cwd), '--env', f'TMPDIR={cwd}', image, 'bash', '-c',
                            f'source /opt/detector/epic-{args.release}/bin/thisepic.sh && {command}'],
                           stdout=out, stderr=subprocess.STDOUT, check=True)

    def ordinary(at):
        compact = f"$DETECTOR_PATH/{env['DETECTOR_CONFIG']}_{env['EBEAM']}x{env['PBEAM']}.xml"
        sim, reco = work / f'ordinary-{at}.edm4hep.root', work / f'ordinary-{at}.edm4eic.root'
        inside(f'npsim --random.seed 1 --random.enableEventSeed --printLevel WARNING --filter.tracker edep0 '
               f'--numberOfEvents {STEP} --compactFile {compact} --outputFile {sim} --runType batch '
               f'--skipNEvents {at - 1} --hepmc3.useHepMC3 true --inputFiles {args.input.resolve()} && '
               f'eicrecon -Pdd4hep:xml_files={compact} -Ppodio:output_file={reco} -Pjana:warmup_timeout=0 '
               f'-Pjana:timeout=0 {sim}', work / f'ordinary-{at}.log', work / f'run-{at}')

    with ThreadPoolExecutor(4) as pool:
        service = pool.submit(harness)
        list(pool.map(ordinary, STARTS))
        print('harness exit', service.result(), flush=True)
    inside(f'python3 {root}/scripts/{Path(__file__).name} --compare --release {args.release} --input x --env x '
           f'{"--consecutive " if args.consecutive else ""}'
           f'--work {work}', work / 'compare.log', work / 'run-compare')
    result = json.loads((work / 'result.json').read_text())
    print(json.dumps(result, indent=1)[:5000])
    return 0 if result['ok'] else 1


def compare(work, root):
    import importlib.util
    spec = importlib.util.spec_from_file_location('order', root / 'scripts/validate-any-ranges.py')
    order = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(order)
    official = {n: row for at in STARTS for n, row in order.content(work / f'ordinary-{at}.edm4eic.root')[0].items()}
    seen, differ, files = {}, {}, sorted((work / 'registered').glob('*.root'))
    twice = []
    for path in files:
        for number, row in order.content(path)[0].items():
            twice += [number] if number in seen else []
            seen[number] = path.name
            for branch in sorted(set(row) | set(official.get(number, {}))):
                if row.get(branch) != official.get(number, {}).get(branch):
                    differ.setdefault(branch, []).append(number)
    units = json.loads((work / 'summary.json').read_text())['done']
    order_dependent = {b: differ.pop(b) for b in list(differ) if b.startswith(ORDER_DEPENDENT)}
    result = {'files': len(files), 'events_expected': len(STARTS) * STEP, 'events_delivered': len(seen),
              'missing': sorted(set(official) - set(seen)), 'twice': twice,
              'values_per_event': len(next(iter(official.values()))), 'values_that_differ': len(differ),
              'differ': dict(list(differ.items())[:5]), 'order_dependent': order_dependent,
              'units': [{k: u.get(k) for k in ('unit_id', 'events', 'range', 'ranges', 'unit_path')}
                        | {'seed': (u.get('simulation') or {}).get('seed'), 'seed_mode': (u.get('simulation') or {}).get('seed_mode')}
                        for u in units]}
    result['ok'] = bool(files) and not (differ or twice or result['missing']) and len(seen) == result['events_expected']
    (work / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
