"""Dataset check: the output datasets of every task that has ended, read
from the catalog and compared with the jobs the task was submitted to run
(docs/EPICPROD_VALIDATION.md, Dataset check).

Each attempt records at its submission the rows of its job manifest
(pcs/manifests.py) and the output datasets created for it
(``PandaTasks.metadata['output_datasets']``). One job delivers one file, so
the two fix what the datasets must hold. The check names what differs:

- ``missing``: rows with no file with an available replica in any try;
- ``doubled``: rows with more than one file in one dataset;
- ``no_file``: entries with no available replica on any storage;
- ``unexpected``: files that belong to no row.

An Event Service attempt owes events, not a file a job; its datasets are read
by ``dataset_check_es``.

A task that ended is checked at every cycle for a day, then for as long as
its last finding is not sound, so a repair (a residual rerun, an accepted
loss, a file taken out of its dataset) clears it. The findings are one
cached product, ``dataset_check``, which the ``dataset_content`` alarm
reads. Nothing is written to Rucio.
"""
import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .commands import output_prefix, reco_row_key, reco_row_try, sample_since

logger = logging.getLogger(__name__)

PRODUCT = 'dataset_check'
ENDED = ('done', 'finished')
# How far back a task that ended is first looked for: a cycle that did not
# run for some days misses none.
LOOKBACK = timedelta(days=14)
# A sound task is read again until this long after its end: a job that
# outlived it can still register.
SETTLED = timedelta(hours=24)
# An output that waits at BNL for its catalog entry is registered by the stash
# drain, twice an hour (RUCIO_FAILOVER_STASH.md): a row is missing only then.
GRACE = timedelta(hours=2)
SAMPLE = 5
WORKERS = 4


def _reco_name(name):
    """The RECO name of the row a FULL file delivers; a RECO name itself."""
    if name.startswith('/FULL/'):
        name = '/RECO/' + name[len('/FULL/'):].replace('.edm4hep.root', '.eicrecon.edm4eic.root')
    return name


def _row_key(name, prefix):
    """The manifest row a RECO or FULL file delivers: (dir, stem, chunk)."""
    key = reco_row_key(_reco_name(name), prefix)
    return key[2:] if key else None


def read_dataset(did):
    """(the file names of one dataset, those with no available replica)."""
    from .services import (fetch_jlab_rucio_dataset_arrival, fetch_jlab_rucio_did_files,
                           fetch_jlab_rucio_unarrived_files)
    scope, sep, name = did.partition(':')
    if not sep:
        scope, name = 'epic', did
    files = [str(f.get('name') or '') for f in fetch_jlab_rucio_did_files(scope, name)]
    whole = not files or any(r.get('length') == r.get('available_length') == len(files)
                             for r in fetch_jlab_rucio_dataset_arrival(scope, name))
    return files, set() if whole else fetch_jlab_rucio_unarrived_files(scope, files)


def read_events(did):
    """({file name: its event count in the catalog} of one dataset, those with
    no available replica)."""
    from .services import fetch_jlab_rucio_did_files
    scope, sep, name = did.partition(':')
    if not sep:
        scope, name = 'epic', did
    counts = {str(f.get('name') or ''): int(f.get('events') or 0) for f in fetch_jlab_rucio_did_files(scope, name)}
    return counts, read_dataset(did)[1]


def compare(rows, datasets, prefix='', excluded=()):
    """What the datasets hold against the rows (``dir, stem, chunk``).

    ``datasets`` is {name: (files, files with no available replica)}. Every
    level of output (RECO, and FULL where the task keeps it) owes every row."""
    rows, excluded = set(rows), set(excluded)
    out = {'jobs': len(rows), 'files': 0, 'missing': [], 'doubled': [], 'no_file': [], 'unexpected': []}
    held = defaultdict(set)
    for name, (files, absent) in sorted(datasets.items()):
        level = name.lstrip('/').split('/', 1)[0]
        held[level]
        copies = defaultdict(list)
        out['files'] += len(files)
        for f in files:
            key = _row_key(f, prefix)
            if key not in rows:
                out['unexpected'].append(f)
                continue
            copies[key].append(f)
            if f in absent:
                out['no_file'].append(f)
            else:
                held[level].add(key)
        out['doubled'] += [sorted(c) for c in copies.values() if len(c) > 1]
    for level, keys in sorted(held.items()):
        out['missing'] += [f'{level} {row_label(k)}' for k in sorted(rows - keys - excluded)]
    return out


def row_label(key):
    return f'{"/".join(key[:2])}.{key[2]}'


def _attempts(task):
    return [p for p in task.panda_tasks.all() if p.jedi_task_id]


