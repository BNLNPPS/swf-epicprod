"""Where each row of a campaign's plan stands, from the decision to PanDA,
and the step that queues approved rows (CONTINUOUS_PRODUCTION.md, The plan
page).

A row moves through one line of stages: to decide, approved, draft, ready
buffer, in PanDA, delivered; or it is set aside. The stage is read from
the plan entry and the configuration's newest working task in the
campaign, never stored, so it cannot disagree with them.
"""
import logging

_log = logging.getLogger(__name__)

DECIDE, APPROVED, DRAFT, BUFFER, PANDA, DELIVERED, ASIDE = (
    'decide', 'approved', 'draft', 'buffer', 'panda', 'delivered', 'aside')
STAGE_LABELS = {DECIDE: 'To decide', APPROVED: 'Approved', DRAFT: 'Draft',
                BUFFER: 'Ready buffer', PANDA: 'In PanDA',
                DELIVERED: 'Delivered', ASIDE: 'Set aside'}
STAGES = tuple(STAGE_LABELS)
#: Approved work that nobody has queued yet.
WAITING_FOR_QUEUE = (APPROVED, DRAFT)

#: One bulk call takes at most this many rows; the page sends more in turn.
QUEUE_BATCH = 100


def stage_of(state, disposition, task=None, delivered=False):
    """The stage of a plan row. ``state`` is the row's (proposed, approved,
    denied), ``task`` the ``task_state`` of its configuration's newest
    working task or None, ``delivered`` whether the campaign's delivery
    record has met its target."""
    if state == 'proposed':
        return DECIDE
    if state == 'denied' or disposition != 'include':
        return ASIDE
    if delivered:
        return DELIVERED
    return (task or {}).get('stage') or APPROVED


def task_state(status, panda_task_id, overrides, in_flight=False):
    """The stage one task has reached. A locked task is in the buffer: the
    front feeds it by itself. A submission on its way, with no PanDA
    number yet, is counted in PanDA, so it is not queued twice."""
    if panda_task_id or in_flight or status in ('submitted', 'completed', 'failed'):
        return PANDA
    if status == 'ready' or 'queued' in (overrides or {}):
        return BUFFER
    return DRAFT


def opening_choice(consensus, disposition, delivered=None):
    """What an undecided row's Decision opens on: the conveners' choice
    where they agree, the proposal's where the row has no convener, and
    empty (a person has to choose) where conveners differ or have not all
    answered, or where a kept row delivered nothing in the campaign it is
    drawn from. ``delivered`` is that count, None when there is no such
    campaign to read."""
    state = (consensus or {}).get('state')
    if state == 'agree':
        choice = consensus.get('disposition') or ''
    elif state == 'none':
        choice = disposition or 'include'
    else:
        return ''
    if choice == 'include' and delivered is not None and delivered <= 0:
        return ''
    return choice


def plan_source_campaign(campaign):
    """The campaign a plan is drawn from: the current one, or the last one
    once the plan's own campaign is current. None when there is none, or
    when it is not older."""
    from .models import Campaign
    from .views import _promotion_forward

    source = (Campaign.objects.filter(
        lifecycle='last' if campaign.lifecycle == 'current' else 'current')
        .exclude(pk=campaign.pk).first())
    return source if source and _promotion_forward(campaign.name, source.name) else None


