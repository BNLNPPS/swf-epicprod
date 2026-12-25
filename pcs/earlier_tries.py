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
FATAL = 8            # failed the same way twice, never dispatched again (EPICPROD_PAYLOAD.md)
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
    removes the event rows of a task three days after it is done or aborted.
    A done task read each of its input files whole at its JEDI count, which it
    holds as finished, so those files are credited 1..count, to no job (None).
    What an aborted one was credited with is not known any more: its entry is
    None. Any other attempt without event rows read nothing. A recovery attempt's JEDI events count from its input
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
            elif row[0] == 'aborted':
                out[jedi] = None
                continue
            else:
                found = []
            for job, lfn, first, last in found:
                (credit.setdefault(None if job is None else int(job), {})
                 .setdefault(lfn.removeprefix(evgen_es.LFN_PREFIX), []).append((base + int(first), base + int(last))))
    return out


def fatal_spans(attempts):
    """``{JEDI task: {file's last name component: [(first, last)]}}``, the
    event ranges PanDA holds as fatal, counted as ``credited_spans`` counts
    them. Those of a task whose event rows are gone are on its jobs' records
    alone (``dataset_check_es.unsettled_closes``)."""
    from django.db import connections
    from swf_epicprod import evgen_es
    out = {}
    with connections['panda'].cursor() as cursor:
        for attempt in attempts:
            jedi, base = int(attempt.jedi_task_id), input_offset(attempt)
            cursor.execute(
                'SELECT d.lfn, e.def_min_eventid, e.def_max_eventid FROM doma_panda.jedi_events e '
                'JOIN doma_panda.jedi_dataset_contents d ON d.jeditaskid = e.jeditaskid '
                'AND d.datasetid = e.datasetid AND d.fileid = e.fileid '
                'WHERE e.jeditaskid = %s AND e.status = %s', [jedi, FATAL])
            spans = out[jedi] = {}
            for lfn, first, last in cursor.fetchall():
                spans.setdefault(lfn.removeprefix(evgen_es.LFN_PREFIX), []).append((base + int(first), base + int(last)))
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


def common(part, other):
    """The spans of one ``{input file: spans}`` that the ``other`` has too."""
    return less(part, less(part, other))


def es_attempts(attempts):
    """What ``dataset_check_es.read_attempt`` gives of each attempt, with its
    try and input offset."""
    from . import dataset_check_es as es
    out = []
    for a in attempts:
        owed, closes, _recorded, jobs = es.read_attempt(int(a.jedi_task_id))
        out.append(SimpleNamespace(number=int(a.try_number), jedi=int(a.jedi_task_id), base=input_offset(a),
                                   owed=owed, closes=closes, jobs=jobs))
    return out


def close_spans(read, files, unsettled=None):
    """``(closes, strange)`` of the attempts ``read`` (``es_attempts``) and
    the catalog ``files`` of their tries.

    ``closes`` are those whose events the jobs' records name, each with its
    ``name``, ``number`` (try), ``job``, ``file`` (None where the catalog
    lists none), ``spans`` ({input file: spans}, counted as ``credited_spans``
    counts them) and ``short``: its file holds fewer events than that, as a
    clean copy may. A close the job gave up counts only where its file is in
    the catalog. ``strange`` are the files the records do not account for,
    [(file, events not accounted for)], None for a number that cannot be told.
    ``unsettled`` is ``dataset_check_es.unsettled_closes`` where already read;
    without it the closes of no file are not looked for."""
    from . import dataset_check_es as es
    closes, strange, known, by_try = [], [], {}, defaultdict(list)
    for f in files:
        by_try[int(f.number)].append(f)

    def add(attempt, name, ranges, file):
        spans = defaultdict(list)
        for item, first, end in ranges:
            if item in attempt.owed:
                spans[attempt.owed[item][0]].append((attempt.base + int(first), attempt.base + int(end) - 1))
        made = sum(int(end) - int(first) for _item, first, end in ranges)
        closes.append(SimpleNamespace(
            name=name, number=attempt.number, job=es.job_of(name), file=file, spans=union(spans),
            short=file is not None and file.events is not None and file.events < made,
            listed=all(item in attempt.owed for item, _first, _end in ranges)))
        if file is not None and (file.events is None or file.events > made):
            strange.append((file, None if file.events is None else file.events - made))

    for a in read:
        theirs = es.with_unsettled(a.owed, a.closes, a.jobs, {f.name: f.events for f in by_try[a.number]}, unsettled)
        known.update({name: (a, ranges) for name, ranges in theirs.items() if ranges})
    seen = set()
    for f in files:
        source = f.name if f.name in known else es.original_of(f.name)
        if source in known:
            attempt, ranges = known[source]
            seen |= {source, es.close_of(source)}
            add(attempt, f.name, ranges, f)
        else:
            strange.append((f, f.events or None))
            seen.add(es.close_of(f.name))
    for name, (attempt, ranges) in sorted(known.items()):
        if name not in seen and (es.close_of(name) is None or es.close_of(name) not in seen):
            add(attempt, name, ranges, None)
    for (job, index), ranges in sorted((unsettled.registering if unsettled else {}).items()):
        attempt = next((a for a in read if job in a.jobs), None)
        if attempt and (job, index) not in seen:
            add(attempt, f'close {index} of job {job}, registering when the job ended', ranges, None)
            closes[-1].job = job
    return closes, strange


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


