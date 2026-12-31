#!/usr/bin/env python3
"""Keep the image's npsim setup alive for gun or prepared EVGEN requests.

The image's npsim entry point performs its normal EIC configuration. Its
DDG4 kernel run call is replaced by the request loop, after initialization
and before its normal termination. Each request owns one zero-based event
interval and one completed EDM4hep file, and is seeded as npsim seeds a job:
the request's seed, and npsim's own event seeder on.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import runpy
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time


def exchange(path, payload, timeout=1800):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(path)
        with connection.makefile('rwb') as stream:
            stream.write(json.dumps(payload).encode() + b'\n')
            stream.flush()
            line = stream.readline(1 << 20)
    if not line:
        raise RuntimeError('Resident simulation exited without a reply')
    reply = json.loads(line)
    if reply.get('status') not in ('completed', 'stopped'):
        raise RuntimeError(reply.get('error') or 'Resident simulation failed')
    return reply


# A dead resident is restarted (EPICPROD_SWITCH_ES_RESIDENT_RESTART). Before,
# a resident that had stopped kept its descriptor, and every later request of
# the slot failed at once: on Perlmutter job 6254767 (2026-10-27) slot 122's
# resident hung, its request timed out at 1,800 s, the resident died, and the
# slot then failed 960 units of 500 events in no time each, while the other
# 127 slots ran. A slot restarts its resident at most RESTART_LIMIT times;
# then it is unavailable, and the slot takes no more units (es_slot.py).
RESTART_LIMIT = 3


class ResidentUnavailable(RuntimeError):
    """The slot's resident simulation is dead and its restarts are spent."""


def restart_enabled():
    return os.environ.get('EPICPROD_SWITCH_ES_RESIDENT_RESTART') == '1'


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def unavailable(state_dir):
    """True when the slot's resident is dead and its restarts are spent."""
    state = Path(state_dir)
    descriptor = state / 'resident.json'
    if not restart_enabled() or len(list(state.glob('resident.json.*'))) < RESTART_LIMIT:
        return False
    try:
        info = json.loads(descriptor.read_text())
    except (OSError, ValueError):
        return False
    return not (info.get('status') == 'ready' and alive(info.get('pid')))


def stop_resident(descriptor, reason):
    """A resident whose request timed out is hung, and one whose connection
    was reset or refused is gone: it is killed if it still runs and marked
    failed, so the slot's next request starts a new one."""
    try:
        info = json.loads(descriptor.read_text())
    except (OSError, ValueError):
        return
    if alive(info.get('pid')):
        os.kill(int(info['pid']), signal.SIGKILL)
    info.update(status='failed', error=reason)
    write_json(descriptor, info)


def set_aside(state, socket_path):
    """Before a request: a resident that has stopped, failed, died or never
    finished starting is set aside, so the request starts a new one. A slot's
    requests are sequential, so a descriptor that is not ready with a live
    process is a dead resident."""
    descriptor = state / 'resident.json'
    if not descriptor.exists():
        return
    info = json.loads(descriptor.read_text())
    if info.get('status') == 'ready' and alive(info.get('pid')):
        return
    spent = len(list(state.glob('resident.json.*')))
    if spent >= RESTART_LIMIT:
        raise ResidentUnavailable(f"Resident npsim is {info.get('status')} after {spent} restarts; "
                                  f"see {state / 'resident.log'}")
    if alive(info.get('pid')):
        os.kill(int(info['pid']), signal.SIGKILL)
    descriptor.rename(state / f'resident.json.{spent + 1}')
    Path(socket_path).unlink(missing_ok=True)
    print(f"resident npsim {info.get('status')} (pid {info.get('pid')}): restart {spent + 1} of {RESTART_LIMIT}",
          file=sys.stderr, flush=True)


