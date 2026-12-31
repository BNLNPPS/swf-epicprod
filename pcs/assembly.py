"""Campaign assembly: generating the plan-proposal set
(CONTINUOUS_PRODUCTION.md, Campaign assembly).

The generator derives one disposition proposal per physics
configuration of the source campaign, with defaults in the established
evidence tiers, and submits them through the AI proposal subsystem
(``ai.services.propose_campaign_plan``). Evidence and comments are
code-filled facts; no model judgment is involved in this proposer.
"""
import logging

from swf_epicprod.analytics.completion import (
    campaign_completion, campaign_heads, snap_round,
)

_log = logging.getLogger(__name__)

PROPOSER = 'campaign-assembly'
#: How the batch of a row a person added starts (``propose_unlisted``).
HAND_BATCH = 'added-'


def _round_2sig(value):
    """Round to two significant digits — 1% granularity is enough for a
    plan target; a delivered count must not become an 8-digit target."""
    if not value or value <= 0:
        return value
    from math import floor, log10
    magnitude = 10 ** max(floor(log10(value)) - 1, 0)
    return int(round(value / magnitude) * magnitude)


def inactive_configurations(labels, campaign=None):
    """Of ``labels``, the physics configurations whose identity is retired,
    invalid or superseded (PCS_PERMANENT_IDENTITIES.md), as a set: a plan
    asks for nothing new of them. With ``campaign``, only those with no
    edition in it, so work the campaign already holds is not among them."""
    from .models import PhysicsConfig

    found = PhysicsConfig.objects.filter(
        label__in=list(labels)).exclude(lifecycle='active')
    if campaign is not None:
        found = found.exclude(editions__campaign=campaign)
    return set(found.values_list('label', flat=True))


def _composed_in(campaign_name):
    """{label: evidence} of the configurations with an edition in the
    campaign that is neither a trial nor a record of past output."""
    from .models import Dataset

    return dict.fromkeys(
        Dataset.objects.filter(campaign__name=campaign_name,
                               physics_config__isnull=False)
        .exclude(metadata__has_key='trial')
        .exclude(prod_tasks__status='past_output')
        .values_list('physics_config__label', flat=True),
        f'composed in {campaign_name} via PCS')


def _added_by_hand(campaign_name):
    """The labels a person added to the campaign's plan and that still have
    an edition in it: their rows follow their task, not the source
    campaign's record."""
    from ai.models import Proposal

    return set(Proposal.objects.filter(
        action='campaign_plan', counterpart_key=campaign_name,
        batch_id__startswith=HAND_BATCH).values_list('subject_key', flat=True)
        ) & set(_composed_in(campaign_name))


def _task_numbers(task):
    """The ``(target, priority)`` a task would run at, by the rules its
    submission reads (``services.prodtask_readiness_problems``), None for
    one that nothing sets."""
    from swf_epicprod.analytics.completion import dataset_pc_target

    from .commands import prodtask_priority_level

    found = dataset_pc_target(task.dataset)
    target = found[0] if found else task.request.nevents if task.request_id else None
    return target or None, prodtask_priority_level(task)[0]


def _added_items(campaign, facts):
    """An include per configuration of ``facts`` ({label: evidence}), at
    the numbers of its newest task in the campaign (``_task_numbers``).
    Either is left open where nothing sets it: the approval gate holds the
    row until both are set."""
    from .models import ProdTask
    from .plan_stages import campaign_task_states

    newest = {label: state['pk'] for label, state in
              (campaign_task_states(campaign) if facts else {}).items()
              if label in facts}
    tasks = ProdTask.objects.select_related(
        'dataset__physics_config', 'campaign', 'request').in_bulk(newest.values())
    items = []
    for label in sorted(facts, key=lambda label: (len(label), label)):
        task = tasks.get(newest.get(label))
        target, priority = _task_numbers(task) if task else (None, None)
        items.append({
            'pc': label,
            'disposition': 'include',
            'target_events': target,
            'priority': priority,
            'evidence': facts[label],
            'comment': f'include: {facts[label]}',
        })
    return items


def open_on_decided(campaign_name):
    """This generator's open proposals on rows of the campaign's plan that
    hold a decision, which the plan page shows in place of the decision.
    Not among them: a proposal somebody else made, and a row a person put
    back to decide."""
    from ai.models import Proposal

    from .services import campaign_plan_get

    return Proposal.objects.filter(
        action='campaign_plan', counterpart_key=campaign_name,
        proposer=PROPOSER, status='proposed', undone_at__isnull=True,
        subject_key__in=list(campaign_plan_get(campaign_name)))


