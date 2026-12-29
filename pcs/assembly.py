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
    """{label: evidence} of the configurations an edition is composed of
    in the campaign."""
    from .models import PhysicsConfig

    return dict.fromkeys(
        PhysicsConfig.objects.filter(editions__campaign__name=campaign_name)
        .values_list('label', flat=True), f'composed in {campaign_name} via PCS')


def _without_row(campaign, labels):
    """Of ``labels``, sorted, those a row can be added for: no applied
    entry on the campaign's plan and no proposal pending or denied, and
    still active. So a row somebody decided is not proposed over."""
    from ai.models import Proposal

    from .services import campaign_plan_get

    if campaign is not None:
        labels = (set(labels) - set(campaign_plan_get(campaign.name))
                  - set(Proposal.objects.filter(
                      action='campaign_plan', counterpart_key=campaign.name,
                      status__in=('proposed', 'denied'))
                      .values_list('subject_key', flat=True)))
    return sorted(set(labels) - inactive_configurations(labels),
                  key=lambda label: (len(label), label))


def _added_items(campaign, facts):
    """An include per configuration of ``facts`` ({label: evidence}), at
    the target and priority its task in the campaign has. Either is left
    open where the task has none: the approval gate holds the row until
    both are set."""
    from .plan_stages import campaign_task_states

    states = campaign_task_states(campaign) if facts else {}
    return [{
        'pc': label,
        'disposition': 'include',
        'target_events': (states.get(label) or {}).get('target'),
        'priority': (states.get(label) or {}).get('priority'),
        'evidence': fact,
        'comment': f'include: {fact}',
    } for label, fact in facts.items()]


def _added_pc_items(target_campaign, covered):
    """Configurations added via PCS beyond the source walk: an edition
    composed in the target campaign, or a configuration created after
    the target campaign row appeared. Only those without a row yet
    (``_without_row``)."""
    from .models import Campaign, PhysicsConfig

    campaign = Campaign.objects.filter(name=target_campaign).first()
    seen = _composed_in(target_campaign)
    if campaign is not None:
        for pc in PhysicsConfig.objects.filter(
                created_at__gte=campaign.created_at):
            seen.setdefault(
                pc.label,
                f'added in PCS {pc.created_at.date().isoformat()}')
    return _added_items(campaign, {
        label: seen[label]
        for label in _without_row(campaign, set(seen) - set(covered))})


def takes_added_rows(campaign):
    """Whether rows can be added to the campaign's plan by hand: it is
    not over, and it is planned row by row. In a campaign that is not, a
    first row would hold back everything else it carries
    (``instancing._plan_governs``)."""
    from .instancing import _plan_governs
    from .services import campaign_plan_get

    return (campaign.lifecycle in ('current', 'future')
            and _plan_governs(campaign.name, campaign_plan_get(campaign.name)))


def unlisted_configurations(campaign):
    """The configurations with an edition in ``campaign`` and no row on
    its plan, which the plan page offers to add."""
    if not takes_added_rows(campaign):
        return []
    return _without_row(campaign, _composed_in(campaign.name))


def propose_unlisted(campaign, labels, *, created_by=''):
    """Put the named configurations on the campaign's plan now, as the
    rows to decide that the nightly generator would propose. Returns
    ``{'added': [label], 'left': [{'pc', 'why'}]}``."""
    from ai.services import propose_campaign_plan

    from .models import PhysicsConfig
    from .services import ServiceError

    if not takes_added_rows(campaign):
        raise ServiceError(f'{campaign.name} has no plan to add rows to')
    facts = _composed_in(campaign.name)
    known = set(PhysicsConfig.objects.filter(label__in=labels)
                .values_list('label', flat=True))
    ended = inactive_configurations(labels)
    items = _added_items(campaign, {
        label: facts[label]
        for label in _without_row(campaign, known & set(facts))})
    added = propose_campaign_plan(
        campaign.name, items, proposer=PROPOSER, created_by=created_by,
        rule=True)['proposed'] if items else []

    def why(label):
        return ('there is no such configuration' if label not in known
                else f'it has no edition in {campaign.name}' if label not in facts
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
    (``not_active``).
    """
    from .request_steps import asked_again
    from .services import pc_request_projection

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
    skipped = {'no_basis': 0, 'not_active': 0}
    inactive = inactive_configurations(
        row['pc'] for row in block['configurations'])
    for row in block['configurations']:
        pc = row['pc']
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
        items.extend(_added_pc_items(target_campaign,
                                     {item['pc'] for item in items}))
    return {'items': items, 'skipped': skipped,
            'source_campaign': source_campaign}


def propose_campaign_assembly(source_campaign, target_campaign, *,
                              created_by='', batch_id=''):
    """Generate and submit the assembly proposal set for
    ``target_campaign`` from ``source_campaign``'s record. Returns the
    propose-service result plus the item summary."""
    from ai.services import propose_campaign_plan

    built = build_assembly_items(source_campaign, target_campaign)
    result = propose_campaign_plan(
        target_campaign, built['items'],
        proposer=PROPOSER, batch_id=batch_id, created_by=created_by,
        rule=True)
    result['built'] = len(built['items'])
    result['source_campaign'] = source_campaign
    return result