def write_json(path, value):
    temporary = Path(str(path) + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def configuration(argv, source_id=None):
    """Separate range identity from the fixed detector and source setup."""
    values, fixed, event_seeder = {'steering': ''}, [], False
    varying = {'--random.seed': 'seed', '--numberOfEvents': 'events',
               '--meta.eventNumberOffset': 'event_offset', '--outputFile': 'output_file',
               '--inputFiles': 'input_file', '--skipNEvents': 'first_event'}
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag in varying:
            if index + 1 == len(argv):
                raise ValueError('Missing value for ' + flag)
            values[varying[flag]] = argv[index + 1]
            index += 2
        elif flag == '--random.enableEventSeed':
            event_seeder = True
            index += 1
        elif flag == '--steeringFile':
            path = Path(argv[index + 1]).resolve()
            values['steering'] = path.read_text()
            index += 2
        else:
            fixed.append(flag)
            index += 1
    mode = 'evgen' if values.get('input_file') else 'gun'
    if ('--enableGun' in fixed) != (mode == 'gun'):
        raise ValueError('Resident simulation needs exactly one input source')
    if mode == 'gun' and not values['steering']:
        raise ValueError('Resident gun needs a steering file')
    for name in ('seed', 'events', 'event_offset', 'first_event'):
        values[name] = int(values.get(name, 0))
    if values['seed'] <= 0 or values['events'] <= 0 or min(values['event_offset'], values['first_event']) < 0:
        raise ValueError('Invalid seed, event count or event offset')
    if mode == 'evgen':
        if values['event_offset']:
            raise ValueError('EVGEN retains source event numbers; an additional offset is invalid')
        if '://' not in values['input_file']:
            values['input_file'] = str(Path(values['input_file']).resolve())
        values['source_id'] = source_id or os.environ.get('EPICPROD_EVGEN_SOURCE_ID') or values['input_file']
    values['source_mode'] = mode
    values['output_file'] = str(Path(values['output_file']).resolve())
    identity = [mode, fixed, values['steering']]
    # npsim's own event seeder, as the campaign's run.sh turns it on. It keeps
    # the first seed it is given. Every EVGEN request has the same seed, which
    # is part of what a resident is; a gun request is a job with a seed of its
    # own, and the seeder is restarted for it (serve).
    if not event_seeder:
        raise ValueError('A request needs --random.enableEventSeed')
    fixed.append('--random.enableEventSeed')
    if mode == 'evgen':
        identity.append(values['seed'])
    signature = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    values['configuration_sha256'] = signature
    return fixed, values


def request(args):
    fixed, payload = configuration(args.npsim_args, getattr(args, 'source_id', None))
    if getattr(args, 'ranges', None):
        # Any events of the source, as [position, events] (evgen_ranges.prepare).
        if payload['source_mode'] != 'evgen':
            raise ValueError('Ranges of events need an EVGEN source')
        payload['ranges'] = args.ranges
    state = Path(args.state_dir).resolve()
    state.mkdir(parents=True, exist_ok=True)
    descriptor = state / 'resident.json'
    if restart_enabled():
        set_aside(state, args.socket)
    started = time.time()
    child = None
    if not descriptor.exists():
        steering = payload['steering']
        if payload['source_mode'] == 'evgen':
            # DDSim supplies SIM as the image's configured runner. Replacing
            # it would silently lose npsim's EIC particle-truth settings.
            steering += '\nimport sys\nsys.path.insert(0, ' + repr(str(Path(__file__).resolve().parent)) + ')\n'
            steering += 'from evgen_source import configure\nconfigure(SIM, ' + repr(str(state / 'current-range')) + ')\n'
        # The gun's copy keeps its name: resident units replay it
        # (resident_unit.run) and its content is the configuration's.
        steer = state / ('source.steer' if payload['source_mode'] == 'evgen' else 'gun.steer')
        steer.write_text(steering)
        setup = fixed + ['--steeringFile', str(steer),
                         '--random.seed', str(payload['seed']), '--numberOfEvents',
                         '1' if payload['source_mode'] == 'evgen' else '0',
                         '--outputFile', str(state / 'unused.edm4hep.root')]
        write_json(descriptor, {'status': 'starting',
                   'initialization_started_at': time.time(),
                   'source_mode': payload['source_mode'],
                   'configuration_sha256': payload['configuration_sha256']})
        with (state / 'resident.log').open('ab') as log:
            child = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), 'serve',
                 '--socket', args.socket, '--state-dir', str(state), '--'] + setup,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                # Keep the slot's process group, so a slot cut also ends
                # its resident simulation. A normal unit exit leaves it up.
                cwd=os.getcwd())
        deadline = time.monotonic() + args.startup_timeout
        while not (Path(args.socket).exists() and
                   json.loads(descriptor.read_text()).get('status') == 'ready'):
            if child.poll() is not None:
                raise RuntimeError(f'Resident npsim exited {child.returncode}; see {state / "resident.log"}')
            if time.monotonic() >= deadline:
                child.terminate()
                raise TimeoutError(f'Resident npsim initialization exceeded {args.startup_timeout}s')
            time.sleep(0.2)
    info = json.loads(descriptor.read_text())
    if info.get('configuration_sha256') != payload['configuration_sha256']:
        raise RuntimeError('The resident detector or gun configuration differs from this request')
    if info.get('status') != 'ready':
        raise RuntimeError(f'Resident npsim is {info.get("status")}; see {state / "resident.log"}')
    payload.pop('steering')
    try:
        reply = exchange(args.socket, payload, args.request_timeout)
    except OSError as error:
        if restart_enabled():
            stop_resident(descriptor, f'request failed: {error}')
        raise
    reply['request_started_at'] = started
    reply['startup_wait_s'] = round(reply['started_at'] - started, 6)
    reply['resident_log'] = str(state / 'resident.log')
    write_json(args.reply, reply)
    print(json.dumps(reply), flush=True)


