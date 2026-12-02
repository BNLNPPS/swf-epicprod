"""The files behind a delivered event count (CAMPAIGN_DELIVERY.md, The
delivery basis).

The daily delivery record (analytics/delivery_daily.py) keeps counts: per
physics configuration and edition, the files and events delivered. This
store keeps the files those counts were summed from, written by the same
build from the same inventory, so a count can be opened into its Rucio
datasets and its file list. One row per delivered file of a mapped
location, with its standing in the count:

- ``counted``: in the count.
- ``superseded``: a copy of a manifest row that another copy stands
  for (``delivery_daily.count_each_row_once``): a later try's, within
  one try the one registered later, or a measured copy where this one
  has no measured events; left out.
- ``after_record``: registered after the last complete day the record
  covers; it joins the count at the next build.

A counted file with no measured events (``events`` NULL) is in the file
count and adds no events. Files of a location no task output maps are in
no configuration's count and are not stored.

The store is rewritten whole by each applied rebuild and swapped in with
one rename, so a reader sees one build or the next, never a mixture.
"""
import os
import sqlite3

DEFAULT_DB = '/data/wenauseic/swf-delivery/delivery_basis.sqlite'
COUNTED, SUPERSEDED, AFTER_RECORD = 'counted', 'superseded', 'after_record'
STANDING_TEXT = {COUNTED: 'counted',
                 SUPERSEDED: 'superseded by a later copy of its row',
                 AFTER_RECORD: 'registered after the record'}

SCHEMA = (
    'CREATE TABLE files ('
    ' name TEXT PRIMARY KEY, location TEXT, campaign TEXT, pc TEXT,'
    ' edition TEXT, day TEXT, registered TEXT, bytes INTEGER,'
    ' events INTEGER, standing TEXT)',
    'CREATE INDEX files_pc ON files(campaign, pc, edition, location)',
    'CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)',
)


def file_row(name, registered, day, nbytes, events, kept, mapped):
    """One inventory file as the builder hands it over: ``kept`` is
    whether it stands for its manifest row (False for a copy
    another copy of its row superseded), ``mapped``
    its location's (campaign, pc label, edition)."""
    campaign, pc, edition = mapped
    return {'name': name, 'location': '/'.join(name.split('/')[:-1]),
            'campaign': campaign, 'pc': pc, 'edition': edition, 'day': day,
            'registered': registered, 'bytes': int(nbytes or 0),
            'events': events, 'kept': bool(kept)}


def standing(row, through_day):
    """A file's standing in the count of a record complete through
    ``through_day`` (an ISO day; None when the record has no day yet)."""
    if not row['kept']:
        return SUPERSEDED
    if through_day is None or row['day'] > through_day:
        return AFTER_RECORD
    return COUNTED