def owed(task):
    """(the attempt that ran every job, the output datasets of all attempts,
    the attempt's manifest rows, the key each row delivers under)."""
    from . import manifests
    since = sample_since(task)
    names = sorted({str(d['dataset']).split(':', 1)[-1] for p in _attempts(task) if int(p.try_number) >= since
                    for d in (p.metadata or {}).get('output_datasets') or [] if d.get('dataset')
                    and str(d.get('level') or 'RECO').upper() in ('RECO', 'FULL')})
    if not names:
        raise ValueError('no output dataset on the record of its attempts')
    # After a sample is made again, the rows are those of its new attempts
    # (EPICPROD_RETRIES.md, Where a rerun writes).
    attempt = manifests.choose_attempt(task, since=since)
    record = manifests.record_of(attempt)
    if not record:
        raise ValueError(f'no job manifest on the record of attempt {attempt.jedi_task_id}')
    lines = manifests.expand(record)
    keys = []
    for row in lines:
        head, _, stem = row[0].rpartition('/')
        keys.append((head, stem, f'{row[3]:04d}'))
    return attempt, names, lines, keys


def check_task(task, ended_at, now=None):
    """The finding for one task whose attempts have all ended."""
    from . import accepted_loss, residual_exclusions
    now = now or datetime.now(timezone.utc)
    attempts = _attempts(task)
    finding = {'task': task.composed_name or task.name, 'task_id': task.pk, 'jedi_task_id': max(p.jedi_task_id for p in attempts),
               'ended_at': ended_at.isoformat(), 'checked_at': now.isoformat(), 'error': '', 'sound': False}
    try:
        attempt, names, lines, keys = owed(task)
        excluded = set()
        for p in attempts:
            chosen = (p.metadata or {}).get('residual_exclusion')
            if chosen and chosen.get('of') == attempt.jedi_task_id:
                excluded |= {keys[s - 1] for s in residual_exclusions.excluded_rows(attempt, lines, chosen)}
        lost = accepted_loss.accepted_rows(attempt, lines)
        excluded |= {keys[s - 1] for s in lost}
        since, prefix = sample_since(task), output_prefix(task)
        # A file of the sample a later try replaces is not this sample's row.
        held = {n: ([f for f in files if (reco_row_try(_reco_name(f), prefix)[1] or since) >= since], absent)
                for n, (files, absent) in ((n, read_dataset(n)) for n in names)}
        found = compare(keys, held, prefix, excluded)
    except Exception as e:                                    # noqa: BLE001
        logger.warning('dataset check of %s: %s', finding['task'], e)
        finding['error'] = f'{type(e).__name__}: {e}'[:300]
        return finding
    if now - ended_at < GRACE:
        finding['awaited'], found['missing'] = len(found['missing']), []
    finding['datasets'] = names
    finding['excluded'] = len(excluded)
    finding['accepted_loss'] = len(lost)
    for what, value in found.items():
        if isinstance(value, list):
            finding[what] = len(value)
            finding[f'{what}_sample'] = value[:SAMPLE]
        else:
            finding[what] = value
    finding['sound'] = not (found['missing'] or found['doubled'] or found['no_file'] or found['unexpected'])
    return finding


def _outputs(attempt):
    """The RECO and FULL datasets created for one attempt."""
    return sorted({str(d['dataset']).split(':', 1)[-1] for d in (attempt.metadata or {}).get('output_datasets') or []
                   if d.get('dataset') and str(d.get('level') or 'RECO').upper() in ('RECO', 'FULL')})


def check_es_task(task, ended_at, now=None):
    """The finding for one Event Service task: its Event Service attempts,
    each against the events it was given. ``missing`` and ``doubled`` count
    events. The ordinary attempts of the same task are not read, nor those
    whose sample a later attempt made again (``sample_since``)."""
    from . import dataset_check_es as es
    now = now or datetime.now(timezone.utc)
    attempts = sorted(_attempts(task), key=lambda p: p.jedi_task_id)
    finding = {'task': task.composed_name or task.name, 'task_id': task.pk, 'unit': 'event',
               'jedi_task_id': attempts[-1].jedi_task_id, 'ended_at': ended_at.isoformat(),
               'checked_at': now.isoformat(), 'error': '', 'sound': False}
    try:
        marked = _event_service([p.jedi_task_id for p in attempts])
        since, tries = sample_since(task), {int(p.try_number) for p in attempts}
        attempts = [p for p in attempts if p.jedi_task_id in marked and int(p.try_number) >= since]
        others = tries - {int(p.try_number) for p in attempts}
        if not attempts or not any(_outputs(p) for p in attempts):
            raise ValueError('no output dataset on the record of its Event Service attempts')
        names = sorted({n for p in attempts for n in _outputs(p)})
        held = {n: read_events(n) for n in names}
        ran = [es.read_attempt(p.jedi_task_id) for p in attempts]
        prefix = output_prefix(task)
        shares = es.shares([{f: n for d in _outputs(p) for f, n in held[d][0].items()} for p in attempts], ran,
                           lambda f: reco_row_try(_reco_name(f), prefix)[1] in others)
        absent = {f for _, gone in held.values() for f in gone}
        ran = [(owed, es.with_unsettled(owed, closes, jobs, files), recorded, jobs)
               for (owed, closes, recorded, jobs), files in zip(ran, shares)]
        found = [es.compare(*r, files, absent & set(files)) for r, files in zip(ran, shares)]
        jobs = sum(len(r[3]) for r in ran)
        between = es.repeated_between([
            (int(((p.metadata or {}).get('event_service') or {}).get('input_offset') or 0), r[0], r[1], set(files) - absent)
            for p, r, files in zip(attempts, ran, shares)])
    except Exception as e:                                    # noqa: BLE001
        logger.warning('dataset check of %s: %s', finding['task'], e)
        finding['error'] = f'{type(e).__name__}: {e}'[:300]
        return finding
    es.settle(found)
    finding.update(datasets=names, jobs=jobs, files=sum(f['files'] for f in found),
                   events=sum(f['events'] for f in found), excluded=0, accepted_loss=0)
    for what in ('missing', 'doubled'):
        finding[what] = sum(f[what] for f in found)
        finding[f'{what}_sample'] = [s for f in found for s in f[f'{what}_sample']][:SAMPLE]
    finding['doubled'] += sum(between.values())
    finding['doubled_sample'] = ([f'{n} events of {label} in two attempts' for label, n in sorted(between.items())]
                                 + finding['doubled_sample'])[:SAMPLE]
    if now - ended_at < GRACE:
        finding.update(awaited=finding['missing'], missing=0, missing_sample=[])
    for what in ('no_file', 'unexpected'):
        listed = [n for f in found for n in f[what]]
        finding[what], finding[f'{what}_sample'] = len(listed), listed[:SAMPLE]
    finding['sound'] = not any(finding[k] for k in ('missing', 'doubled', 'no_file', 'unexpected'))
    return finding


