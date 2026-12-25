"""The files of earlier tries that are to leave a task's datasets, worked
out over the datasets as they stand (docs/EPICPROD_RETRIES.md, Where a rerun
writes). Two kinds, both of reruns into the original datasets:

- a whole earlier sample, once the attempt that makes it again
  (``commands.WITH_SAMPLE``) and those after it have delivered every event
  asked for. Its files answer to no row of the new ones (Event Service names
  a file by its PanDA job), so they leave together or not at all;
- the copies of a row that the rerun's own job left in place: it ended
  before it took them out, or could not check them.

Read-only. ``scripts/take-out-earlier-tries.py`` acts on it.
"""

from collections import defaultdict
from types import SimpleNamespace

CREDITED = (3, 6)    # JEDI_Events finished, done
OVER = ('done', 'finished', 'failed', 'aborted', 'broken')    # JEDI tasks that run nothing more


def attempts_since(task, since):
    """The attempts of the PCS task that reached PanDA, from try ``since``
    on, in the order of their tries."""
    return sorted((a for a in task.panda_tasks.all()
                   if a.jedi_task_id and int(a.try_number) >= since),
                  key=lambda a: int(a.try_number))


def credited_spans(attempts):
    """``{JEDI task: {job: {file's last name component: [(first, last)]}}}``,
    PanDA's credited spans of the attempts, one-based file positions. JEDI
    removes a done task's event rows; such a task read each of its input files
    whole at its JEDI count, which it holds as finished, so those files are
    credited 1..count, to no job (None). Any other attempt without event rows
    read nothing. A recovery attempt's JEDI events count from its input
    offset (the payload's skip is offset + startEvent - 1), so its spans are
    shifted by the offset. An attempt that ran no Event Service holds no
    credit here. Raises ValueError when an attempt's credit cannot be read."""
    from django.db import connections
    from swf_epicprod import evgen_es
    out = {}
    with connections['panda'].cursor() as cursor:
        for attempt in attempts:
            jedi, base = int(attempt.jedi_task_id), input_offset(attempt)
            credit = out[jedi] = {}
            cursor.execute('SELECT status FROM doma_panda.jedi_tasks WHERE jeditaskid = %s', [jedi])
            row = cursor.fetchone()
            if row is None:
                raise ValueError(f'attempt {jedi} is not in PanDA')
            cursor.execute('SELECT count(*) FROM doma_panda.jedi_events WHERE jeditaskid = %s', [jedi])
            if cursor.fetchone()[0]:
                cursor.execute(
                    'SELECT e.pandaid, d.lfn, e.def_min_eventid, e.def_max_eventid FROM doma_panda.jedi_events e '
                    'JOIN doma_panda.jedi_dataset_contents d ON d.jeditaskid = e.jeditaskid '
                    'AND d.datasetid = e.datasetid AND d.fileid = e.fileid '
                    'WHERE e.jeditaskid = %s AND e.status = ANY(%s)', [jedi, list(CREDITED)])
                found = cursor.fetchall()
            elif row[0] == 'done':
                cursor.execute(
                    "SELECT d.lfn, d.nevents, d.status FROM doma_panda.jedi_dataset_contents d "
                    "JOIN doma_panda.jedi_datasets s ON s.jeditaskid = d.jeditaskid AND s.datasetid = d.datasetid "
                    "WHERE d.jeditaskid = %s AND s.type = 'input'", [jedi])
                found = []
                for lfn, nevents, status in cursor.fetchall():
                    if status != 'finished' or not nevents:
                        raise ValueError(f'done attempt {jedi} holds {lfn} {status} '
                                         f'with {nevents} events; its credit cannot be read')
                    found.append((None, lfn, 1, nevents))
            else:
                found = []
            for job, lfn, first, last in found:
                (credit.setdefault(None if job is None else int(job), {})
                 .setdefault(lfn.removeprefix(evgen_es.LFN_PREFIX), []).append((base + int(first), base + int(last))))
    return out


def input_offset(attempt):
    """How far into its input file an attempt's events start."""
    return int(((attempt.metadata or {}).get('event_service') or {}).get('input_offset') or 0)


def events_in(spans, limit=None):
    """How many different events the one-based ``spans`` cover, up to
    ``limit``."""
    count, at = 0, 0
    for first, last in sorted(spans):
        last = last if limit is None else min(last, limit)
        first = max(first, at + 1)
        if last >= first:
            count, at = count + last - first + 1, last
    return count