def campaign_task_states(campaign):
    """{pc label: {'pk', 'name', 'release', 'stage', 'withdrawn', 'target',
    'priority'}} of each physics configuration's newest working task in the
    campaign: trials and past-output records are not what the plan carries
    forward. A draft of an edition that has another task in the buffer or
    in PanDA reads as that task, since sending both would produce the
    edition twice. ``withdrawn`` says the task's release is test-only, and
    ``target`` is the edition's included one or None."""
    from .models import PandaTasks, ProdTask
    from .services import campaign_withdrawn_editions

    if campaign is None:
        return {}
    withdrawn = campaign_withdrawn_editions(campaign.name)
    in_flight = set(_open_attempts(PandaTasks.objects.filter(
        prod_task__campaign=campaign)).values_list('prod_task_id', flat=True))
    out, on_its_way = {}, {}
    for t in (ProdTask.objects.filter(campaign=campaign,
                                      dataset__physics_config__isnull=False)
              .exclude(status='past_output')
              .select_related('dataset', 'dataset__physics_config')
              .order_by('pk')):
        if (t.dataset.metadata or {}).get('trial'):
            continue
        release = t.dataset.detector_version or ''
        state = {
            'pk': t.pk, 'name': t.composed_name, 'release': release,
            'stage': task_state(t.status, t.panda_task_id, t.overrides,
                                in_flight=t.pk in in_flight),
            'withdrawn': release in withdrawn, 'priority': t.priority,
            'target': (t.dataset.expected_events
                       if t.dataset.expected_events_source == 'included' else None)}
        if state['stage'] == DRAFT:
            state = on_its_way.get(t.composed_name, state)
        elif t.status != 'failed':
            on_its_way[t.composed_name] = state
        out[t.dataset.physics_config.label] = state
    return out


def _open_attempts(attempts):
    """The submissions of ``attempts`` with no PanDA number yet."""
    return (attempts.filter(jedi_task_id__isnull=True)
            .exclude(status_snapshot='submit_failed'))


def _when(value):
    """An ISO time as a datetime, or None."""
    from django.utils.dateparse import parse_datetime
    return parse_datetime(value) if isinstance(value, str) else value


def _take_plan_numbers(task, entry, by):
    """Give a draft the target and priority its plan row was approved at,
    where the row was decided after the draft was made or the draft has no
    included target: approving again means the numbers then shown. A target
    a person set on the edition later than the decision stays; '' or why
    the draft is then not queued from the plan."""
    from .commands import PRIORITY_LEVELS
    from .services import dataset_expected_events_set

    edition = task.dataset
    decided = _when(entry.get('updated_at'))
    target, priority = entry.get('target_events'), entry.get('priority')
    history = (((edition.metadata or {}).get('expected_events') or {})
               .get('history') or [])
    set_at = _when((history[-1] if history else {}).get('changed_at'))
    included = (edition.expected_events is not None
                and edition.expected_events_source == 'included')
    after_draft = decided is not None and decided > task.created_at
    if target is not None and not (included and edition.expected_events == target):
        if included and not (after_draft and (set_at is None or decided > set_at)):
            return (f'its draft is at {edition.expected_events:,} events and the plan '
                    f'at {target:,}. Queue it from its own page, or approve it again '
                    'at the number meant.')
        dataset_expected_events_set(
            [{'name': edition.composed_name, 'expected_events': target,
              'source': 'included'}],
            'campaign plan target, set when queued from the plan', changed_by=by)
        edition.refresh_from_db()
    if (priority in PRIORITY_LEVELS and task.priority != priority
            and (after_draft or task.priority is None)):
        task.priority = priority
        task.save(update_fields=['priority', 'updated_at'])
    return ''


def _queue_row(campaign, label, state, plan, *, by, reason):
    """Queue one row's draft. None when it is queued, else ``{'why',
    'needs_reason'}``."""
    from django.db import transaction

    from . import submission_authority as authority
    from .models import ProdTask
    from .services import (prodtask_queue_submission,
                           prodtask_readiness_problems)

    if state is None:
        return {'why': 'no draft task yet'}
    if state['stage'] != DRAFT:
        return {'why': ('already in the ready buffer' if state['stage'] == BUFFER
                        else 'already in PanDA')}
    if state['withdrawn']:
        return {'why': f'its release {state["release"]} is withdrawn'}
    with transaction.atomic():
        # Read again under the lock: another person or the front may have
        # sent it since the page's rows were read.
        held = ProdTask.objects.select_for_update().filter(pk=state['pk']).first()
        if held is None:
            return {'why': 'its draft was deleted meanwhile'}
        if task_state(held.status, held.panda_task_id, held.overrides,
                      in_flight=_open_attempts(held.panda_tasks).exists()) != DRAFT:
            return {'why': 'queued by someone else meanwhile'}
        task = ProdTask.objects.select_related(
            'dataset', 'dataset__physics_config', 'campaign', 'prod_config',
            'request').get(pk=held.pk)
        entry = plan.get(label) or {}
        if entry.get('disposition') == 'include' and authority.may_queue(by):
            why = _take_plan_numbers(task, entry, by)
            if why:
                return {'why': why}
        problems = prodtask_readiness_problems(task, plan=plan)
        if problems:
            return {'why': ' '.join(problems)}
        refused = authority.refusal(task, by, authority.SUBMIT, reason=reason,
                                    strict=True)
        if refused is not None:
            return {'why': refused['detail'], 'needs_reason': refused['needs_reason']}
        prodtask_queue_submission(task=task, kind='submit', changed_by=by)
    return None