def in_panda(names):
    """``{task name: JEDI task}`` of those of the names PanDA has."""
    from django.db import connections
    with connections['panda'].cursor() as cursor:
        cursor.execute('SELECT taskname, max(jeditaskid) FROM doma_panda.jedi_tasks WHERE taskname = ANY(%s) '
                       'GROUP BY taskname', [list(names)])
        return {name: int(jedi) for name, jedi in cursor.fetchall()}


def _attempts_of_sample(task, every, since):
    """``(attempts, unsent)``: the attempts from try ``since`` on in the
    order of their tries, each with the JEDI task PanDA has under its name
    where none is on its record yet, and the tries whose submission failed and
    that PanDA does not have."""
    attempts = sorted((a for a in every if int(a.try_number) >= since), key=lambda a: int(a.try_number))
    names = [a.task_name for a in attempts if not a.jedi_task_id and getattr(a, 'task_name', '')]
    there = in_panda(names) if names else {}
    out, unsent = [], []
    for a in attempts:
        jedi = a.jedi_task_id or there.get(getattr(a, 'task_name', ''))
        if not jedi and a.status_snapshot == 'submit_failed':
            unsent.append(int(a.try_number))
            continue
        out.append(SimpleNamespace(try_number=int(a.try_number), jedi_task_id=int(jedi) if jedi else None,
                                   metadata=a.metadata or {}, created_at=getattr(a, 'created_at', None)))
    if since <= 1 and task.panda_task_id and int(task.panda_task_id) not in {a.jedi_task_id for a in out}:
        out.insert(0, SimpleNamespace(try_number=1, jedi_task_id=int(task.panda_task_id), metadata={}, created_at=None))
    return out, unsent