def withdraw_from_decided(campaign_name, *, created_by=''):
    """Withdraw the proposals of ``open_on_decided``, so that the decisions
    under them show again. Returns the labels of their rows."""
    from ai.models import Proposal
    from django.db import transaction
    from django.utils import timezone
    from monitor_app.epicprod_logging import log_epicprod_action

    with transaction.atomic():
        held = dict(open_on_decided(campaign_name).select_for_update()
                    .order_by('pk').values_list('pk', 'subject_key'))
        Proposal.objects.filter(pk__in=held).update(
            status='withdrawn', decided_at=timezone.now())
    labels = sorted(held.values())
    if labels:
        log_epicprod_action(
            'web', 'proposal_expired', username=created_by,
            sublevel='normal', live_default=True,
            subject_type='campaign', subject_key=campaign_name,
            message=(f'campaign plan {campaign_name}: {len(labels)} open '
                     f'proposal(s) on decided rows withdrawn'),
            withdrawn=len(labels), pcs=labels, kind='campaign_plan')
    return labels


def _added_pc_items(target_campaign, covered, rows):
    """Configurations added via PCS beyond the source walk: an edition
    composed in the target campaign, or a configuration created after
    the target campaign row appeared. A row somebody has decided or
    denied (``rows``, ``services.campaign_plan_rows``) is left as it is,
    and one still to decide follows its task's numbers. One that is no
    longer active is not proposed."""
    from .models import Campaign, PhysicsConfig

    campaign = Campaign.objects.filter(name=target_campaign).first()
    seen = _composed_in(target_campaign)
    if campaign is not None:
        for pc in PhysicsConfig.objects.filter(
                created_at__gte=campaign.created_at):
            seen.setdefault(
                pc.label,
                f'added in PCS {pc.created_at.date().isoformat()}')
    settled = {label for label, state in rows.items() if state != 'proposed'}
    left_out = set(covered) | settled | inactive_configurations(seen)
    return _added_items(campaign, {label: fact for label, fact in seen.items()
                                   if label not in left_out})


def plan_takes_no_rows(campaign):
    """Why no row can be added to the campaign's plan by hand, '' when one
    can. In a campaign that was not planned row by row, a first row would
    hold back everything else it carries (``instancing._plan_governs``)."""
    from .services import campaign_plan_get, campaign_plan_rows

    if campaign.lifecycle not in ('current', 'future'):
        return f'{campaign.name} is over, so its plan takes no more rows'
    # Under way, only decided rows make a plan; before that, proposals do.
    if not (campaign_plan_get(campaign.name)
            or campaign.lifecycle == 'future' and campaign_plan_rows(campaign.name)):
        return f'{campaign.name} is not planned row by row, so it has no plan to add to'
    return ''


def unlisted_configurations(campaign):
    """{label: evidence} of the configurations made in ``campaign`` that
    have no row on its plan, which the plan page offers to add."""
    from .services import campaign_plan_rows

    if plan_takes_no_rows(campaign):
        return {}
    made = _composed_in(campaign.name)
    left_out = set(campaign_plan_rows(campaign.name)) | inactive_configurations(made)
    return {label: made[label] for label in sorted(
        set(made) - left_out, key=lambda label: (len(label), label))}


def propose_unlisted(campaign, labels, *, created_by=''):
    """Put the named configurations on the campaign's plan now, as the
    rows to decide that the nightly generator would propose. Two people
    adding at once take turns. Returns ``{'added': [label], 'left':
    [{'pc', 'why'}]}``."""
    from ai.services import propose_campaign_plan
    from django.db import transaction
    from django.utils import timezone

    from .models import Campaign, PhysicsConfig
    from .services import ServiceError

    added = []
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign.pk)
        closed = plan_takes_no_rows(campaign)
        if closed:
            raise ServiceError(closed)
        offered = unlisted_configurations(campaign)
        items = _added_items(campaign, {
            label: offered[label] for label in labels if label in offered})
        if items:
            day = timezone.localdate().isoformat()
            added = propose_campaign_plan(
                campaign.name, items, proposer=PROPOSER, rule=True, created_by=created_by,
                batch_id=f'{HAND_BATCH}{campaign.name}-{created_by}-{day}')['proposed']
    known = set(PhysicsConfig.objects.filter(label__in=labels)
                .values_list('label', flat=True))
    made, ended = _composed_in(campaign.name), inactive_configurations(labels)

    def why(label):
        return ('there is no such configuration' if label not in known
                else f'it has no edition in {campaign.name}' if label not in made
                else 'it is retired, invalid or superseded' if label in ended
                else 'it is on the plan already')
    return {'added': added, 'left': [{'pc': label, 'why': why(label)}
                                     for label in labels if label not in added]}