def _each_row(labels, act):
    """``(done, left)`` of one act per row. A row that fails is left with
    its reason and never stops the rows after it."""
    from .services import ServiceError

    done, left = [], []
    for label in labels:
        try:
            problem = act(label)
        except ServiceError as e:
            problem = {'why': str(e.detail)}
        except Exception as e:                                 # noqa: BLE001
            _log.exception('plan step: %s', label)
            problem = {'why': f'it could not be read ({type(e).__name__}: {e})'}
        if problem is None:
            done.append(label)
        else:
            left.append({'pc': label, **problem})
    return done, left


def plan_queue(campaign, labels, *, by, reason=''):
    """Put the draft tasks of the named configurations in the ready buffer,
    each held to ``submission_authority`` as one person's submission and at
    the numbers its plan row was approved at (``_take_plan_numbers``).
    Returns ``{'queued': [label], 'left': [{'pc', 'why'}]}``: a row with no
    draft, at a withdrawn release, or whose task the front would hold as
    not ready, is left where it is and says why."""
    from .services import campaign_plan_get

    states = campaign_task_states(campaign)
    plan = campaign_plan_get(campaign.name)
    queued, left = _each_row(labels, lambda label: _queue_row(
        campaign, label, states.get(label), plan, by=by, reason=reason))
    return {'queued': queued, 'left': left}


def plan_unqueue(campaign, labels, *, by):
    """Take the named configurations' tasks back out of the ready buffer.
    A locked task stays: the front feeds it by itself, with or without a
    mark. Returns ``{'taken': [label], 'left': [{'pc', 'why'}]}``."""
    from .models import ProdTask
    from .services import prodtask_unqueue

    states = campaign_task_states(campaign)

    def take(label):
        state = states.get(label)
        if state is None or state['stage'] != BUFFER:
            return {'why': 'not in the ready buffer'}
        task = ProdTask.objects.get(pk=state['pk'])
        if task.status == 'ready':
            return {'why': 'its task is locked, which cannot be undone here'}
        prodtask_unqueue(task=task, changed_by=by)
        return None
    taken, left = _each_row(labels, take)
    return {'taken': taken, 'left': left}


def rows_without_draft(campaign, labels, result, source_name):
    """``[{'pc', 'why'}]`` for each named row that has no task in the
    campaign after ``instancing.execute_campaign_instancing`` returned
    ``result``: what the plan page says about a draft it did not make."""
    states = campaign_task_states(campaign)
    why = {
        'conflict': 'the catalog holds or ends it, against the plan',
        'no_context': f'no good run in {source_name} to copy the settings from',
        'name_collision': 'another edition already has the name it would take',
        'unresolved': 'its physics configuration cannot be read from its tags',
        'hold': 'it is deferred', 'final': 'it is retired',
        'undecided': 'it is not approved on the plan'}
    left = []
    for label in labels:
        if label in states:
            continue
        cls, item = result['classes'].get(label, ('', {}))
        if label in result['not_in_source']:
            text = f'it is not in {source_name}; make its task by hand'
        elif cls == 'aligned':
            text = (f'its edition {(item.get("target_editions") or [""])[0]} is there '
                    'without a task; add one on the task compose page')
        else:
            text = why.get(cls) or 'no draft was made; see the errors'
        left.append({'pc': label, 'why': text})
    return left