def spans_taken(task, remake=False, fatal=False):
    """What a recovery of the task's sample must not read again, and why:

    - ``taken``: every event it leaves alone;
    - ``given``: to the attempts ``open`` ([(try, JEDI task or None, when
      made)]), which run or are still to be sent;
    - ``owed``: made, with no available file: a close on record, or PanDA's
      credit to a job, whose file is not there (``lost`` names those known by
      name). It may yet arrive. With ``remake`` these are taken, but for
      those also in ``doubt``;
    - ``doubt``: may be in a file its job's record does not account for
      (``unexplained``, [(file, try, job)]). Such files are taken to hold what
      PanDA credits to their job where the numbers of events agree and no
      close of the job is missing from the catalog; elsewhere any event the
      attempt was given may be there. One with no available replica counts
      too, unless with ``remake``;
    - ``fatal``: failed the same way every time and in no file. They would
      most likely fail again. With ``fatal`` these are not taken.

    Each of the five is ``{input file's last name component: [(first, last)]}``.
    ``unsent`` are the tries that never reached PanDA and so read nothing,
    ``unlisted`` those aborted so long ago that PanDA no longer says what it
    credited to them: an event of theirs that no record and no file names is
    offered again. Raises ValueError where an attempt or a file cannot be
    placed."""
    from . import dataset_check_es as es
    from . import services
    from .commands import _own_output_datasets, sample_since
    from .replaced_copies import SCOPE, output_files
    since = sample_since(task)
    every = list(task.panda_tasks.all())
    attempts, unsent = _attempts_of_sample(task, every, since)
    sent = [a for a in attempts if a.jedi_task_id]
    # First of all which of them still run: one that ends while the rest is
    # read then counts as running.
    running = unfinished([a.jedi_task_id for a in sent])
    still = [a for a in attempts if not a.jedi_task_id or a.jedi_task_id in running]
    credit, crashed = credited_spans(sent), fatal_spans(sent)
    files = [f for f in output_files(task, _own_output_datasets(task, every))
             if f.level == 'RECO' and f.number >= since]
    gone = services.fetch_jlab_rucio_unarrived_files(SCOPE, sorted(f.name for f in files)) if files else set()
    read = es_attempts(sent)
    for a in read:
        if len({name for name, _events in a.owed.values()}) < len(a.owed):
            raise ValueError(f'{task.name}: PanDA lists an input file of try {a.number} more than once, so nothing '
                             'says where its events are')
    ended = [a for a in read if a.jedi not in running]
    unsettled = es.unsettled_closes(sorted({job for a in ended for job in a.jobs}))
    closes, strange = close_spans(read, files, unsettled)
    for c in closes:
        if not c.listed and c.number in {a.number for a in ended}:
            raise ValueError(f'{task.name}: {c.name} is of an input PanDA does not list for try {c.number}')

    listed = {a.number: {name: [(a.base + 1, a.base + events)] for name, events in a.owed.values()} for a in read}
    given = {}
    for a in still:
        spans = union(listed.get(a.try_number, {}), asked_of(a))
        if not spans:
            raise ValueError(f'{task.name}: try {a.try_number} is submitted and nothing says yet which events it '
                             'reads; run again once PanDA has its input')
        given = union(given, spans)

    # PanDA counts a file as done without its fatal events, so what is read off
    # a done task that has no event rows any more may have them too.
    for a in ended:
        crashed[a.jedi] = union(crashed.get(a.jedi, {}), es.spans_of(a, unsettled.fatal))
    made = union(*(c.spans for c in closes),
                 *(spans for jobs in credit.values() for job, spans in (jobs or {}).items() if job is not None))
    for a in ended:
        if credit[a.jedi] and None in credit[a.jedi]:
            credit[a.jedi][None] = less(credit[a.jedi][None], less(crashed[a.jedi], made))
    credited = union(*(spans for jobs in credit.values() for spans in (jobs or {}).values()))
    there, owed, doubt, unexplained, lost = [], [], [], [], []
    for c in closes:
        if c.file is None or c.file.name in gone:
            owed.append(c.spans)
            lost.append(c.name)
        elif not c.short:
            there.append(c.spans)
    held = union(*there)
    for c in closes:
        if not c.short or c.file.name in gone:
            continue
        # A clean copy lacks what PanDA credits to other jobs (es-dedup.py).
        by_jedi = next((credit[a.jedi] or {} for a in read if a.number == c.number), {})
        its_own = union(common(c.spans, by_jedi.get(c.job, {})), less(c.spans, credited))
        if es.original_of(c.name) != c.name and total(its_own) == c.file.events:
            there.append(its_own)
        elif es.original_of(c.name) != c.name and total(less(c.spans, held)) <= c.file.events:
            there.append(c.spans)
        else:
            doubt.append(c.spans)
            unexplained.append((c.name, c.number, c.job))

    # The files no record accounts for, against the rest of PanDA's credit to
    # their job. A gap in the numbers of its closes tells of one that is
    # neither in the catalog nor on record.
    by_try, indexes = defaultdict(lambda: defaultdict(list)), defaultdict(set, unsettled.numbers)
    recorded = defaultdict(list)
    for c in closes:
        for job in {c.job, None}:
            recorded[(c.number, job)].append(c.spans)
    for f, events in strange:
        by_try[int(f.number)][es.job_of(f.name)].append((f, events))
    for job, index in filter(None, map(es.close_of, {c.name for c in closes} | {f.name for f in files})):
        indexes[job] = indexes[job] | {index}
    for a in still:
        by_try.pop(a.try_number, None)
    for a in ended:
        jobs, theirs = credit[a.jedi] or {}, by_try.pop(a.number, {})
        if None in jobs:    # the whole attempt's
            theirs = {None: [one for some in theirs.values() for one in some]}
        for job in sorted(set(jobs) | set(theirs), key=lambda job: job or 0):
            spans = less(jobs.get(job, {}), *recorded[(a.number, job)])
            some = theirs.get(job, [])
            missing = [f for f, _events in some if f.name in gone]
            counts = [events for _f, events in some]
            whole = job is None or indexes[job] == set(range(1, len(indexes[job]) + 1))    # closes count from 1
            agree = whole and None not in counts and sum(counts) == total(spans)
            if len(missing) == len(some) and (agree or remake or not some):
                owed.append(spans)
                lost.extend(f.name for f in missing)
            elif agree and not missing:
                there.append(spans)
            else:
                if not listed[a.number]:
                    raise ValueError(f'{task.name}: PanDA lists no events for try {a.number}, so nothing says '
                                     f'which ones {some[0][0].name} holds')
                # Which of the credited events the missing file took is not known.
                doubt.append(spans if agree else listed[a.number])
                unexplained.extend((f.name, a.number, es.job_of(f.name)) for f, _events in some)
    left = sorted(f.name for theirs in by_try.values() for some in theirs.values() for f, _events in some
                  if not (remake and f.name in gone))
    if left:
        raise ValueError(f'{task.name}: no attempt on record made {left[0]}, so nothing says which events it holds')
    held, doubt = union(*there), union(*doubt)
    owed = less(union(*owed), held, given)
    crashed = less(union(*crashed.values()), credited, made, held, given, doubt)
    return SimpleNamespace(
        taken=union(less(credited, owed) if remake else union(credited, owed), held, given, doubt,
                    {} if fatal else crashed), fatal=crashed,
        given=less(given, credited, held), open=[(a.try_number, a.jedi_task_id, a.created_at) for a in still],
        owed=owed, lost=sorted(set(lost)), doubt=less(doubt, held, given), unexplained=sorted(set(unexplained)),
        unsent=unsent, unlisted=[a.number for a in ended if credit[a.jedi] is None and a.jobs])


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
    from . import accepted_loss, manifests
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
        closes = [c for c in close_spans(es_attempts(attempts_since(task, since)), files)[0] if c.file is not None]

        def asked_for(spans):
            if '' in covers:    # a generated sample: one plan, read by position
                return total(spans)
            return sum(events_in(spans.get(name, []), events) for name, events in covers.items())

        # Which events a file with fewer than its record lacks is not known
        # here: such files add no more than they hold.
        whole = asked_for(union(*(c.spans for c in closes if not c.short)))
        more = asked_for(union(*(c.spans for c in closes))) - whole
        there = whole + min(more, sum(c.file.events for c in closes if c.short))
        there = min(there, sum(f.events for f in files))
        return '' if there >= asked else f'{there:,} of {asked:,} events are delivered'
    try:
        rows = _rows_of_attempt(task, attempt)
        # The jobs a production operator gave up (pcs/accepted_loss.py).
        lost = accepted_loss.accepted_rows(attempt, rows)
    except (manifests.ManifestUnavailable, ValueError) as exc:
        return f'attempt {attempt.try_number}: {exc}'
    if not files:
        return 'it has no available file yet'
    most = defaultdict(int)
    for f in files:
        most[f.row] = max(most[f.row], f.events)
    short = [row for number, row in enumerate(rows, 1)
             if number not in lost and most[manifests.key_of(row)] < row[2]]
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