def write_store(rows, *, through_day, built_at, path=DEFAULT_DB):
    """Write the basis of one build and swap it in. ``rows`` are
    ``file_row`` dicts; returns the rows written."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    scratch = f'{path}.building'
    if os.path.exists(scratch):
        os.remove(scratch)
    db = sqlite3.connect(scratch)
    try:
        for statement in SCHEMA:
            db.execute(statement)
        db.executemany(
            'INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?)',
            ((r['name'], r['location'], r['campaign'], r['pc'], r['edition'],
              r['day'], r['registered'], r['bytes'], r['events'],
              standing(r, through_day)) for r in rows))
        db.executemany('INSERT INTO meta VALUES (?,?)',
                       (('through_day', through_day or ''),
                        ('built_at', built_at or '')))
        db.commit()
        written = db.execute('SELECT COUNT(*) FROM files').fetchone()[0]
    finally:
        db.close()
    os.replace(scratch, path)
    return written


def _open(path):
    if not os.path.exists(path):
        return None
    return sqlite3.connect(f'file:{path}?mode=ro', uri=True)


def read_basis(campaign, pc, edition, path=DEFAULT_DB):
    """The datasets behind one configuration's count on one edition:
    ``{'available', 'through_day', 'built_at', 'datasets': [...],
    'totals': {...}}``. Each dataset carries its counted files, events
    and bytes, its counted files with no measured events, and the files
    left out by standing. ``available`` is False when no store has been
    written yet."""
    db = _open(path)
    if db is None:
        return {'available': False, 'datasets': [], 'totals': {}}
    try:
        meta = dict(db.execute('SELECT key, value FROM meta'))
        found = {}
        for location, state, files, events, nbytes, unmeasured, first, last in db.execute(
                'SELECT location, standing, COUNT(*), COALESCE(SUM(events), 0),'
                ' COALESCE(SUM(bytes), 0), SUM(events IS NULL), MIN(day), MAX(day)'
                ' FROM files WHERE campaign=? AND pc=? AND edition=?'
                ' GROUP BY location, standing', (campaign, pc, edition)):
            entry = found.setdefault(location, {
                'location': location, 'files': 0, 'events': 0, 'bytes': 0,
                'unmeasured': 0, SUPERSEDED: 0, AFTER_RECORD: 0,
                'first_day': '', 'last_day': ''})
            if state == COUNTED:
                entry.update(files=files, events=events, bytes=nbytes,
                             unmeasured=unmeasured or 0,
                             first_day=first, last_day=last)
            else:
                entry[state] = files
    finally:
        db.close()
    datasets = sorted(found.values(), key=lambda d: d['location'])
    totals = {key: sum(d[key] for d in datasets)
              for key in ('files', 'events', 'bytes', 'unmeasured',
                          SUPERSEDED, AFTER_RECORD)}
    return {'available': True, 'through_day': meta.get('through_day', ''),
            'built_at': meta.get('built_at', ''), 'datasets': datasets,
            'totals': totals}


def read_files(campaign, pc, edition, location=None, path=DEFAULT_DB,
               limit=None, offset=0):
    """The files of one configuration and edition, counted first, each
    ``{'name', 'location', 'registered', 'bytes', 'events', 'standing'}``;
    ``location`` narrows to one dataset."""
    db = _open(path)
    if db is None:
        return []
    query = ('SELECT name, location, registered, bytes, events, standing'
             ' FROM files WHERE campaign=? AND pc=? AND edition=?')
    args = [campaign, pc, edition]
    if location:
        query += ' AND location=?'
        args.append(location)
    query += ' ORDER BY (standing != ?), location, name'
    args.append(COUNTED)
    if limit is not None:
        query += ' LIMIT ? OFFSET ?'
        args += [int(limit), int(offset)]
    try:
        return [dict(zip(('name', 'location', 'registered', 'bytes',
                          'events', 'standing'), row))
                for row in db.execute(query, args)]
    finally:
        db.close()


def evgen_sources_of(tasks):
    """The EVGEN datasets a set of tasks was produced from, each once and
    in order of name: ``{'did', 'in_rucio', ...}``. A task's matched
    Rucio inputs (``ProdTask.inputs``) are datasets Rucio holds; where a
    task has none, the /EVGEN paths it names (``ProdTask.evgen_paths``)
    are given as scope ``epic`` datasets not matched in Rucio. Each also
    carries ``scope`` and its name without the leading slash, for a link."""
    found = {}
    for task in tasks:
        matched = [str(entry.get('did') or '') for entry in task.inputs or []
                   if isinstance(entry, dict)]
        matched = [did for did in matched if did]
        for did in matched:
            scope, _, name = did.partition(':') if ':' in did else ('epic', '', did)
            name = '/' + name.lstrip('/')
            found[name] = {'did': f'{scope}:{name}', 'scope': scope,
                           'name': name.lstrip('/'), 'in_rucio': True}
        if not matched:
            for path in task.evgen_paths or []:
                name = '/' + str(path).lstrip('/')
                found.setdefault(name, {'did': f'epic:{name}', 'scope': 'epic',
                                        'name': name.lstrip('/'), 'in_rucio': False})
    return [found[name] for name in sorted(found)]


def evgen_sources(campaign, pc, edition):
    """The EVGEN datasets the outputs of one configuration and edition
    of a campaign were produced from: the inputs of its tasks, from the
    PCS records (``evgen_sources_of``). Reads the database only."""
    from pcs.models import ProdTask

    return evgen_sources_of(
        ProdTask.objects
        .filter(campaign__name=campaign, dataset__physics_config__label=pc,
                dataset__detector_version=edition)
        .select_related('dataset'))