def serve(args):
    import DDG4
    import ROOT
    DDG4.import_geant4_class('G4RunManager', 'G4RunManager.hh')
    if not ROOT.gInterpreter.Declare('#include "' + str(Path(__file__).with_name('resident_timing.h')) + '"'):
        raise RuntimeError('Cannot load the resident event-timing action')
    if not ROOT.gInterpreter.Declare('#include "' + str(Path(__file__).with_name('resident_seed.h')) + '"'):
        raise RuntimeError("Cannot load the access to npsim's event seeder")
    state = Path(args.state_dir)
    descriptor = state / 'resident.json'
    info = json.loads(descriptor.read_text())
    launched_at = info['initialization_started_at']

    # The header as DDSim builds it. Read back from the output action it does
    # not parse on 26.12: DD4hep prints a value's inner quotes unescaped, and
    # npsim 1.10's detector actions contain quotes.
    from DDSim.Helper.Meta import Meta
    build_header, run_header, simulation = Meta.addParametersToRunHeader, {}, []

    def record_header(sim):
        run_header.update(build_header(sim))
        simulation[:] = [sim]
        return dict(run_header)

    Meta.addParametersToRunHeader = staticmethod(record_header)

    def resident_run(target):
        # DDSim hands over its kernel's handle through DD4hep 1.37, the kernel
        # itself from 1.38.
        kernel = target.get() if isinstance(target, DDG4.Kernel) else target
        output = kernel.eventAction().get('EDM4hepOutput')
        if not output:
            raise RuntimeError('The configured npsim EDM4hep output action is missing')
        if not DDG4.Interface.setPropertyKernel(kernel, 'UI', ''):
            raise RuntimeError('Cannot clear the kernel UI property')
        random = DDG4.Sim.Geant4Random.instance()
        timing = ROOT.epicprod.installTiming(kernel)
        ROOT.SetOwnership(timing, False)
        if not run_header:
            raise RuntimeError('DDSim set no run header')
        # DDSim keeps its event seeder in _eventseed through DD4hep 1.37, in the
        # list _eventseeds, one per thread, from 1.38.
        random_setup = simulation[0].random
        handles = [h for h in [getattr(random_setup, '_eventseed', None),
                               *(getattr(random_setup, '_eventseeds', None) or [])] if h]
        if len(handles) != 1:
            raise RuntimeError(f'npsim has {len(handles)} event seeders, not one')
        seeder = DDG4.Interface.toAction(handles[0])

        def set_property(name, value):
            if not DDG4.Interface.setProperty(output, name, str(value)):
                raise RuntimeError('Cannot set EDM4hep output property ' + name)

        header, sequence = dict(run_header), 0
        seed_mode = 'npsim-event-seed'
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            # Publish readiness only after initialization and listen().
            listener.bind(args.socket)
            listener.listen(1)
            info.update(status='ready', pid=os.getpid(), initialized_at=time.time(),
                        initialization_started_at=launched_at,
                        seed_mode=seed_mode, requests=0)
            write_json(descriptor, info)
            while True:
                connection, _ = listener.accept()
                with connection, connection.makefile('rwb') as stream:
                    payload = json.loads(stream.readline(1 << 20))
                    if payload.get('command') == 'stop':
                        stream.write(b'{"status":"stopped"}\n')
                        stream.flush()
                        return 1
                    started_at = time.time()
                    cpu_started = time.process_time()
                    try:
                        if payload['configuration_sha256'] != info['configuration_sha256']:
                            raise ValueError('Resident configuration mismatch')
                        count, seed, offset = (int(payload[k]) for k in ('events', 'seed', 'event_offset'))
                        if count <= 0 or seed <= 0 or offset < 0:
                            raise ValueError('Invalid request values')
                        path = str(Path(payload['output_file']).resolve())
                        if Path(path).exists():
                            raise FileExistsError(path)
                        input_range = None
                        if info.get('source_mode') == 'evgen':
                            from evgen_ranges import prepare
                            range_file = state / f'range-{sequence + 1}.hepmc3'
                            manifest = prepare(payload['input_file'], int(payload['first_event']), count,
                                               range_file, payload.get('source_id'), payload.get('ranges'))
                            control = state / 'current-range'
                            temporary = state / 'current-range.tmp'
                            positions = [at + i for at, n in sorted(manifest['ranges']) for i in range(n)]
                            temporary.write_text('\n'.join([str(range_file)] + [str(at) for at in positions]) + '\n')
                            temporary.replace(control)
                            input_range = {k: manifest[k] for k in
                                ('schema', 'source_id', 'first_event', 'events', 'ranges', 'sha256', 'started_at', 'ended_at')}
                            input_range['event_content_sha256'] = hashlib.sha256(
                                json.dumps(manifest['selected'], sort_keys=True).encode()).hexdigest()
                        set_property('Output', path)
                        set_property('EventNumberOffset', offset)
                        request_header = dict(header, **{'random.seed': str(seed),
                            'random.enableEventSeed': 'True', 'numberOfEvents': str(count),
                            'meta.eventNumberOffset': str(offset), 'outputFile': path,
                            'epicprod.seedMode': seed_mode})
                        if input_range:
                            request_header.update({'inputFiles': payload['input_file'],
                                'skipNEvents': str(payload['first_event']),
                                'epicprod.inputRangeSHA256': input_range['sha256']})
                            if payload.get('ranges'):
                                request_header['epicprod.inputRanges'] = json.dumps(payload['ranges'])
                        request_header['CommandLine'] = shlex.join(
                            [str(entry)] + args.npsim_args + ['--random.seed', str(seed),
                             '--numberOfEvents', str(count), '--meta.eventNumberOffset', str(offset),
                             '--outputFile', path])
                        set_property('RunHeader', request_header)
                        # npsim draws a gun's particle before it seeds the event:
                        # the first from the job's seed, the next from where the
                        # event before it ended. Seeding the engine here and
                        # restarting the seeder makes the request an npsim job.
                        ROOT.epicprod.restartSeeder(seeder)
                        random.setSeed(seed)
                        marker = state / 'first-event.txt'
                        marker.write_text('0\n')
                        timing.reset(str(marker))
                        progress = dict(payload, pid=os.getpid(), sequence=sequence + 1,
                                        initialization_started_at=launched_at,
                                        initialized_at=info['initialized_at'], started_at=started_at)
                        write_json(state / 'request.json', progress)
                        # Request identity and random stream must not depend on
                        # the number of requests previously handled by this slot.
                        kernel.runManager().SetRunIDCounter(0)
                        if not kernel.runEvents(count):
                            raise RuntimeError('DDG4 runEvents failed')
                        if int(ROOT.epicprod.seederSeed(seeder)) != seed:
                            raise RuntimeError("npsim's event seeder did not take the request's seed")
                        sequence += 1
                        reply = dict(status='completed', pid=os.getpid(), sequence=sequence,
                                     seed=seed, seed_mode=seed_mode, events=count,
                                     event_offset=offset, output_file=path,
                                     configuration_sha256=info['configuration_sha256'],
                                     initialization_started_at=launched_at,
                                     initialized_at=info['initialized_at'],
                                     started_at=started_at, ended_at=time.time(),
                                     first_event_at=float(timing.first) or None,
                                     last_event_at=float(timing.last) or None,
                                     cpu_s=time.process_time() - cpu_started,
                                     resident_peak_rss_kb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
                        if input_range:
                            reply['input_range'] = input_range
                        info['requests'] = sequence
                        write_json(descriptor, info)
                        write_json(state / 'request.json', reply)
                        if input_range:
                            # The reply keeps the range's identity and hashes;
                            # the file would only grow the job's work directory
                            # (the reader holds it open until the next range).
                            for done_with in (range_file, Path(str(range_file) + '.json')):
                                done_with.unlink(missing_ok=True)
                    except Exception as error:
                        info.update(status='failed', error=str(error))
                        write_json(descriptor, info)
                        reply = dict(status='failed', error=str(error), pid=os.getpid())
                    stream.write(json.dumps(reply).encode() + b'\n')
                    stream.flush()
                    if reply['status'] != 'completed':
                        raise RuntimeError(reply['error'])

    # KernelHandle is already Pythonized by DDG4. The image's entry point
    # still supplies all detector, optical-physics and particle actions.
    # DDSim runs it with kernel.run() through DD4hep 1.37 (campaign 26.07) and
    # with PyDDG4.run(kernel) from 1.38 (26.12), which left the resident
    # unreached: npsim ran its one setup event and exited (canary 42909).
    if ROOT.gSystem.Load('libDDG4Python') < 0:
        raise RuntimeError('The campaign image lacks libDDG4Python')
    DDG4.Kernel.run = resident_run
    ROOT.PyDDG4.run = resident_run
    executable = Path(os.path.realpath(shutil.which('npsim') or ''))
    entry = executable.with_name('npsim.py')
    if not entry.is_file():
        raise RuntimeError(f'Cannot locate the image npsim entry point beside {executable}')
    sys.argv = [str(entry)] + args.npsim_args
    try:
        runpy.run_path(str(entry), run_name='__main__')
    finally:
        if Path(args.socket).exists():
            Path(args.socket).unlink()
        info['status'] = 'stopped' if info.get('status') == 'ready' else info.get('status', 'failed')
        write_json(descriptor, info)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('request', 'serve', 'stop'))
    parser.add_argument('--socket', required=True)
    parser.add_argument('--state-dir')
    parser.add_argument('--reply', type=Path)
    parser.add_argument('--startup-timeout', type=int, default=600)
    parser.add_argument('--request-timeout', type=int, default=1800)
    args, remaining = parser.parse_known_args()
    args.npsim_args = remaining[1:] if remaining[:1] == ['--'] else remaining
    if args.command == 'stop':
        print(json.dumps(exchange(args.socket, {'command': 'stop'}, 10)))
    elif args.command == 'request':
        request(args)
    else:
        serve(args)


if __name__ == '__main__':
    main()
