"""Where each row of a campaign's plan stands, from the decision to PanDA,
and the step that queues approved rows (CONTINUOUS_PRODUCTION.md, The plan
page).

A row moves through one line of stages: to decide, approved, draft, ready
buffer, in PanDA, delivered; or it is set aside. The stage is read from
the plan entry and the configuration's newest working task in the
campaign, never stored, so it cannot disagree with them.
"""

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
    if status == 'ready' or (overrides or {}).get('queued'):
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
    """{pc label: {'pk', 'name', 'release', 'stage'}} of each physics
    configuration's newest working task in the campaign: trials and
    past-output records are not what the plan carries forward."""
    from .models import PandaTasks, ProdTask

    if campaign is None:
        return {}
    in_flight = set(PandaTasks.objects.filter(
        prod_task__campaign=campaign, jedi_task_id__isnull=True)
        .exclude(status_snapshot='submit_failed')
        .values_list('prod_task_id', flat=True))
    out = {}
    for t in (ProdTask.objects.filter(campaign=campaign,
                                      dataset__physics_config__isnull=False)
              .exclude(status='past_output')
              .select_related('dataset', 'dataset__physics_config')
              .order_by('pk')):
        if (t.dataset.metadata or {}).get('trial'):
            continue
        out[t.dataset.physics_config.label] = {
            'pk': t.pk, 'name': t.composed_name,
            'release': t.dataset.detector_version or '',
            'stage': task_state(t.status, t.panda_task_id, t.overrides,
                                in_flight=t.pk in in_flight)}
    return out


def plan_queue(campaign, labels, *, by, reason=''):
    """Put the draft tasks of the named configurations in the ready buffer,
    each held to ``submission_authority`` as one person's submission.
    Returns ``{'queued': [label], 'left': [{'pc', 'why'}]}``: a row with no
    draft, or whose task the front would hold as not ready, is left where
    it is and says why."""
    from . import submission_authority as authority
    from .models import ProdTask
    from .services import (ServiceError, campaign_plan_get,
                           prodtask_queue_submission,
                           prodtask_readiness_problems)

    states = campaign_task_states(campaign)
    plan = campaign_plan_get(campaign.name)
    queued, left = [], []
    for label in labels:
        state = states.get(label)
        if state is None or state['stage'] != DRAFT:
            left.append({'pc': label, 'why': (
                'no draft task yet' if state is None
                else 'already in the ready buffer' if state['stage'] == BUFFER
                else 'already in PanDA')})
            continue
        task = (ProdTask.objects.select_related(
            'dataset', 'dataset__physics_config', 'campaign', 'prod_config',
            'request').get(pk=state['pk']))
        refused = authority.refusal(task, by, authority.SUBMIT, reason=reason,
                                    strict=True)
        if refused is not None:
            left.append({'pc': label, 'why': refused['detail'],
                         'needs_reason': refused['needs_reason']})
            continue
        try:
            problems = prodtask_readiness_problems(task, plan=plan)
            if problems:
                left.append({'pc': label, 'why': ' '.join(problems)})
                continue
            prodtask_queue_submission(task=task, kind='submit', changed_by=by)
        except ServiceError as e:
            left.append({'pc': label, 'why': str(e.detail)})
            continue
        queued.append(label)
    return {'queued': queued, 'left': left}


def plan_unqueue(campaign, labels, *, by):
    """Take the named configurations' tasks back out of the ready buffer.
    A locked task has no mark to remove and is left. Returns ``{'taken':
    [label], 'left': [{'pc', 'why'}]}``."""
    from .models import ProdTask
    from .services import ServiceError, prodtask_unqueue

    states = campaign_task_states(campaign)
    taken, left = [], []
    for label in labels:
        state = states.get(label)
        if state is None or state['stage'] != BUFFER:
            left.append({'pc': label, 'why': 'not in the ready buffer'})
            continue
        try:
            prodtask_unqueue(task=ProdTask.objects.get(pk=state['pk']), changed_by=by)
        except ServiceError as e:
            left.append({'pc': label, 'why': str(e.detail)})
            continue
        taken.append(label)
    return {'taken': taken, 'left': left}
