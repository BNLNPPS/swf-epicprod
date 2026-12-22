"""Who may send a production task on its way to PanDA
(CONTINUOUS_PRODUCTION.md, Who may queue).

A PAC or operations approves what runs, on the campaign plan. Operations
queues it, and only what is approved; an unapproved task goes only with a
written reason, recorded in the action stream. A trial within the event limit is open
to any account that may act, since a small run is how a configuration is
proved.

The rule holds for a person at every entrance to the ready buffer: submit,
the two reruns, locking a task (the front feeds a locked task by itself),
and an edit that sets the same state. Machinery calls the services
directly and is not a person: the front, the release of a waiting trial
and the site feeders are unaffected.

``decide`` is the rule, with no database. ``refusal`` reads the record,
writes down every refusal, and refuses only while the SysConfig knob
``submission_authority_enforce`` is true; until then it observes, so live
use shows who the rule would stop before it stops anyone. While it only
observes, a fault in reading the record is logged and stops nothing.
"""
import logging

_log = logging.getLogger(__name__)

ENFORCE_KEY = 'submission_authority_enforce'
TRIAL_LIMIT_KEY = 'submission_trial_max_events'
#: The largest trial any account may run, unless SysConfig says otherwise.
DEFAULT_TRIAL_LIMIT = 10_000

SUBMIT, RERUN, LOCK = 'submit', 'rerun', 'lock'
KINDS = (SUBMIT, RERUN, LOCK)

#: Marks in a task's overrides that the front reads as work to feed, by the
#: key alone, whatever its value.
FEED_MARKS = ('queued', 'unplaced')

NOT_OPS = ('Operations queues production tasks. Your account does not hold '
           'that role; an administrator can grant it on the User admin page.')
_APPROVE_FIRST = 'A PAC or operations approves it there first.'
_ACT = {SUBMIT: 'queue it', RERUN: 'rerun it', LOCK: 'lock it, which queues it'}


def decide(*, kind, ops, trial_events=None, trial_limit=DEFAULT_TRIAL_LIMIT,
           approved=True, why='', reason=''):
    """``(allowed, text, needs_reason)`` for one person and one task.

    ``trial_events`` is the size of a trial, None for a production task.
    ``approved`` and ``why`` say whether the campaign plan includes the
    configuration; a rerun repeats work already let through, so it asks
    for the role alone."""
    if kind not in KINDS:
        raise ValueError(f'kind must be one of {", ".join(KINDS)}')
    if trial_events is not None:
        if ops or trial_events <= trial_limit:
            return True, '', False
        size = (f'of {trial_events:,} events' if trial_events != float('inf')
                else 'with no recorded size')
        return False, (f'A trial {size} is larger than the '
                       f'{trial_limit:,} events any account may run. Run a smaller one, '
                       'or ask operations.'), False
    if not ops:
        return False, NOT_OPS, False
    if kind == RERUN or approved or str(reason or '').strip():
        return True, '', False
    return False, (f'{why} To {_ACT[kind]} anyway, give a reason; it is '
                   'recorded in the action stream.'), True


def plan_standing(task):
    """``(approved, why)``: whether the task's campaign plan includes its
    configuration. A campaign with no plan in the making approves nothing
    row by row, so nothing is missing there."""
    from .instancing import _plan_governs

    campaign = task.campaign
    if campaign is None:
        return True, ''
    plan = (campaign.data or {}).get('plan') or {}
    config = task.dataset.physics_config if task.dataset_id else None
    label = config.label if config else ''
    entry = plan.get(label)
    if entry:
        disposition = entry.get('disposition')
        if disposition == 'include':
            return True, ''
        word = {'defer': 'defers', 'retire': 'retires'}.get(disposition, 'does not include')
        return False, f'The {campaign.name} plan {word} {label}. {_APPROVE_FIRST}'
    if not _plan_governs(campaign.name, plan):
        return True, ''
    return False, (f'{label or task.composed_name} is not approved on the '
                   f'{campaign.name} plan. {_APPROVE_FIRST}')


def trial_size(task):
    """The events of a trial task, None for a production task. A trial that
    records no size reads as larger than any limit."""
    mark = ((task.dataset.metadata or {}).get('trial') if task.dataset_id else None)
    if not mark:
        return None
    events = (task.dataset.metadata or {}).get('trial_events')
    try:
        size = int(events)
    except (TypeError, ValueError):
        size = 0
    return size if size > 0 else float('inf')


def enforcing():
    from monitor_app.models import SysConfig
    return bool(SysConfig.get_setting(ENFORCE_KEY, False))


def trial_limit():
    from monitor_app.models import SysConfig
    try:
        return int(SysConfig.get_setting(TRIAL_LIMIT_KEY, DEFAULT_TRIAL_LIMIT))
    except (TypeError, ValueError):
        return DEFAULT_TRIAL_LIMIT


def may_queue(username):
    """Whether an account holds the role that queues production work."""
    from monitor_app.authority import get_authority, is_ops, may_act
    if not username:
        return False
    record = get_authority(username)
    return may_act(record) and is_ops(record)


def refusal(task, username, kind, *, reason='', strict=False, source='web',
            changed=''):
    """None when the act goes ahead, else ``{'detail', 'authority',
    'needs_reason'}`` for the caller to answer with (HTTP 403).

    ``strict`` refuses whatever the knob says: for an entrance that is new
    with the rule and so has no earlier use to observe. ``changed`` says
    that the act alters what an already queued task runs, which the plan's
    approval of the task as it was does not cover. Every refusal, made or
    only observed, and every reason given is one action-stream event."""
    try:
        # Read on every act, so the knob is on the System page from the first.
        refuse = enforcing()
    except Exception:                                          # noqa: BLE001
        _log.exception('submission rule: %s could not be read', ENFORCE_KEY)
        refuse = False
    if refuse or strict:
        return _refusal(task, username, kind, reason, source, changed, refuse=True)
    try:
        return _refusal(task, username, kind, reason, source, changed, refuse=False)
    except Exception:                                          # noqa: BLE001
        _log.exception('submission rule: could not be observed on %s', task)
        return None


def _refusal(task, username, kind, reason, source, changed, *, refuse):
    from monitor_app.epicprod_logging import log_epicprod_action

    reason = str(reason or '').strip()
    ops = may_queue(username)
    events = trial_size(task)
    approved, why = ((True, '') if events is not None
                     else (False, changed) if changed else plan_standing(task))
    allowed, text, needs_reason = decide(
        kind=kind, ops=ops, trial_events=events, trial_limit=trial_limit(),
        approved=approved, why=why, reason=reason)
    event = dict(subject_type='campaign_task', subject_key=task.composed_name,
                 username=username or '', sublevel='normal', kind=kind)
    if allowed:
        if events is None and kind != RERUN and not approved:
            log_epicprod_action(
                source, 'submission_unapproved', live_default=True,
                message=(f'{task.composed_name}: {kind} allowed without plan '
                         f'approval: {reason}'),
                reason=reason, **event)
        return None
    log_epicprod_action(
        source, 'submission_refused' if refuse else 'submission_would_refuse',
        outcome='error' if refuse else 'ok', reason=text,
        message=(f'{task.composed_name}: {kind} by {username or "no account"} '
                 + ('refused: ' if refuse else 'would be refused: ') + text), **event)
    if not refuse:
        return None
    return {'detail': text, 'authority': 'refused', 'needs_reason': needs_reason}