def build_assembly_items(source_campaign, target_campaign=None):
    """One proposal item per source-campaign physics configuration,
    plus configurations added via PCS for the target campaign
    (``_added_pc_items``).

    Defaults, in precedence:

    - a decided ``final`` propagation anywhere in the configuration's
      editions -> ``retire``;
    - a decided ``hold`` -> ``defer``;
    - an anchoring request with an event count -> ``include``
      at the requested count;
    - delivered events on record -> ``include`` at the recorded
      target, else the delivered count snapped to a round sample size;
    - otherwise -> ``include`` with the target left open.

    Priority comes from the completion record (the best request
    priority), or from the requests where one was asked for again since:
    the next campaign is proposed as they ask now. Returns {'items': [...], 'skipped': {...}} — a
    configuration the completion record does not cover is skipped and
    counted, never guessed at, and so is one that is no longer active
    (``not_active``) or that the target campaign's plan holds a decision
    for (``decided``, of the source campaign's configurations): what a
    person decided stands, whatever the defaults would be.
    """
    from .request_steps import asked_again
    from .services import campaign_plan_rows, pc_request_projection

    block = campaign_completion(source_campaign)
    if not block.get('available'):
        raise RuntimeError(
            f'no completion record for {source_campaign}: '
            f'{block.get("reason")}')

    heads = campaign_heads(source_campaign)
    projection = pc_request_projection(heads, now=True)
    requested, asked_priority = {}, {}
    for head in heads:
        if not head.physics_config_id:
            continue
        label = head.physics_config.label
        values = [r.nevents for r in projection.get(head.composed_name, ())
                  if r.nevents]
        if values:
            requested[label] = max(requested.get(label, 0), max(values))
        if any(asked_again(r) for r in projection.get(head.composed_name, ())):
            levels = [r.priority for r in projection[head.composed_name]
                      if r.priority is not None and r.priority >= 0]
            asked_priority[label] = min(levels, default=None)
    decided = {}
    for head in heads:
        if head.physics_config_id and head.propagation != 'continue':
            decided.setdefault(head.physics_config.label,
                               set()).add(head.propagation)

    items = []
    skipped = {'no_basis': 0, 'not_active': 0, 'decided': 0}
    inactive = inactive_configurations(
        row['pc'] for row in block['configurations'])
    by_hand = _added_by_hand(target_campaign) if target_campaign else set()
    plan_rows = campaign_plan_rows(target_campaign) if target_campaign else {}
    for row in block['configurations']:
        pc = row['pc']
        if plan_rows.get(pc) == 'decided':
            skipped['decided'] += 1
            continue
        if pc in by_hand:
            continue  # its row follows its task (_added_pc_items)
        if pc in inactive:
            skipped['not_active'] += 1
            continue
        delivered = int(row.get('delivered_events') or 0)
        target = row.get('target')
        req = requested.get(pc)
        states = decided.get(pc, set())
        facts = (f"{source_campaign}: {row.get('status') or 'no record'}, "
                 f"delivered {delivered:,}"
                 + (f" of target {target:,}" if target else '')
                 + (f"; requested {req:,}" if req else ''))
        if 'final' in states:
            disposition, plan_target = 'retire', None
            facts += '; decided final'
        elif 'hold' in states:
            disposition, plan_target = 'defer', None
            facts += '; decided hold'
        elif req:
            disposition, plan_target = 'include', req
        elif delivered > 0:
            plan_target = (target or snap_round(delivered)
                           or _round_2sig(delivered))
            disposition = 'include'
        else:
            # Not started is not a reason to drop the work: carry the
            # recorded target forward, or leave the target open — the
            # approval gate holds an include row until target and
            # priority are filled.
            disposition, plan_target = 'include', target or None
        items.append({
            'pc': pc,
            'disposition': disposition,
            'target_events': plan_target,
            'priority': asked_priority.get(pc, row.get('priority')),
            'evidence': facts,
            'comment': f'{disposition}: {facts}',
        })
    if target_campaign:
        items.extend(_added_pc_items(
            target_campaign, {item['pc'] for item in items}, plan_rows))
    return {'items': items, 'skipped': skipped,
            'source_campaign': source_campaign}


def propose_campaign_assembly(source_campaign, target_campaign, *,
                              created_by='', batch_id=''):
    """Generate and submit the assembly proposal set for
    ``target_campaign`` from ``source_campaign``'s record, then withdraw
    what this generator has open on decided rows: last, so that a row
    somebody decides during the run is not left open. Returns the
    propose-service result plus the item summary."""
    from ai.services import propose_campaign_plan

    built = build_assembly_items(source_campaign, target_campaign)
    if built['items'] or not built['skipped']['decided']:
        result = propose_campaign_plan(
            target_campaign, built['items'],
            proposer=PROPOSER, batch_id=batch_id, created_by=created_by,
            rule=True)
    else:
        # Every row is decided. The service refuses an empty set, as it
        # should where the record itself is empty.
        result = {'proposed': [], 'noop': [], 'denied': [], 'invalid': [],
                  'campaign': target_campaign}
    result['built'] = len(built['items'])
    result['withdrawn'] = withdraw_from_decided(
        target_campaign, created_by=created_by)
    result['source_campaign'] = source_campaign
    return result