def merged(spans):
    """The one-based ``spans`` in order, those that touch joined."""
    out = []
    for first, last in sorted(spans):
        if out and first <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], last))
        else:
            out.append((first, last))
    return out


def union(*parts):
    """The spans of several ``{input file: spans}``, merged."""
    every = defaultdict(list)
    for part in parts:
        for name, spans in part.items():
            every[name].extend(spans)
    return {name: merged(spans) for name, spans in every.items()}


def less(part, *others):
    """The spans of one ``{input file: spans}`` that none of the ``others``
    has."""
    out = {}
    for name, spans in union(part).items():
        rest, others_here, i = [], merged([s for other in others for s in other.get(name, [])]), 0
        for first, last in spans:
            while i < len(others_here) and others_here[i][1] < first:
                i += 1
            at, k = first, i
            while k < len(others_here) and others_here[k][0] <= last:
                if others_here[k][0] > at:
                    rest.append((at, others_here[k][0] - 1))
                at = max(at, others_here[k][1] + 1)
                k += 1
            if at <= last:
                rest.append((at, last))
        if rest:
            out[name] = rest
    return out


def total(part):
    """How many different events a ``{input file: spans}`` covers."""
    return sum(events_in(spans) for spans in part.values())


def es_attempts(attempts):
    """``[(attempt, input offset, events given, closes)]`` of the attempts,
    the last two as ``dataset_check_es.read_attempt`` gives them."""
    from . import dataset_check_es as es
    out = []
    for a in attempts:
        owed, closes, _recorded, _jobs = es.read_attempt(int(a.jedi_task_id))
        out.append((a, input_offset(a), owed, closes))
    return out


def close_spans(attempts, files):
    """``(held, absent, unexplained)``. The first two are the events of the
    closes the ``attempts`` (``es_attempts``) recorded, counted as
    ``credited_spans`` counts them: those of a close among the available
    ``files``, and those of any other, its registration still owed or its file
    gone. A clean copy stands for its original. ``unexplained`` are the files
    the records do not account for, ``[(file, events not accounted for)]``,
    None for a number that cannot be told: the file's job filed no record, or
    one that names other events than the catalog counts. A close its job's
    record shows still registering counts where the file holds as many events
    as that record gives it."""
    from . import dataset_check_es as es
    names = {f.name for f in files}
    names |= {es.original_of(name) for name in names}
    held, absent, recorded = {}, {}, {}

    def add(out, base, owed, ranges):
        for item, first, end in ranges:
            if item in owed:
                out.setdefault(owed[item][0], []).append((base + int(first), base + int(end) - 1))

    for _attempt, base, owed, closes in attempts:
        for name, ranges in sorted(closes.items()):
            recorded[name] = sum(int(end) - int(first) for _item, first, end in ranges)
            add(held if name in names else absent, base, owed, ranges)
    unexplained, unnamed = [], []
    for f in files:
        if f.name in recorded:
            if f.events != recorded[f.name]:
                more = (f.events or 0) - recorded[f.name]
                unexplained.append((f, more if more > 0 else None))
        elif es.original_of(f.name) not in recorded:
            unnamed.append(f)
    jobs = sorted({job for job in (es.job_of(f.name) for f in unnamed) if job is not None})
    registering = es.registering_closes(jobs) if jobs else {}
    by_try = {int(a.try_number): (base, owed) for a, base, owed, _closes in attempts}
    for f in unnamed:
        ranges = registering.get(es.close_of(f.name))
        base, owed = by_try.get(int(f.number), (0, {}))
        clean = es.original_of(f.name) != f.name
        if (ranges and all(item in owed for item, _first, _end in ranges)
                and (clean or f.events == sum(end - first for _item, first, end in ranges))):
            add(held, base, owed, ranges)
        else:
            unexplained.append((f, f.events or None))
    return held, absent, unexplained


def unfinished(jedi_task_ids):
    """Those of the PanDA tasks that may still run jobs."""
    from django.db import connections
    with connections['panda'].cursor() as cursor:
        cursor.execute('SELECT jeditaskid FROM doma_panda.jedi_tasks WHERE jeditaskid = ANY(%s) '
                       'AND NOT status = ANY(%s)', [list(jedi_task_ids), list(OVER)])
        return {int(row[0]) for row in cursor.fetchall()}


