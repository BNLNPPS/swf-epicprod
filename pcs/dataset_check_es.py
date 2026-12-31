"""The dataset check of Event Service attempts (docs/EPICPROD_VALIDATION.md,
Dataset check).

An Event Service job registers its events in closes, files that hold whatever
units had finished, so what its dataset owes is events and not one file a job.
PanDA's input records say which events an attempt was given, each job's
harness record says which events each close holds, and the catalog says which
closes exist:

- ``missing``: events given to the attempt that no close with an available
  replica holds;
- ``doubled``: events that two closes of the dataset hold, of one attempt or
  of two that share it (``repeated_between``). A clean copy
  (``scripts/es-dedup.py``, a "d" after the close index) holds what its
  original held without the repeated events, so it repeats none;
- ``no_file`` and ``unexpected``: files, as for ordinary tasks.

The closes of a job whose record was never filed are counted by the event
count each file carries in the catalog. A close whose job ended before it
settled counts once its file is there (``with_unsettled``).
"""
import json
import re
from collections import defaultdict
from types import SimpleNamespace

from swf_epicprod.es_closeout import unit_ranges

SUFFIX = '.eicrecon.edm4eic.root'
# <stem>.<pandaid>.<close>, "d" for a clean copy, the try of a rerun into the
# original datasets, the mark of a derived name (scripts/es-dedup.py).
CLOSE = re.compile(r'\.(?P<job>\d+|loopback)\.(?P<close>\d{4,})(?P<clean>d?)'
                   r'(?P<rest>(?:\.try\d+)?(?:\.p\w+)?' + re.escape(SUFFIX) + r')$')

# One row for each job with a record, for each close it names, and for each
# range of events a close holds. A record is large and stored compressed:
# it is taken out once a job (OFFSET 0 keeps the planner from repeating it).
RECORDS = """
SELECT j.pandaid, x.close, x.did, x.item, x.first, x.last
FROM {table} j
CROSS JOIN LATERAL (SELECT j.data -> 'es_record' -> 'record' AS r OFFSET 0) q
CROSS JOIN LATERAL (
    SELECT NULL AS close, NULL AS did, NULL AS item, NULL::bigint AS first, NULL::bigint AS last
    UNION ALL
    SELECT c ->> 'index', c ->> 'did', NULL, NULL, NULL
    FROM jsonb_array_elements(CASE WHEN jsonb_typeof(q.r -> 'closes') = 'array' THEN q.r -> 'closes' END) c
    UNION ALL
    SELECT h.close, NULL, h.item, lower(e), upper(e)
    FROM (SELECT u ->> 'close' AS close, split_part(u ->> 'unit_id', '-', 3) AS item,
                 range_agg(int8range((s ->> 0)::bigint, (s ->> 1)::bigint, '[]')) AS held
          FROM jsonb_array_elements(CASE WHEN jsonb_typeof(q.r -> 'done') = 'array' THEN q.r -> 'done' END) u,
               -- es_closeout.unit_ranges: a unit of any ranges names each in ``ranges``
               jsonb_array_elements(CASE WHEN jsonb_typeof(u -> 'ranges') = 'array' THEN u -> 'ranges'
                   ELSE jsonb_build_array(jsonb_build_array(u -> 'range' -> 'startEvent',
                                                            u -> 'range' -> 'lastEvent')) END) s
          GROUP BY 1, 2) h, unnest(h.held) e
) x
WHERE j.pandaid = ANY(%s) AND jsonb_typeof(q.r) = 'object'
"""


def job_of(name):
    """The PanDA job in a close's name, <stem>.<pandaid>.<close>[.tryN]SUFFIX, or None."""
    m = CLOSE.search(name.rsplit('/', 1)[-1])
    return int(m['job']) if m and m['job'].isdigit() else None


def close_of(name):
    """(PanDA job, close index) of a close's name, or None."""
    m = CLOSE.search(name.rsplit('/', 1)[-1])
    return (int(m['job']), int(m['close'])) if m and m['job'].isdigit() else None


def original_of(name):
    """The close a clean copy was made from; the name itself for any other."""
    m = CLOSE.search(name)
    return name[:m.start('clean')] + m['rest'] if m and m['clean'] else name


def shares(files, attempts, elsewhere=lambda name: False):
    """The files each attempt answers for. Attempts that write into the same
    datasets (EPICPROD_RETRIES.md, Where a rerun writes) each find the files
    of all there: ``files`` is, per attempt, {file name: events} of its
    datasets, ``attempts`` what ``read_attempt`` gave for each. A file is of
    the attempt whose job wrote it. One of no job is the first attempt's that
    finds it, unless it is of an attempt not checked (``elsewhere``)."""
    def wrote(name, attempt):
        _owed, closes, _recorded, jobs = attempt
        return name in closes or original_of(name) in closes or job_of(name) in jobs

    out, taken = [], set()
    for i, (names, attempt) in enumerate(zip(files, attempts)):
        others = attempts[:i] + attempts[i + 1:]
        mine = {}
        for name, events in names.items():
            if not wrote(name, attempt):
                if name in taken or elsewhere(name) or any(wrote(name, o) for o in others):
                    continue
                taken.add(name)
            mine[name] = events
        out.append(mine)
    return out


