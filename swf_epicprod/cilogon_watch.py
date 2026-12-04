"""The CILogon watch: whether the token issuer issues storage tokens, and the
release of the tasks the task failure guard paused for its refusals.

Each front cycle it asks the PanDA server, with the robot proxy, for a
storage token at a path of its own, so neither the robot's cache nor the
server's answers it, and counts the production jobs that ended since its
last check refused a storage token (payload exits 90 and 91). A cycle is
clean when the token is issued and no job was refused. After
``CLEAN_TO_RELEASE`` clean cycles in a row it resumes each task held for
CILogon (a verified guard pause with ``hold: cilogon``, task_failure_guard)
that is still paused with no other operation on it since the pause. A task
paused for any other reason is never touched.

Torre Wenaus, 2026-12-04: "job kills register properly that cilogon killed
thjem. tasks register that they are pausing because cilogon killed their
jobs. Brain registers that CIlogon has jhust started working agaiun so all
these cilogon holds can continue." docs/CONTINUOUS_PRODUCTION.md, CILogon
holds.
"""

import time
from datetime import datetime, timezone

STATE_KEY = 'cilogon_state'
STATE_TTL_S = 24 * 3600
SOURCE = 'front_cilogon_release'
# The token the watch asks for: at the stash's door, under a path of its own
# for each check.
AUDIENCE = 'epicxrd1.sdcc.bnl.gov'
WATCH_PATH = '/eic/EPIC/.cilogon-watch'
TIMEOUT_S = 30
# Clean cycles in a row before the holds are released (Torre's "yes" to two,
# 2026-12-04).
CLEAN_TO_RELEASE = 2
TOKEN_REFUSED_EXITS = (90, 91)


def ask_token(now=None):
    """One token request: (outcome, detail), the outcome 'issued', 'refused'
    (the server answered and gave none), or 'no_answer'."""
    from swf_epicprod import jlab_auth
    path = f'{WATCH_PATH}/{int(now if now is not None else time.time())}'
    try:
        jlab_auth.panda_token('storage', audience=AUDIENCE,
                              scope=f'storage.create:{path}', timeout=TIMEOUT_S)
    except jlab_auth.TokenRefused as exc:
        return 'refused', str(exc)
    except jlab_auth.NoToken as exc:
        return 'no_answer', str(exc)
    return 'issued', ''


def jobs_refused(queues, since):
    """Production jobs on ``queues`` that ended at or after ``since`` (an
    aware datetime) refused a storage token: {jeditaskid: count}."""
    from django.db import connections
    from monitor_app.panda.constants import PANDA_SCHEMA
    if not queues or since is None:
        return {}
    cutoff = since.astimezone(timezone.utc).replace(tzinfo=None)
    codes = [str(c) for c in TOKEN_REFUSED_EXITS]
    predicate = ("jobstatus = 'failed' AND computingsite = ANY(%s) AND endtime >= %s "
                 "AND (exeerrorcode = ANY(%s) OR transexitcode = ANY(%s))")
    params = [list(queues), cutoff, list(TOKEN_REFUSED_EXITS), codes]
    with connections['panda'].cursor() as cursor:
        cursor.execute(
            'SELECT jeditaskid, count(*) FROM ('
            f'SELECT pandaid, jeditaskid FROM "{PANDA_SCHEMA}".jobsactive4 WHERE {predicate} '
            'UNION '
            f'SELECT pandaid, jeditaskid FROM "{PANDA_SCHEMA}".jobsarchived4 WHERE {predicate}'
            ') jobs GROUP BY jeditaskid', params + params)
        return {int(task): int(n) for task, n in cursor.fetchall()}


def advance(previous, outcome, refused_jobs, now):
    """The next state from the previous one, this check's outcome and the
    jobs refused since the last check. ``state`` is 'down' from a refused
    check until ``CLEAN_TO_RELEASE`` clean cycles in a row, then 'up';
    a check with no answer is neither and breaks the run of clean cycles."""
    previous = previous or {}
    state = previous.get('state') or 'up'
    since = previous.get('since')
    clean = outcome == 'issued' and not refused_jobs
    run = (int(previous.get('clean_run') or 0) + 1) if clean else 0
    if outcome == 'refused' and state != 'down':
        state, since = 'down', now.isoformat()
    elif state == 'down' and run >= CLEAN_TO_RELEASE:
        state, since = 'up', now.isoformat()
    return {'state': state, 'since': since or now.isoformat(), 'checked_at': now.isoformat(),
            'outcome': outcome, 'clean_run': run, 'jobs_refused': sum(refused_jobs.values()),
            'jobs_refused_by_task': {str(k): v for k, v in sorted(refused_jobs.items())},
            'last_refused_at': (now.isoformat() if outcome == 'refused' or refused_jobs
                                else previous.get('last_refused_at'))}