def asked_of(attempt):
    """``{input file: spans}`` an attempt was submitted to read, from its own
    record: what PanDA does not list yet of one it has only just taken in, or
    is still to be sent."""
    from swf_epicprod import evgen_es
    meta = attempt.metadata or {}
    es, base = meta.get('event_service') or {}, input_offset(attempt)
    files = (es.get('file_events') or {name: es.get('events_per_file') for name in es.get('input_files') or []}
             or (meta.get('rerun') or {}).get('covers') or {})
    return {name.removeprefix(evgen_es.LFN_PREFIX): [(base + 1, base + int(events))]
            for name, events in files.items() if name and events}


def spans_taken(task, remake=False):
    """What a recovery of the task's sample must not read again, and why:

    - ``taken``: every event it leaves alone, those below included;
    - ``given``: to the attempts ``open``, which run or are still to be sent;
    - ``owed``: made, with no available file: a recorded close, or PanDA's
      credit to a job, whose file is not there. It may yet arrive. With
      ``remake`` these are not in ``taken``;
    - ``doubt``: not known to be held, nor credited unless with ``remake``, and
      given to an attempt with files that its jobs' records do not account for
      (``unexplained``). Such files are taken to hold what PanDA credits to
      their job where the numbers of events agree and no close of the job is
      missing from the catalog; elsewhere any event of the attempt may be there.

    Each is ``{input file's last name component: [(first, last)]}``. Raises
    ValueError where an attempt or a file cannot be placed."""
    from . import dataset_check_es as es
    from . import services
    from .commands import _own_output_datasets, sample_since
    from .replaced_copies import SCOPE, output_files
    since = sample_since(task)
    every = list(task.panda_tasks.all())
    attempts = sorted((a for a in every if int(a.try_number) >= since
                       and (a.jedi_task_id or a.status_snapshot != 'submit_failed')),
                      key=lambda a: int(a.try_number))
    if since <= 1 and task.panda_task_id and int(task.panda_task_id) not in {int(a.jedi_task_id or 0) for a in every}:
        attempts.insert(0, SimpleNamespace(try_number=1, jedi_task_id=int(task.panda_task_id), metadata={}))
    sent = [a for a in attempts if a.jedi_task_id]
    # First of all which of them still run: one that ends while the rest is
    # read then counts as running.
    running = unfinished([int(a.jedi_task_id) for a in sent])
    still = [a for a in attempts if not a.jedi_task_id or int(a.jedi_task_id) in running]
    credit = credited_spans(sent)
    files = [f for f in output_files(task, _own_output_datasets(task, every))
             if f.level == 'RECO' and f.number >= since]
    gone = services.fetch_jlab_rucio_unarrived_files(SCOPE, sorted(f.name for f in files)) if files else set()
    read = es_attempts(sent)
    held, absent, unknown = close_spans(read, [f for f in files if f.name not in gone])

    listed = {int(a.try_number): {name: [(base + 1, base + events)] for name, events in owed.values()}
              for a, base, owed, _closes in read}
    given = {}
    for a in still:
        spans = union(listed.get(int(a.try_number), {}), asked_of(a))
        if not spans:
            raise ValueError(f'{task.name}: try {a.try_number} is submitted and nothing says yet which events it '
                             'reads; run again once PanDA has its input')
        given = union(given, spans)
    by_try = defaultdict(list)
    for f, events in unknown:
        by_try[int(f.number)].append((f, events))
    # PanDA may have credited a job with events of a file that is gone too:
    # those the catalog still lists count with the job's others, and a gap in
    # the numbers of its closes tells of one it does not.
    named = {name for _a, _base, _owed, closes in read for name in closes}
    ghosts, indexes = defaultdict(list), defaultdict(set)
    for f in files:
        if f.name in gone and f.name not in named and es.original_of(f.name) not in named:
            for job in {es.job_of(f.name), None}:
                ghosts[(int(f.number), job)].append(f.events or None)
    for job, index in filter(None, map(es.close_of, named | {f.name for f in files})):
        indexes[job].add(index)
    for a in still:
        by_try.pop(int(a.try_number), None)

    credited, lost, there, doubt, unexplained = [], [], [], [], []
    for a in sent:
        jobs = credit[int(a.jedi_task_id)]
        credited.extend(jobs.values())
        if int(a.jedi_task_id) in running:
            continue
        theirs = defaultdict(list)
        for f, events in by_try.pop(int(a.try_number), []):
            theirs[None if None in jobs else es.job_of(f.name)].append((f, events))
        lost.extend(spans for job, spans in jobs.items() if job not in theirs)
        for job, some in theirs.items():
            spans = less(jobs.get(job, {}), held, absent)
            lost_too = ghosts[(int(a.try_number), job)]
            counts = [events for _f, events in some] + lost_too
            whole = job is None or indexes[job] == set(range(1, len(indexes[job]) + 1))    # closes count from 1
            # Which of the credited events a lost file took is not known.
            if whole and None not in counts and sum(counts) == total(spans) and not (remake and lost_too):
                there.append(spans)
            else:
                if not listed[int(a.try_number)]:
                    raise ValueError(f'{task.name}: PanDA lists no events for try {a.try_number}, so nothing says '
                                     f'which ones {some[0][0].name} holds')
                doubt.append(listed[int(a.try_number)])
                unexplained.extend(f.name for f, _events in some)
    if by_try:
        first = min(f.name for some in by_try.values() for f, _events in some)
        raise ValueError(f'{task.name}: no attempt on record made {first}, so nothing says which events it holds')
    credited, held, doubt = union(*credited), union(held, *there), union(*doubt)
    owed = less(union(absent, *lost), held, given, doubt)
    return SimpleNamespace(
        taken=union(less(credited, owed) if remake else union(credited, owed), held, given, doubt),
        given=less(given, credited, held), open=[int(a.try_number) for a in still], owed=owed,
        doubt=less(doubt, held, given, {} if remake else credited), unexplained=sorted(unexplained))