def _event_service(jedi_task_ids):
    """Those of the PanDA tasks that ran as Event Service."""
    from django.db import connections
    with connections['panda'].cursor() as cur:
        cur.execute('SELECT jeditaskid FROM doma_panda.jedi_tasks WHERE jeditaskid = ANY(%s) '
                    'AND COALESCE(eventservice, 0) <> 0', [list(jedi_task_ids)])
        return {row[0] for row in cur.fetchall()}


def _ended_tasks(now):
    """{PCS task: when its last attempt ended}, for tasks with every attempt
    ended, the last within LOOKBACK. Trials are left out."""
    from django.db import connections
    from .models import PandaTasks
    with connections['panda'].cursor() as cur:
        cur.execute("SELECT jeditaskid, status, modificationtime FROM doma_panda.jedi_tasks "
                    "WHERE modificationtime > %s OR status NOT IN "
                    "('done', 'finished', 'failed', 'aborted', 'broken')",
                    [(now - LOOKBACK).replace(tzinfo=None)])
        jedi = {row[0]: row[1:] for row in cur.fetchall()}
    recent = [t for t, (status, _) in jedi.items() if status in ENDED]
    out = {}
    for p in (PandaTasks.objects.filter(jedi_task_id__in=recent)
              .select_related('prod_task', 'prod_task__dataset').prefetch_related('prod_task__panda_tasks')):
        task = p.prod_task
        meta = (task.dataset.metadata if task.dataset_id else None) or {}
        if task in out or meta.get('trial'):
            continue
        states = [jedi[a.jedi_task_id] for a in _attempts(task) if a.jedi_task_id in jedi]
        if all(status in ENDED + ('failed', 'aborted', 'broken') for status, _ in states):
            out[task] = max(when for _, when in states).replace(tzinfo=timezone.utc)
    return out


def due(ended_at, last, now):
    """Whether a task is read at this cycle, by its last finding."""
    return (not last or not last.get('sound') or last.get('ended_at') != ended_at.isoformat()
            or now - ended_at < SETTLED)


def run_cycle(now=None, store=True):
    """Check the tasks that are due and keep every ended task's finding.
    Returns the product: {checked_at, checked, tasks: {name: finding}}."""
    from django.db import connections
    from monitor_app.cached_product import get_product
    from monitor_app.models import CachedProduct
    now = now or datetime.now(timezone.utc)
    row = CachedProduct.objects.filter(key=PRODUCT).first()
    before = ((row.value if row else None) or {}).get('tasks') or {}
    ended = _ended_tasks(now)
    # A task found unsound stays until it is sound, past the look-back.
    findings = {name: f for name, f in before.items() if not f.get('sound')}
    todo = []
    for task, when in ended.items():
        name = task.composed_name or task.name
        if due(when, before.get(name), now):
            todo.append((task, when))
        else:
            findings[name] = before[name]
    known = {t.composed_name or t.name for t in ended}
    old = {f['task_id']: f for name, f in findings.items() if name not in known}
    if old:
        from .models import ProdTask
        for task in ProdTask.objects.filter(pk__in=list(old)).prefetch_related('panda_tasks'):
            todo.append((task, datetime.fromisoformat(old[task.pk]['ended_at'])))

    def one(item):
        try:
            check = check_es_task if (item[0].overrides or {}).get('event_service') else check_task
            return check(*item, now=now)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(WORKERS) as pool:
        for finding in pool.map(one, todo):
            findings[finding['task']] = finding
    value = {'checked_at': now.isoformat(), 'checked': len(todo), 'tasks': findings}
    if store:
        get_product(PRODUCT, lambda: value, ttl_seconds=24 * 3600, refresh=True)
    return value