def measure(ranges):
    """(events held, events held more than once) of [first, end) ranges."""
    edges = sorted([(first, 1) for first, _ in ranges] + [(end, -1) for _, end in ranges])
    held = twice = depth = 0
    last = None
    for at, step in edges:
        if last is not None:
            held += (at - last) * (depth > 0)
            twice += (at - last) * (depth > 1)
        depth, last = depth + step, at
    return held, twice


def compare(owed, closes, recorded, jobs, files, absent):
    """What one attempt's dataset holds against the events it was given.

    ``owed`` is {input id: (input name, events)}, ``closes`` {file name:
    [(input id, first, end), ...]}, ``recorded`` the jobs with a record,
    ``jobs`` all the attempt's jobs, ``files`` {file name: events in the
    catalog}, ``absent`` those with no available replica."""
    out = {'events': sum(n for _, n in owed.values()), 'files': len(files), 'delivered': 0,
           'doubled': 0, 'no_file': sorted(absent), 'unexpected': [], 'doubled_sample': []}
    every, originals, counted = defaultdict(list), defaultdict(list), 0
    for name, events in sorted(files.items()):
        source = name if name in closes else original_of(name)
        if source in closes:
            if name in absent:
                continue
            for item, first, end in closes[source]:
                every[item].append((first, end))
                if source == name:
                    originals[item].append((first, end))
        elif job_of(name) in jobs and job_of(name) not in recorded:
            counted += 0 if name in absent else events
        else:
            out['unexpected'].append(name)
    given, short = defaultdict(int), defaultdict(int)
    delivered = 0
    for item, (label, events) in owed.items():
        here, twice = measure(every[item])[0], measure(originals[item])[1]
        delivered += here
        given[label] += events
        short[label] += events - here
        if twice:
            out['doubled'] += twice
            out['doubled_sample'].append(f'{twice} events of {label}')
    out['delivered'] = delivered + counted
    out['doubled'] += max(0, out['delivered'] - out['events'])
    out['given'] = given
    return _short(out, short, {'': counted})


def repeated_between(attempts):
    """{input name: events} that files of more than one attempt hold in one
    dataset. ``attempts`` are (input offset, events given, closes, available
    files) of each; an attempt over part of a file counts its events from the
    offset. A clean copy counts for none, as within an attempt."""
    spans, out = defaultdict(list), defaultdict(int)
    for offset, owed, closes, files in attempts:
        mine = defaultdict(list)
        for name in files:
            for item, first, end in closes.get(name, ()):
                if item in owed:
                    mine[(name.rpartition('/')[0], owed[item][0])].append((offset + first, offset + end))
        for key, ranges in mine.items():
            spans[key].append(ranges)
    for (_dataset, label), each in spans.items():
        twice = sum(measure(r)[0] for r in each) - measure([one for r in each for one in r])[0]
        if twice:
            out[label] += twice
    return dict(out)


def _short(found, short, made):
    """Set what is still missing: ``short`` {input name: events} less the
    events ``made`` elsewhere, those of no known input ('') counted last."""
    left = {label: n - (made.get(label, 0) if label else 0) for label, n in short.items()}
    left = {label: n for label, n in left.items() if n > 0}
    spare = made.get('', 0)
    for label in sorted(left):
        taken = min(left[label], spare)
        left[label], spare = left[label] - taken, spare - taken
    found['short'] = {label: n for label, n in left.items() if n}
    found['missing'] = sum(found['short'].values())
    found['missing_sample'] = [f'{n} events of {label}' for label, n in sorted(found['short'].items())]
    return found


def settle(attempts):
    """Take from each attempt's missing events, input file by input file, what
    the later attempts were given: a rerun or a recovery owes them from then
    on, so an event that none delivered is missing once, from the last."""
    later = defaultdict(int)
    for found in reversed(attempts):
        _short(found, found['short'], later)
        for label, n in found['given'].items():
            later[label] += n
    return attempts