def whole_attempt(task, since):
    """The last attempt from try ``since`` on that makes the whole sample: no
    residual, and no Event Service task over left-over events."""
    whole = [a for a in attempts_since(task, since)
             if not (a.metadata or {}).get('residual') and not (a.metadata or {}).get('event_service')]
    return whole[-1] if whole else None


def missing_of_sample(task, since, files):
    """What the sample made from try ``since`` on still lacks at the level
    of ``files``, in words, or '' when it is whole. ``files`` are the level's
    available files of those tries (``replaced_copies.Held``)."""
    from . import manifests
    from .commands import _rows_of_attempt
    attempt = whole_attempt(task, since)
    if attempt is None:
        return f'no attempt from try {since} on makes the whole sample'
    uncounted = [f for f in files if not f.events]
    if uncounted:
        return f'{len(uncounted)} new files carry no event count in the catalog'
    rerun = (attempt.metadata or {}).get('rerun') or {}
    if rerun.get('event_service'):
        # The jobs' records say which events the files in the catalog hold.
        # PanDA's credit does not: it has events whose file is not there yet,
        # and lacks some whose file is.
        covers = {str(k): int(v) for k, v in (rerun.get('covers') or {}).items()}
        asked = sum(covers.values())
        if not asked:
            return f'attempt {attempt.try_number} does not say which events it covers'
        held = close_spans(es_attempts(attempts_since(task, since)), files)[0]
        if '' in covers:    # a generated sample: one plan, read by position
            there = sum(events_in(spans) for spans in held.values())
        else:
            there = sum(events_in(held.get(name, []), events) for name, events in covers.items())
        there = min(there, sum(f.events for f in files))
        return '' if there >= asked else f'{there:,} of {asked:,} events are delivered'
    try:
        rows = _rows_of_attempt(task, attempt)
    except manifests.ManifestUnavailable as exc:
        return f'attempt {attempt.try_number}: {exc}'
    most = defaultdict(int)
    for f in files:
        most[f.row] = max(most[f.row], f.events)
    short = [row for row in rows if most[manifests.key_of(row)] < row[2]]
    return f'{len(short):,} of {len(rows):,} jobs have no new file with all their events' if short else ''


def _dataset(file):
    return file.name.rpartition('/')[0]


