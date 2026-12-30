#!/usr/bin/env python3
"""Memory of one resident EICrecon against requests served, run inside a
release's image. The process is started as the payload starts a pool member
(es/reco_pool.py) and asked for the same simulated events in small requests,
each with an output file of its own, which is removed after it.

    reco-memory-resident.py --zmq-dir DIR --work DIR --compact XML --unit 20 --passes 3 SIM_FILE...

Writes WORK/resident-<unit>.tsv: requests, events, seconds, PSS and private MB.
"""
import argparse
import os
import subprocess
import sys
import time


def memory(pid):
    with open(f'/proc/{pid}/smaps_rollup') as stream:
        f = {line.split(':')[0]: int(line.split()[1]) for line in stream if ' kB' in line}
    return f['Pss'] / 1000, (f['Private_Clean'] + f['Private_Dirty']) / 1000


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--zmq-dir', required=True)
    ap.add_argument('--work', required=True)
    ap.add_argument('--compact', required=True)
    ap.add_argument('--unit', type=int, default=20)
    ap.add_argument('--file-events', type=int, default=250)
    ap.add_argument('--passes', type=int, default=3)
    ap.add_argument('files', nargs='+')
    args = ap.parse_args()
    sys.path.insert(0, args.zmq_dir)
    import zmq_request
    os.makedirs(args.work, exist_ok=True)
    os.chdir(args.work)
    sock = f'/tmp/recomem-{os.getpid()}.sock'
    with open('resident.log', 'ab') as log:
        child = subprocess.Popen(['eicrecon', f'-Pdd4hep:xml_files={args.compact}',
                                  f'-Ppodio:managed_socket_path={sock}', '-Pjana:warmup_timeout=0',
                                  '-Pjana:timeout=0'], stdout=log, stderr=subprocess.STDOUT)
    while not os.path.exists(sock):
        if child.poll() is not None:
            sys.exit(f'eicrecon exited {child.returncode} before its socket appeared')
        time.sleep(0.5)
    began, requests, events = time.time(), 0, 0
    with open(f'resident-{args.unit}.tsv', 'w', buffering=1) as out:
        for _ in range(args.passes):
            for path in args.files:
                for skip in range(0, args.file_events - args.unit + 1, args.unit):
                    target = os.path.join(args.work, 'unit.edm4eic.root')
                    reply = zmq_request.request(sock, {'input_file': path, 'output_file': target,
                                                       'nskip': skip, 'nevents': args.unit}, 600)
                    if requests == 0:
                        print('first reply:', reply, flush=True)
                    os.unlink(target)
                    requests, events = requests + 1, events + args.unit
                    out.write('%d\t%d\t%.0f\t%.0f\t%.0f\n' % (requests, events, time.time() - began, *memory(child.pid)))
    child.terminate()


if __name__ == '__main__':
    main()