def unsettled_closes(jobs):
    """What the jobs' last records say of the closes they do not show as
    standing, whose file may have landed all the same:

    - ``registering``: {(job, close index): [(input id, first, end), ...]} of
      those still registering when the job ended (task 42271, jobs 6869761 and
      6869763);
    - ``failed``: the same of those the job gave up, their events returned to
      PanDA;
    - ``fatal``: {job: [(input id, first, end), ...]} of the units that failed
      the same way twice, which PanDA does not hand out again;
    - ``numbers``: {job: the indexes of every close its record names}.

    A close whose units the record does not list in full is in ``numbers``
    alone."""
    from monitor_app.models import EpicProdJob
    out = SimpleNamespace(registering={}, failed={}, fatal={}, numbers={})
    # A record holds every unit of its job: few at a time.
    for job in EpicProdJob.objects.filter(pandaid__in=list(jobs)).only('pandaid', 'data').iterator(chunk_size=20):
        record = ((job.data or {}).get('es_record') or {}).get('record') or {}
        record = json.loads(record) if isinstance(record, str) else record
        crashed = [(u['unit_id'], unit_ranges(u)) for u in record.get('failed') or [] if u.get('fatal') and unit_ranges(u)]
        _add_close(out.fatal, int(job.pandaid), crashed)
        settled = {int(c['index']) for c in record.get('closes') or []}
        closing = {int(c['index']): c.get('units') or [] for c in record.get('closing') or []}
        if not settled and not closing:
            continue
        pandaid = int(job.pandaid)
        out.numbers[pandaid] = settled | set(closing)
        units = {u['unit_id']: unit_ranges(u) for key in ('done', 'awaiting_close') for u in record.get(key) or []}
        given_up = defaultdict(list)
        for u in record.get('failed') or []:
            if u.get('close') is not None and int(u['close']) in settled:
                given_up[int(u['close'])].append((u['unit_id'], unit_ranges(u)))
        for index, made in closing.items():
            if index not in settled:
                _add_close(out.registering, (pandaid, index), [(unit, units.get(unit)) for unit in made])
        for index, made in given_up.items():
            _add_close(out.failed, (pandaid, index), made)
    return out


def _add_close(out, key, units):
    """The ranges of a close's ``units`` [(unit id, its unit_ranges)] under
    ``key``, where each has some."""
    if units and all(ranges for _unit, ranges in units):
        out[key] = [(int(unit.split('-')[2]), int(first), int(last) + 1)
                    for unit, ranges in units for first, last, _ in ranges]


def spans_of(attempt, by_job):
    """The ranges ``by_job`` ({job: [(input id, first, end)]}) gives the jobs of
    one attempt (``earlier_tries.es_attempts``), as {input name: [(first,
    last)]} counted from the start of the input file."""
    out = defaultdict(list)
    for job in attempt.jobs:
        for item, first, end in by_job.get(job, ()):
            if item in attempt.owed:
                out[attempt.owed[item][0]].append((attempt.base + first, attempt.base + end - 1))
    return dict(out)


def with_unsettled(owed, closes, jobs, files, unsettled=None):
    """An attempt's ``closes`` and those of its ``jobs`` that wrote the catalog
    ``files`` ({name: events}) its records name otherwise: under the name first
    meant for a file since registered under a derived one, or as a close that
    had not settled or was given up (``unsettled_closes``). One of these counts
    where the file holds as many events as the record gives it; a clean copy
    may hold fewer."""
    named = {close_of(name): ranges for name, ranges in closes.items() if ranges}
    strange = {name: close_of(name) for name in files
               if close_of(name) and not (closes.get(name) or closes.get(original_of(name)))}
    asked = sorted({key[0] for key in strange.values() if key not in named} & set(jobs))
    if unsettled is None and asked:
        unsettled = unsettled_closes(asked)
    out = dict(closes)
    for name, key in sorted(strange.items()):
        ranges = named.get(key)
        if not ranges:
            if unsettled is None or key[0] not in jobs:
                continue
            ranges = unsettled.registering.get(key) or unsettled.failed.get(key) or []
            events, made = files[name] or 0, sum(end - first for _item, first, end in ranges)
            clean = original_of(name) != name
            if not (all(item in owed for item, _first, _end in ranges)
                    and (events == made or clean and events < made) and events):
                continue
        out[original_of(name)] = ranges
    return out


def read_attempt(jedi_task_id):
    """(owed, closes, recorded, jobs) of one attempt, from PanDA and the
    filed records. The ranges of a close are merged in the database: the
    largest task so far, 1.1 million units, comes back as 3,010 rows."""
    from django.db import connection, connections
    from monitor_app.models import EpicProdJob
    from swf_epicprod.evgen_es import LFN_PREFIX
    with connections['panda'].cursor() as cur:
        cur.execute('SELECT c.fileid, c.lfn, c.startevent, c.endevent FROM doma_panda.jedi_dataset_contents c '
                    'JOIN doma_panda.jedi_datasets d ON d.jeditaskid = c.jeditaskid AND d.datasetid = c.datasetid '
                    "WHERE c.jeditaskid = %s AND d.type = 'input'", [jedi_task_id])
        owed = {int(i): (lfn.removeprefix(LFN_PREFIX), int(last) - int(first) + 1) for i, lfn, first, last in cur.fetchall()
                if first is not None and last is not None}
        cur.execute('SELECT pandaid FROM doma_panda.jobsarchived4 WHERE jeditaskid = %s', [jedi_task_id])
        jobs = {int(row[0]) for row in cur.fetchall()}
    with connection.cursor() as cur:
        cur.execute(RECORDS.format(table=EpicProdJob._meta.db_table), [list(jobs)])
        rows = cur.fetchall()
    recorded = {int(pandaid) for pandaid, *_ in rows}
    names = {(pandaid, close): did.split(':', 1)[-1] for pandaid, close, did, *_ in rows if did}
    closes = {name: [] for name in names.values()}
    for pandaid, close, did, item, first, end in rows:
        if item and (pandaid, close) in names:
            closes[names[(pandaid, close)]].append((int(item), int(first), int(end)))
    return owed, closes, recorded, jobs