def to_leave(task):
    """``{'since', 'leave': [Held], 'stay': [(count, reason)]}``: the files of
    earlier tries to take out of the task's datasets now, and those that wait
    or stay, with why. A sample made again is judged by, and replaces files in,
    the datasets its own attempt was submitted to write, and a row's copy one in
    the same dataset: a task can own datasets of another release, input or
    ``tryN`` directory. Raises ServiceError when a
    dataset cannot be read."""
    from . import services
    from .commands import BY_ROW, _own_output_datasets, sample_since
    from .replaced_copies import SCOPE, output_files
    since = sample_since(task)
    files = output_files(task, _own_output_datasets(task, list(task.panda_tasks.all())))
    leave, stay = [], []

    rows = defaultdict(list)
    for f in files:
        rows[(f.level, f.row)].append(f)
    # Every file the decision rests on, asked about once.
    several = [f for group in rows.values() if len({g.number for g in group}) > 1 for f in group]
    old_levels = {f.level for f in files if f.number < since}
    whole = whole_attempt(task, since)
    written = {str(d.get('dataset') or '').rpartition(':')[2]
               for d in ((whole.metadata if whole else None) or {}).get('output_datasets') or []}
    ask = {f.name for f in several} | {f.name for f in files if f.number >= since and f.level in old_levels}
    absent = services.fetch_jlab_rucio_unarrived_files(SCOPE, sorted(ask)) if ask else set()

    for level in sorted(old_levels):
        old = [f for f in files if f.level == level and f.number < since]
        new = [f for f in files if f.level == level and f.number >= since and f.name not in absent
               and _dataset(f) in written]
        missing = missing_of_sample(task, since, new)
        if missing:
            stay.append((len(old), f'{level} of the tries before {since}: {missing}'))
            continue
        apart = [f for f in old if _dataset(f) not in written]
        if apart:
            stay.append((len(apart), f'{level} of the tries before {since}, in datasets try {since} does not '
                                     f'write into (first {_dataset(apart[0])})'))
        leave += [f for f in old if _dataset(f) in written]

    # A chunk number means the same events in a rerun and the tries before it
    # only where its layout found so (commands.BY_ROW).
    by_row = {int(a.try_number) for a in task.panda_tasks.all()
              if ((a.metadata or {}).get('rerun') or {}).get('old_files') == BY_ROW}
    for (_level, _row), group in sorted(rows.items()):
        group = sorted((f for f in group if f.number >= since), key=lambda f: -f.number)
        best = next((f for f in group if f.name not in absent and f.events), None)
        if best is None or best.number not in by_row:
            continue
        for f in group:
            if f.number >= best.number or _dataset(f) != _dataset(best):
                continue
            # ``absent`` also names a copy whose storage does not answer now.
            if (f.events or 0) > best.events or (f.events is None and f.name not in absent):
                stay.append((1, f'{f.name} holds {f.events} events and {best.name} {best.events}'))
            else:
                leave.append(f)
    return {'since': since, 'leave': leave, 'stay': stay}


def take_out(client, leave, keep_s, say=print, batch=500, own='a later try of the sample', dataset=''):
    """Take the files ``leave`` (``to_leave``) out of their datasets (all out
    of ``dataset`` where given), replaced by ``own``, each
    with data first given a rule of its own for ``keep_s`` seconds where it
    lies, as a job does (payload replace_earlier.py). Returns how many left.
    A batch the catalog refuses is done file by file, and a file it still
    refuses stays, said."""
    from swf_epicprod.payload.replace_earlier import COMMENT_LIMIT, WITH_DATA, keep
    from .replaced_copies import SCOPE
    by_dataset, done = defaultdict(list), 0
    for f in leave:
        by_dataset[dataset or _dataset(f)].append(f.name)
    comment = f'replaced by {own}'[:COMMENT_LIMIT]

    def out(dataset, names, held):
        if keep_s > 0:
            at = defaultdict(list)
            for name in names:
                where = sorted(held.get(name) or ())
                if where:
                    at[([r for r in where if 'TAPE' not in r] or where)[0]].append(name)
            for rse, there in sorted(at.items()):
                if len(there) == 1:
                    keep(client, SCOPE, there[0], rse, keep_s, own)
                else:
                    client.add_replication_rule([{'scope': SCOPE, 'name': n} for n in there], copies=1,
                                                rse_expression=rse, lifetime=int(keep_s), comment=comment)
        client.detach_dids(SCOPE, dataset, [{'scope': SCOPE, 'name': n} for n in names])

    for dataset, names in sorted(by_dataset.items()):
        for start in range(0, len(names), batch):
            part = names[start:start + batch]
            held = defaultdict(set)
            for replica in client.list_replicas([{'scope': SCOPE, 'name': n} for n in part], all_states=True):
                held[replica['name']] |= {rse for rse, state in (replica.get('states') or {}).items()
                                          if state in WITH_DATA}
            try:
                out(dataset, part, held)
                done += len(part)
                continue
            except Exception as exc:  # noqa: BLE001
                say(f'{dataset}: {len(part)} files refused together ({type(exc).__name__}: {exc}); one by one')
            for name in part:
                try:
                    out(dataset, [name], held)
                    done += 1
                except Exception as exc:  # noqa: BLE001
                    say(f'{name} stays: {type(exc).__name__}: {exc}')
    return done


def tasks_with_earlier_tries():
    """The production tasks a rerun into the original datasets was made
    of."""
    from .models import ProdTask
    return (ProdTask.objects.filter(panda_tasks__metadata__rerun__original_datasets=True)
            .distinct().order_by('name'))
