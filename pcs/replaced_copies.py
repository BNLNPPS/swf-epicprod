"""The earlier copies a rerun into the original datasets replaces, listed
per manifest row when its spec is built (docs/EPICPROD_RETRIES.md, Where a
rerun writes). The submission doer ships the list, and each job takes out
only its own row's copies (payload replace_earlier.py), after its output is
registered."""

from collections import defaultdict, namedtuple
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


# One FULL or RECO file of a task: its DID name, level, the row it answers
# to as (directory, stem, chunk), its try, and the catalog's event count.
Held = namedtuple('Held', 'name level row number events')


def output_files(task, datasets):
    """The FULL and RECO files the task's ``datasets`` hold, ghosts and
    diverted registrations included. Reads each dataset's listing once; a
    dataset that does not exist holds nothing, and any other failure to
    read one raises. An Event Service file's row is its PanDA job and close,
    which no manifest row has."""
    from . import services
    from .commands import output_prefix, reco_row_try
    prefix, out = output_prefix(task), []
    for did in datasets:
        scope, _, name = did.partition(':')
        level = name.strip('/').partition('/')[0]
        if level not in ('FULL', 'RECO'):
            continue
        try:
            files = services.fetch_jlab_rucio_did_files(scope, name)
        except services.ServiceError as exc:
            if exc.status == 404:
                continue
            raise
        for f in files:
            file = str(f.get('name') or '')
            as_reco = file
            if level == 'FULL' and file.endswith(LEVEL_FILE_SUFFIX['FULL']):
                as_reco = ('/RECO/' + file.lstrip('/').partition('/')[2]
                           )[:-len(LEVEL_FILE_SUFFIX['FULL'])] + LEVEL_FILE_SUFFIX['RECO']
            key, number = reco_row_try(as_reco, prefix)
            if key is not None:
                out.append(Held(file, level, key[2:], number, f.get('events')))
    return out


def earlier_files(task, datasets, before):
    """The files of the tries below ``before`` (``output_files``)."""
    return [f for f in output_files(task, datasets) if f.number < before]


def replaced_copies(spec, earlier):
    """``{row number: [DID name]}`` over the manifest's rows, numbered from
    1 as text: every one of the ``earlier`` files, FULL and RECO, that the
    row's own dataset holds for its stem and chunk. Rows that replace nothing
    are left out."""
    env, rerun = spec['env'], spec['rerun']
    levels = {out['level'] for out in spec.get('outputs') or []
              if out['level'] in ('FULL', 'RECO') and f"{SCOPE}:{out['dataset']}" in rerun['datasets']}
    held = defaultdict(list)
    for f in earlier:
        named = output_name(f.name)
        if named is not None and f.level in levels:
            held[named[0]].append(f.name)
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
    layout, how the earlier files leave (``old_files``) and how many there
    are, the rows and files its own jobs replace, how long a copy is kept,
    the attempt whose rows it runs where the configuration cuts them
    otherwise now, and the file names, the first ``most`` of them."""
    rerun = spec.get('rerun') or {}
    replaces = spec.get('replaces') or {}
    names = [n for row in replaces.values() for n in row]
    return {'try': rerun.get('try'), 'original_datasets': bool(rerun.get('original_datasets')),
            'reason': rerun.get('reason') or '', 'old_files': rerun.get('old_files') or '',
            'earlier_files': rerun.get('earlier_files') or 0, 'rows_of': rerun.get('rows_of'),
            'rows': len(replaces), 'files': len(names),
            'keep_s': int((spec.get('env') or {}).get(KEEP_ENV) or 0),
            'names': names if most is None else names[:most]}
