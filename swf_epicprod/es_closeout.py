"""Preemption close-out (docs/NODE_EVENT_DISPATCHER.md, Preemption): an
Event Service job whose node is gone is closed by us in minutes, not
failed by the server's heartbeat timeout hours later.

The evidence is the record the harness ships off the node as it goes
(``reports/<PanDA job id>/es.json``, payload/es/es_record.py): written at
every unit, every close and at least every minute, so a record that has
been quiet for ``quiet_s`` on a running job means the node is gone. The
close-out then

1. credits the ranges of every close that stood (``update_event_ranges``,
   finished), which covers any the pilot had not yet passed on;
2. sends the job's final update (``update_job``, finished, with the
   job's attempt number and the credited count), so the server archives
   it through its fine-grained accounting: finished ranges counted, the
   rest released to the file for the next job, the job
   ``finished``/``fg_partial``. A lost node is not a failure of the job,
   so a job with no close that stood is sent ``finished`` as well and
   ends ``fg_stumble``, a pass without progress (``maxAttempt`` counts
   every pass). The exception guards against a job that takes its own
   node down, which would look like a node loss on every pass: when the
   file's previous ``no_progress_limit - 1`` jobs were also lost with no
   progress (closed out by us, nothing credited), this one is sent
   ``failed``, so it counts against the file's ``maxFailure``, and an
   ``es_no_progress_limit`` action raises the ``es_no_progress`` alarm.

Both are production-role calls, the role Harvester uses for lost
workers. Never a kill: ``killJob`` bypasses the fine-grained accounting.

A record is acted on only when it is a version 2 record (it carries the
harness's end marker), the harness has not ended (a normal end is
followed by the pilot's stage-out and reports, minutes of silence that
are no node loss), the record has not reached its write cap, and it has
been quiet for ``quiet_s``. The server-side call refuses a job that is
not running, is on another attempt or has moved to another queue.

A node whose feed is starved is closed out the same way, its record still
fresh: the harness's range request has gone unanswered for ``starve_s``
(the record's ``channel.waiting_s``, payload 0.25.32). The pilot answers from
the ranges it holds, and gives up on an empty cache the server does not
refill within 300 s, so a request unanswered for ten minutes is a pilot that
no longer feeds its node, and every slot is idle behind it. Job 6254767
(2026-10-27) waited that way behind its pilot's failed-range reports, with
its 128 slots idle and its task's ranges unprocessed; the close-out credits
what stood and the server gives the rest to the task's next job.

Two sides, one module:

- the cycle (``run_cycle``) runs in the swf-monitor process as the
  production-operations agent's ``es_closeout_cycle`` doer (swf-monitor
  ``scripts/es-closeout-cycle.py``, five-minutely by cron enqueue): it
  reads the running Event Service jobs of the listed queues from the
  PanDA database and their records from the store, judges them, and
  records each close-out on the action stream;
- the PanDA calls (``finish_job``) run under the PanDA client
  environment, which holds the production token: the cycle runs this
  file there as a script (``--inside-pclient``), and
  ``tools/es_force_finish.py`` calls ``finish_job`` by hand. That side
  uses the standard library and ``pandaclient`` only.

Settings live in SysConfig under ``es_closeout.*``, seeded at their
defaults on first read so they show on the System page:

- ``es_closeout.enabled`` (True): the switch.
- ``es_closeout.queues`` (['BNL_NPPS_GPU']): the queues whose Event
  Service jobs are closed out when their node is lost.
- ``es_closeout.quiet_s`` (180): how long a record must be quiet.
- ``es_closeout.starve_s`` (600): how long the harness's range request may go
  unanswered; 0 turns the rule off.
- ``es_closeout.no_progress_limit`` (3): consecutive no-progress losses of
  one file's jobs, this one included, at which the job is sent ``failed``.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

PREEMPTED_CODE = 1256          # the pilot's "job killed: worker preempted / lost" family
CHUNK = 1000
RECORD_WRITE_CAP = 1500        # payload/es/es_record.py MAX_WRITES
RUNNING_STATES = ('running', 'starting', 'stagein', 'stageout')
DEFAULTS = {'enabled': True, 'queues': ['BNL_NPPS_GPU'], 'quiet_s': 180, 'starve_s': 600,
            'no_progress_limit': 3}
PCLIENT_SETUP = os.path.expanduser('~/pclient/run/setup.sh')
AUTH_VO = 'EIC.production'
PCLIENT_TIMEOUT_S = 180
ACTION_INSTANCE = 'ops-agent'


# The record

def unit_ranges(unit):
    """The [first, last, attempt] of each range or run of ranges a unit's
    record names, one-based and inclusive: ``ranges``, a unit of any ranges
    (payload EPICPROD_SWITCH_ES_ANY_RANGES), else ``range``, one run of
    consecutive events, with the attempt of the unit's id. [] when the record
    has neither. Every reader of a unit's events goes through this: ``range``
    of a unit of any ranges is its first range only."""
    if unit.get('ranges'):
        return [list(r) for r in unit['ranges']]
    rng, parts = unit.get('range') or {}, str(unit.get('unit_id') or '').split('-')
    if rng.get('startEvent') is None or rng.get('lastEvent') is None:
        return []
    return [[int(rng['startEvent']), int(rng['lastEvent']), parts[4] if len(parts) > 4 else None]]


def closed_range_ids(record):
    """The distinct range ids of the units in closes that stood. A unit's
    first range id is <task>-<job>-<file>-<event>-<attempt>; its ranges
    start every ``range_events`` events over each of its ``unit_ranges`` (the
    record's range size, one event when the record carries none)."""
    step = max(1, int(record.get('range_events') or 1))
    ids = []
    for u in record.get('done') or []:
        parts = str(u.get('unit_id') or '').split('-')
        if len(parts) < 5:
            continue
        prefix = '-'.join(parts[:3])
        ids += [f'{prefix}-{e}-{attempt}' for first, last, attempt in unit_ranges(u)
                for e in range(first, last + 1, step)]
    return list(dict.fromkeys(ids))


def closed_events(record):
    """The events of the distinct units in closes that stood."""
    spans = {}
    for u in record.get('done') or []:
        ranges = unit_ranges(u)
        if ranges and u.get('unit_id'):
            spans[u['unit_id']] = sum(last - first + 1 for first, last, _ in ranges)
    return sum(spans.values())


def judge(record, age_s, quiet_s, starve_s=0):
    """(act, reason) for one job's record, ``age_s`` since its last write."""
    if not isinstance(record, dict) or record.get('kind') != 'es_record':
        return False, 'not an Event Service record'
    if int(record.get('version') or 1) < 2:
        return False, 'record version 1 carries no end marker'
    if record.get('ended_at'):
        return False, 'the harness ended normally'
    if int(record.get('sequence') or 0) >= RECORD_WRITE_CAP - 1:
        return False, 'the record reached its write cap'
    if age_s < quiet_s:
        waiting = float((record.get('channel') or {}).get('waiting_s') or 0)
        if starve_s and waiting >= starve_s:
            return True, (f'feed starved: range request unanswered {waiting:.0f} s, '
                          f"{len(record.get('in_flight') or [])} units in flight")
        return False, f'record written {age_s:.0f} s ago'
    return True, f'record quiet {age_s:.0f} s'


# The PanDA side: standard library and pandaclient only

def _api(endpoint, data):
    import pandaclient.Client as C
    curl = C._Curl()
    curl.sslCert = C._x509()
    curl.sslKey = C._x509()
    return curl.post(f'{C.server_base_path_ssl}/{endpoint}', data, json_out=True)


def job_state(pandaid):
    """(status, attempt, queue) from the server. The final update must carry
    the attempt: without it the output report is filed under attempt 0, the
    adder drops it as the wrong attempt (adder_gen.py, process_job_report)
    and the job stays holding, and a second final update is ignored as
    already done (job_complex_module.py, updateJobStatus)."""
    import pandaclient.Client as C
    status, jobs = C.getJobStatus([pandaid])
    if status != 0 or not jobs or jobs[0] is None:
        raise RuntimeError(f'job {pandaid}: getJobStatus failed (status {status})')
    j = jobs[0]
    return j.jobStatus, int(j.attemptNr), j.computingSite


def _count_true(rets):
    """update_event_ranges returns its per-range results as text (six
    characters a range, "true, "), not a JSON list."""
    if isinstance(rets, str):
        low = rets.lower()
        return low.count('true'), low.count('true') + low.count('false')
    return sum(1 for x in rets if x is True), len(rets)


def finish_job(pandaid, ids, status='finished', expect_queue=None, expect_attempt=None,
               apply=True, say=print, n_events=None):
    """Credit ``ids`` and send the final update with ``n_events`` (the
    events of those ranges; one a range when not given). Returns a result
    dict; ``ok`` is True only when the server took the final update."""
    out = {'pandaid': int(pandaid), 'ranges': len(ids), 'ok': False}
    job_status, attempt, queue = job_state(pandaid)
    out.update(job_status=job_status, attempt=attempt, queue=queue)
    if job_status not in RUNNING_STATES:
        out['refused'] = f'job is {job_status}: a final update would be ignored'
    elif expect_attempt is not None and int(expect_attempt) != attempt:
        out['refused'] = f'job is at attempt {attempt}, not {expect_attempt}'
    elif expect_queue and queue != expect_queue:
        out['refused'] = f'job is at {queue}, not {expect_queue}'
    if out.get('refused') or not apply:
        return out
    # Nothing to credit is still a lost node, not a failure: a finished job
    # with no ranges ends fg_stumble and counts as a pass (npps0 job
    # 3618786). The caller sends failed only at the no-progress limit.
    out['status'] = status
    credited = 0
    for i in range(0, len(ids), CHUNK):
        batch = [{'eventRangeID': r, 'eventStatus': 'finished'} for r in ids[i:i + CHUNK]]
        http, resp = _api('event/update_event_ranges', {'event_ranges': json.dumps(batch), 'version': 0})
        ok = isinstance(resp, dict) and resp.get('success')
        rets = (((resp or {}).get('data') or {}).get('Returns') or []) if isinstance(resp, dict) else []
        n_true, n_all = _count_true(rets)
        credited += n_true
        say(f'job {pandaid} update_event_ranges {i}-{i + len(batch)}: http {http}, success {ok}, '
            f'{n_true} true of {n_all}'
            + ('' if ok else f', message {(resp or {}).get("message") if isinstance(resp, dict) else resp}'))
    out['credited'] = credited
    # nEvents is the pilot's last heartbeat count until told otherwise; the
    # fine-grained archive does not recompute it (job 3618959: 2,750 shown,
    # 6,750 ranges finished)
    data = {'job_id': int(pandaid), 'job_status': status, 'attempt_nr': attempt,
            'n_events': len(ids) if n_events is None else int(n_events), 'pilot_error_code': PREEMPTED_CODE,
            'pilot_error_diag': 'Event Service node lost (preempted); force-finished from the record '
                                'the harness shipped: every close that stood credited'}
    http, resp = _api('pilot/update_job', data)
    out['update'] = resp if isinstance(resp, dict) else str(resp)
    out['ok'] = bool(isinstance(resp, dict) and resp.get('success'))
    say(f'job {pandaid} update_job {status}: http {http}, response {json.dumps(out["update"])[:400]}')
    return out


def _inside_pclient(payload_path):
    """Run the payload's close-outs; print one JSON line of results."""
    with open(payload_path) as f:
        payload = json.load(f)
    results = []
    for job in payload['jobs']:
        try:
            results.append(finish_job(job['pandaid'], job['ids'], status=job.get('status', 'finished'),
                                      expect_queue=job.get('queue'),
                                      expect_attempt=job.get('attempt'),
                                      say=lambda s: print(s, file=sys.stderr),
                                      n_events=job.get('events')))
        except Exception as e:                                # noqa: BLE001
            results.append({'pandaid': job['pandaid'], 'ok': False, 'error': f'{type(e).__name__}: {e}'})
    print(json.dumps({'results': results}))
    return 0


def finish_in_pclient(jobs, setup=PCLIENT_SETUP, auth_vo=AUTH_VO, timeout=PCLIENT_TIMEOUT_S):
    """Run ``finish_job`` for each of ``jobs`` ({pandaid, ids, queue,
    attempt}) under the PanDA client environment; returns the results.
    The token is the cached one; nothing here can start a device flow."""
    with tempfile.TemporaryDirectory(prefix='es-closeout-') as tmp:
        payload = os.path.join(tmp, 'payload.json')
        with open(payload, 'w') as f:
            json.dump({'jobs': jobs}, f)
        script = (f'source {setup} >/dev/null 2>&1\n'
                  f'export PANDA_AUTH_VO={auth_vo}\n'
                  f'python3 {os.path.abspath(__file__)} --inside-pclient {payload}\n')
        p = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    lines = [ln for ln in (p.stdout or '').splitlines() if ln.startswith('{')]
    if p.returncode != 0 or not lines:
        raise RuntimeError(f'PanDA client step failed (exit {p.returncode}): '
                           f'{(p.stderr or p.stdout or "").strip()[-600:]}')
    return json.loads(lines[-1])['results'], p.stderr


# The cycle: runs in the swf-monitor process

def setting(key, seed=True):
    """The setting, seeded at its default on first read; a dry run reads
    without seeding, so it writes nothing."""
    from monitor_app.models import SysConfig
    if not seed:
        return SysConfig.get_config().get(f'es_closeout.{key}', DEFAULTS[key])
    return SysConfig.get_setting(f'es_closeout.{key}', DEFAULTS[key])


def candidates(queues):
    """Running Event Service jobs at the queues: [(pandaid, jeditaskid,
    queue, attempt)]."""
    from django.db import connections
    from monitor_app.panda.constants import PANDA_SCHEMA
    if not queues:
        return []
    marks = ', '.join(['%s'] * len(queues))
    sql = f"""
        SELECT "pandaid", "jeditaskid", "computingsite", "attemptnr"
        FROM "{PANDA_SCHEMA}"."jobsactive4"
        WHERE "eventservice" IS NOT NULL AND "eventservice" > 0
          AND "jobstatus" = 'running' AND "computingsite" IN ({marks})
    """
    with connections['panda'].cursor() as cursor:
        cursor.execute(sql, list(queues))
        return [(int(p), int(j) if j else None, q, int(a or 0)) for p, j, q, a in cursor.fetchall()]


def no_progress_history(pandaid, limit=50):
    """(jeditaskid, fileid, prior) for the job's input file: ``prior`` is
    the run of the file's immediately preceding jobs, newest first, that
    were lost with no progress, closed out by us (the preempted code) with
    no events, as [(pandaid, node)]; it stops at the first job that was
    anything else."""
    from django.db import connections
    from monitor_app.panda.constants import PANDA_SCHEMA
    with connections['panda'].cursor() as cursor:
        cursor.execute(f'SELECT "jeditaskid", "fileid" FROM "{PANDA_SCHEMA}"."filestable4" '
                       'WHERE "pandaid" = %s AND "type" = %s LIMIT 1', [pandaid, 'input'])
        row = cursor.fetchone()
        if not row:
            return None, None, []
        jeditaskid, fileid = int(row[0]), int(row[1])
        cursor.execute(
            f'SELECT j."pandaid", j."piloterrorcode", j."nevents", j."modificationhost" '
            f'FROM "{PANDA_SCHEMA}"."filestable4" f JOIN "{PANDA_SCHEMA}"."jobsarchived4" j '
            'ON j."pandaid" = f."pandaid" '
            'WHERE f."jeditaskid" = %s AND f."fileid" = %s AND f."type" = %s AND f."pandaid" < %s '
            'ORDER BY f."pandaid" DESC LIMIT %s', [jeditaskid, fileid, 'input', pandaid, limit])
        prior = []
        for pid, code, nevents, host in cursor.fetchall():
            if int(code or 0) != PREEMPTED_CODE or int(nevents or 0) != 0:
                break
            prior.append((int(pid), host or ''))
    return jeditaskid, fileid, prior


def run_cycle(dry_run=False, created_by='es-closeout'):
    """One cycle. Returns (decisions, summary)."""
    # Imported here, not at module level: finish_in_pclient runs this file
    # as a bare script inside the PanDA client, where a package-relative
    # import fails.
    from monitor_app.epicprod_logging import log_epicprod_action
    from monitor_app.payload_reports import sweeper_client

    from . import es_records

    t0 = time.monotonic()
    seed = not dry_run
    enabled, queues = setting('enabled', seed), setting('queues', seed)
    quiet_s = float(setting('quiet_s', seed))
    starve_s = float(setting('starve_s', seed))
    no_progress_limit = max(1, int(setting('no_progress_limit', seed)))
    if not isinstance(queues, (list, tuple)) or not all(isinstance(q, str) for q in queues):
        raise ValueError(f'es_closeout.queues is not a list of queue names: {queues!r}')
    summary = {'enabled': bool(enabled), 'queues': list(queues), 'quiet_s': quiet_s,
               'jobs': 0, 'quiet': 0, 'closed': 0, 'failed': 0}
    decisions = []
    if enabled:
        store = sweeper_client()
        if store is None:
            raise RuntimeError('the report store credential is unusable')
        client, bucket, prefix = store
        to_close = []
        for pandaid, jeditaskid, queue, attempt in candidates(queues):
            summary['jobs'] += 1
            d = {'pandaid': pandaid, 'jeditaskid': jeditaskid, 'queue': queue, 'attempt': attempt}
            try:
                # The harness's own record says whether the node is alive. The
                # job's closes, hundreds of objects, are read only for a job
                # that is to be closed, which is then judged on that reading.
                for read in (es_records.head, es_records.load):
                    record = read(client, bucket, prefix, pandaid)
                    age = time.time() - float(record.get('written_at') or 0)
                    act, reason = judge(record, age, quiet_s, starve_s)
                    if not act:
                        break
            except Exception as e:                            # noqa: BLE001
                d.update(act=False, reason='no record' if 'NoSuchKey' in str(e) else f'record unreadable: {e}')
                decisions.append(d)
                continue
            d.update(act=act, reason=reason, record_age_s=round(age))
            if act:
                d['ids'] = closed_range_ids(record)
                d['events'] = closed_events(record)
                d['status'] = 'finished'
                if not d['ids']:
                    # A pass without progress. Failed only when the file's
                    # jobs keep losing their node before anything stands.
                    _, d['fileid'], prior = no_progress_history(pandaid)
                    d['streak'] = len(prior) + 1
                    d['streak_jobs'] = [pandaid] + [p for p, _ in prior]
                    d['streak_nodes'] = [h for _, h in prior]
                    if d['streak'] >= no_progress_limit:
                        d['status'] = 'failed'
                to_close.append(d)
            decisions.append(d)
        summary['quiet'] = len(to_close)
        if to_close and not dry_run:
            try:
                results, _ = finish_in_pclient([{'pandaid': d['pandaid'], 'ids': d['ids'], 'events': d['events'],
                                                 'status': d['status'],
                                                 'queue': d['queue'], 'attempt': d['attempt']}
                                                for d in to_close])
            except Exception as e:                            # noqa: BLE001
                results = [{'pandaid': d['pandaid'], 'ok': False, 'error': str(e)} for d in to_close]
            by_id = {r['pandaid']: r for r in results}
            for d in to_close:
                r = by_id.get(d['pandaid'], {'ok': False, 'error': 'no result'})
                d['result'] = r
                ok = bool(r.get('ok'))
                summary['closed' if ok else 'failed'] += 1
                log_epicprod_action(
                    ACTION_INSTANCE, 'es_closeout', subject_type='panda_job',
                    subject_key=str(d['pandaid']), username=created_by,
                    outcome='ok' if ok else ('refused' if r.get('refused') else 'error'),
                    sublevel='normal', live_default=True,
                    message=(f"Event Service job {d['pandaid']} at {d['queue']}: {d['reason']}; "
                             + ((f"closed {d['status']}, {len(d['ids'])} ranges of closes that stood credited"
                                 + (f"; no progress, {d['streak']} in a row on file {d.get('fileid')}"
                                    if 'streak' in d else ''))
                                if ok else f"not closed: {r.get('refused') or r.get('error') or r.get('update')}")),
                    ranges=len(d['ids']), jeditaskid=d['jeditaskid'] or 0,
                    record_age_s=d['record_age_s'], status=d['status'],
                    no_progress_streak=d.get('streak', 0))
                if ok and d['status'] == 'failed':
                    log_epicprod_action(
                        ACTION_INSTANCE, 'es_no_progress_limit', subject_type='panda_file',
                        subject_key=f"{d['jeditaskid']}:{d.get('fileid')}", username=created_by,
                        outcome='error', sublevel='normal', live_default=True,
                        message=(f"Event Service file {d.get('fileid')} of task {d['jeditaskid']}: "
                                 f"{d['streak']} jobs in a row lost their node with no progress "
                                 f"(jobs {', '.join(map(str, d['streak_jobs']))}; earlier nodes "
                                 f"{', '.join(d['streak_nodes']) or 'none recorded'}); job {d['pandaid']} "
                                 "sent failed so it counts against maxFailure. A job that takes its "
                                 "own node down looks like this; read the jobs' records."),
                        jeditaskid=d['jeditaskid'] or 0, fileid=d.get('fileid') or 0,
                        streak=d['streak'], jobs=d['streak_jobs'], limit=no_progress_limit)
    if not dry_run:
        # After the close-outs, so a closed job no longer holds the node.
        from .perlmutter_production import replenish
        summary['production'] = replenish(created_by)
    summary['duration_ms'] = int((time.monotonic() - t0) * 1000)
    if not dry_run:
        log_epicprod_action(
            ACTION_INSTANCE, 'es_closeout_cycle', subject_type='panda_queue',
            subject_key=','.join(queues), username=created_by,
            outcome='ok' if not summary['failed'] else 'error',
            duration_ms=summary['duration_ms'], sublevel='low', live_default=False,
            jobs=summary['jobs'], quiet=summary['quiet'], closed=summary['closed'],
            failed=summary['failed'])
    for d in decisions:
        d.pop('ids', None)
    return decisions, summary


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--inside-pclient':
        sys.exit(_inside_pclient(sys.argv[2]))
    print('usage: es_closeout.py --inside-pclient <payload.json>', file=sys.stderr)
    sys.exit(2)
