"""The earlier copies a rerun into the original datasets replaces, listed
per manifest row when its spec is built (docs/EPICPROD_RETRIES.md, Where a
rerun writes). The submission doer ships the list, and each job takes out
only its own row's copies (payload replace_earlier.py), after its output is
registered."""

from collections import defaultdict
from pathlib import PurePosixPath

from swf_epicprod.output_datasets import LEVEL_FILE_SUFFIX, manifest_row, output_tag
from swf_epicprod.payload.replace_earlier import output_name

# The SysConfig setting: hours a replaced copy with data is kept under a
# rule of its own after it leaves the dataset. 0 keeps none: storage
# deletes a file no rule holds at once.
KEEP_HOURS_KEY = 'rerun_replaced_keep_hours'
DEFAULT_KEEP_HOURS = 48
KEEP_ENV = 'EPICPROD_SWITCH_REPLACED_KEEP_S'
SCOPE = 'epic'
# File names a preview shows; the counts are always of all of them.
PREVIEW_NAMES = 200


def keep_seconds():
    """The setting in seconds. Raises ValueError when it is no number of
    hours, rather than run a rerun without the margin someone meant."""
    from monitor_app.models import SysConfig
    value = SysConfig.get_setting(KEEP_HOURS_KEY, DEFAULT_KEEP_HOURS)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f'the setting {KEEP_HOURS_KEY} is {value!r}, not a number of hours')
    return int(value * 3600)


def replaced_copies(spec):
    """``{row number: [DID name]}`` over the manifest's rows, numbered from
    1 as text: every file of an earlier try, FULL and RECO, that the row's
    dataset holds for its stem and chunk, ghosts and diverted registrations
    included. Rows that replace nothing are left out. Reads the listing of
    each of the task's own datasets once; a dataset that does not exist
    holds nothing, and any other failure to read one raises."""
    from . import services
    env, rerun = spec['env'], spec['rerun']
    held = defaultdict(list)
    levels = set()
    for out in spec.get('outputs') or []:
        if out['level'] not in ('FULL', 'RECO') or f"{SCOPE}:{out['dataset']}" not in rerun['datasets']:
            continue
        try:
            files = services.fetch_jlab_rucio_did_files(SCOPE, out['dataset'])
        except services.ServiceError as exc:
            if exc.status == 404:
                continue
            raise
        levels.add(out['level'])
        for name in (str(f.get('name') or '') for f in files):
            named = output_name(name)
            if named is not None and named[1] < rerun['try']:
                held[named[0]].append(name)
    prefix = f"{env['TAG_SUFFIX']}_" if env.get('TAG_SUFFIX') else ''
    out = {}
    for number, row in enumerate(spec['csvRows'], 1):
        file_col, _ext, _events, chunk = manifest_row(row)
        stem = prefix + PurePosixPath(file_col).name
        names = []
        for level in sorted(levels):
            work = (f'/{level}/{output_tag(env, file_col)}', stem, chunk, LEVEL_FILE_SUFFIX[level])
            names += sorted(held.get(work, ()))
        if names:
            out[str(number)] = names
    return out


def summary(spec, most=None):
    """What the spec's rerun replaces, for a preview or a record: the
    layout, the rows and files counted, how long a copy is kept, and the
    file names, the first ``most`` of them."""
    rerun = spec.get('rerun') or {}
    replaces = spec.get('replaces') or {}
    names = [n for row in replaces.values() for n in row]
    return {'try': rerun.get('try'), 'original_datasets': bool(rerun.get('original_datasets')),
            'reason': rerun.get('reason') or '', 'rows': len(replaces), 'files': len(names),
            'keep_s': int((spec.get('env') or {}).get(KEEP_ENV) or 0),
            'names': names if most is None else names[:most]}
