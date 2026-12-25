#!/usr/bin/env python3
"""Point GREX's, or with --site osg the OSG production queue's, live native
template at another staged runtime (docs/NATIVE_PILOT_CANARY.md, GREX;
docs/OSG_SUBMISSION.md).

Runs as root on pandaharvester01 for GREX, on osgsub01 for OSG. Every asset path of the template names one
runtime directory under harvester_common; this replaces that directory and
the ``+EpicprodNative`` tag and changes nothing else (resources, lifetime,
CE, Harvester identities stay). The template is read only when its SHA-256
is the one given; every file the new template names must exist. Without
--apply it prints the change. With --apply the old template is kept beside
it as ``<template>.before-<label>-<UTC stamp>`` and the new one replaces it
atomically. Harvester reads the template at each submission; workers already
submitted keep their transferred runtime.

    retarget-native-grex.py --runtime /data/atlpan/harvester_common/native-grex-X \\
        --tag grex-X --label X --expected-sha256 <current> [--apply]
    retarget-native-grex.py --site osg --runtime /var/data/atlpan/harvester_common/native-X \\
        --tag X --label X --expected-sha256 <current> [--es] [--apply]

--es also makes the template's pilots able to run Event Service jobs: the
runtime's channel archive is shipped with them and ES_SETTINGS joins their
environment. Ordinary jobs read none of these settings.
"""
import argparse
import difflib
import hashlib
import os
from pathlib import Path
import re
import shutil
import time

# Per site: the live template, the directory holding the runtimes, and the
# runtime directories' name prefix.
SITES = {
    'grex': ('/data/atlpan/harvester_common/submit_pilot3_pull_umgrex.sdf',
             '/data/atlpan/harvester_common/', 'native-grex-'),
    'osg': ('/var/data/atlpan/harvester_common/submit_pilot2_pull_bnl_osg.sdf',
            '/var/data/atlpan/harvester_common/', 'native-'),
}
# What an Event Service pilot is told (docs/NATIVE_PILOT_CANARY.md, OSG Event
# Service test): the channel shipped with it, the executor, the batched channel,
# slots in the image the pilot already runs in, and the slots its cores allow.
ES_CHANNEL = 'es-channel.tar.gz'
ES_SETTINGS = (f'EPICPROD_ES_CHANNEL={ES_CHANNEL}', 'PILOT_ES_EXECUTOR_TYPE=generic',
               'EPICPROD_SWITCH_ES_BATCH_CHANNEL=1', 'EPICPROD_ES_STAGEOUT_GAP=300',
               'EPICPROD_SWITCH_ES_SLOT_IN_PLACE=1', 'ATHENA_PROC_NUMBER={nCoreTotal}')
TAG = re.compile(r'(?m)^\+EpicprodNative\s*=\s*"[^"\n]*"\s*$')


def retarget(text, runtime, tag, site='grex'):
    _, root, prefix = SITES[site]
    runtime_path = re.compile(re.escape(root) + '(' + re.escape(prefix) + r'[A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)')
    names = {m.group(1) for m in runtime_path.finditer(text)}
    if len(names) != 1:
        raise ValueError(f'expected one runtime directory in the template, found {sorted(names)}')
    new_name = Path(runtime).name
    if str(Path(runtime).parent) + '/' != root or not new_name.startswith(prefix):
        raise ValueError(f'the runtime must be a {prefix}* directory under {root}')
    if len(TAG.findall(text)) != 1 or not re.fullmatch(r'[A-Za-z0-9._-]+', tag):
        raise ValueError('expected one +EpicprodNative line and a plain tag')
    out = text.replace(root + names.pop() + '/', root + new_name + '/')
    out = TAG.sub(f'+EpicprodNative = "{tag}"', out)
    missing = [m.group(0) for m in runtime_path.finditer(out) if not os.path.isfile(m.group(0))]
    if missing:
        raise ValueError('files the new template names are missing: ' + ', '.join(missing))
    return out


def event_service(text, runtime):
    """The template with the channel shipped and ES_SETTINGS in its environment."""
    if ES_CHANNEL in text or any(s.split('=')[0] + '=' in text for s in ES_SETTINGS):
        raise ValueError('the template already carries Event Service settings')
    environment = re.findall(r'(?m)^environment = "[^"\n]*"$', text)
    inputs = re.findall(r'(?m)^transfer_input_files = \S+$', text)
    if len(environment) != 1 or len(inputs) != 1 or 'request_cpus = {nCoreTotal}' not in text:
        raise ValueError('expected one environment line, one transfer_input_files line and the core placeholder')
    channel = Path(runtime) / ES_CHANNEL
    if not channel.is_file():
        raise ValueError(f'the runtime ships no channel: {channel}')
    text = text.replace(environment[0], environment[0][:-1] + ' ' + ' '.join(ES_SETTINGS) + '"')
    return text.replace(inputs[0], f'{inputs[0]},{channel}')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--site', choices=sorted(SITES), default='grex')
    ap.add_argument('--template', help="default: the site's live template")
    ap.add_argument('--runtime', required=True)
    ap.add_argument('--tag', required=True)
    ap.add_argument('--label', required=True, help='names the backup')
    ap.add_argument('--expected-sha256', required=True)
    ap.add_argument('--es', action='store_true', help='the pilots also run Event Service jobs')
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    path = Path(a.template or SITES[a.site][0])
    before = path.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    if digest != a.expected_sha256:
        raise SystemExit(f'template is {digest}, not the expected {a.expected_sha256}; nothing changed')
    after = retarget(before.decode(), a.runtime, a.tag, a.site)
    if a.es:
        after = event_service(after, a.runtime)
    print(''.join(difflib.unified_diff(before.decode().splitlines(True), after.splitlines(True),
                                       str(path), str(path) + ' (new)')), end='')
    print('before', digest)
    print('after ', hashlib.sha256(after.encode()).hexdigest())
    if not a.apply:
        print('plan only; --apply installs it')
        return
    backup = path.with_name(path.name + f'.before-{a.label}-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}')
    shutil.copy2(path, backup)
    tmp = path.with_name(path.name + '.new')
    tmp.write_text(after)
    shutil.copystat(path, tmp)
    st = path.stat()
    os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)
    print('installed; backup', backup)


if __name__ == '__main__':
    main()