def held_tasks():
    """The tasks held for CILogon: each task's latest verified guard pause
    with ``hold: cilogon`` and no operation on the task requested after it,
    the task still paused in PanDA. [(task, pause record)]."""
    from monitor_app.models import PandaTaskOperation
    from monitor_app.panda.queries import get_task_operation_targets
    holds = {}
    for op in (PandaTaskOperation.objects
               .filter(operation='pause', status='verified', evidence__hold='cilogon')
               .order_by('jedi_task_id', '-requested_at')):
        holds.setdefault(op.jedi_task_id, op)
    out = []
    for task_id, op in holds.items():
        if (PandaTaskOperation.objects.filter(jedi_task_id=task_id,
                                              requested_at__gt=op.requested_at).exists()):
            continue
        current = get_task_operation_targets([task_id])
        if current and current[0]['status'] == 'paused':
            out.append((current[0], op))
    return out


def _release(task, pause, created_by, state):
    from monitor_app.epicprod_logging import log_epicprod_action
    from monitor_app.panda.operations import queue_task_operation
    record, created = queue_task_operation(
        task=task, operation='resume', requested_by=created_by, source=SOURCE,
        evidence={'hold': 'cilogon', 'pause_operation_id': str(pause.id),
                  'clean_run': state['clean_run'], 'checked_at': state['checked_at']},
        reason='CILogon issues tokens again')
    if created:
        log_epicprod_action(
            'front', 'cilogon_release', subject_type='panda_task',
            subject_key=str(task['jeditaskid']), subject_label=task['taskname'],
            username=created_by, outcome='resume_requested', sublevel='normal',
            live_default=False, message=f"Resuming {task['taskname']}: CILogon issues tokens again",
            operation_id=str(record.id), pause_operation_id=str(pause.id))
    return {'jeditaskid': task['jeditaskid'], 'taskname': task['taskname'],
            'outcome': 'resume_requested' if created else 'resume_pending',
            'operation_id': str(record.id)}


def read_state():
    from monitor_app.models import CachedProduct
    row = CachedProduct.objects.filter(key=STATE_KEY).first()
    return (row.value if row is not None else None) or {}


def run(queues, *, enabled, mode, dry_run, created_by, now=None, ask=ask_token):
    """One front cycle of the watch: the check, the state, and in the
    front's active mode the release of the CILogon holds. Returns the
    cycle's record."""
    from monitor_app.cached_product import get_product
    from monitor_app.epicprod_logging import log_epicprod_action

    if not enabled:
        return {}
    now = now or datetime.now(timezone.utc)
    previous = read_state()
    last = previous.get('checked_at')
    since = datetime.fromisoformat(last) if last else now
    outcome, detail = ask()
    refused = jobs_refused(queues, since)
    state = advance(previous, outcome, refused, now)
    state['detail'] = ' '.join((detail or '').split())[:300]
    record = dict(state, releases=[])
    if not dry_run:
        get_product(STATE_KEY, lambda: state, ttl_seconds=STATE_TTL_S, refresh=True)
        went = previous.get('state') or 'up'
        if state['state'] != went:
            down = state['state'] == 'down'
            log_epicprod_action(
                'front', 'cilogon_state', subject_type='service', subject_key='cilogon',
                subject_label='CILogon', username=created_by,
                outcome=state['state'], sublevel='high' if down else 'normal', live_default=True,
                message=('CILogon refusing storage tokens' if down
                         else 'CILogon issuing storage tokens again'),
                check=state['outcome'], clean_run=state['clean_run'],
                jobs_refused=state['jobs_refused'], detail=state['detail'])
    if state['clean_run'] >= CLEAN_TO_RELEASE:
        held = held_tasks()
        acting = mode == 'active' and not dry_run
        for task, pause in held:
            if acting:
                record['releases'].append(_release(task, pause, created_by, state))
            else:
                record['releases'].append({'jeditaskid': task['jeditaskid'],
                                           'taskname': task['taskname'],
                                           'outcome': 'would_resume'})
    return record
