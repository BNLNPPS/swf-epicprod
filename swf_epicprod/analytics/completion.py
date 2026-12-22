"""Campaign completion: derived expected-events targets and the
completion estimate (CAMPAIGN_DELIVERY.md, Completion).

Two halves share one reading of the record:

- ``derive_expected_events(campaign)`` proposes a target for every
  physics configuration (PC) in the campaign that has none, from the
  evidence the record already holds, in rule precedence. The proposals
  are written through ``pcs.services.dataset_expected_events_set`` with
  source ``derived`` by ``scripts/derive_expected_events.py``; nothing
  here writes.
- ``campaign_completion(campaign)`` reads the recorded targets (every
  source) against delivered events from the daily delivery record and
  states the campaign's completion: per PC, PC-weighted, events-weighted,
  by physics category and by request priority, with the coverage of
  the denominator stated alongside — and the one-line summary.

Delivered events come from the newest ``delivery-daily-v1`` snap
(analytics/delivery_daily.py); event sums are floors where files are
unmeasured, and the block carries the unmeasured count.
"""

import collections
import logging

logger = logging.getLogger(__name__)

ROUND_LADDER = (10_000_000, 5_000_000, 4_000_000, 2_000_000, 1_000_000,
                500_000, 400_000, 200_000, 100_000)
ROUND_TOLERANCE = 0.03
COMPLETE_FRACTION = 0.97
IN_FLIGHT_STATES = {'running', 'paused', 'ready', 'scouting', 'assigning',
                    'registered', 'defined', 'pending', 'submitting',
                    'throttled', 'prepared'}
# A recorded target above this is not a sample size the campaign can
# mean; the derivation script clears such rows with a comment.
IMPLAUSIBLE_TARGET = 1_000_000_000


def snap_round(value):
    """The round sample size ``value`` closes on within the tolerance,
    else None."""
    if not value:
        return None
    for step in ROUND_LADDER:
        if (1 - ROUND_TOLERANCE) * step <= value <= (1 + ROUND_TOLERANCE) * step:
            return step
    return None


def daily_leaves():
    """{campaign: {pc label: leaf}} from the newest daily delivery snap,
    plus the snap time; empty when no snap exists."""
    from snapper_ai.models import SystemSnap

    snap = (SystemSnap.objects
            .filter(scope='epicprod', capture_policy='delivery-daily-v1')
            .order_by('-snap_time').first())
    if snap is None:
        return {}, None
    data = (((snap.state or {}).get('components') or {})
            .get('delivery') or {}).get('data') or {}
    return ({name: (block.get('leaves') or {})
             for name, block in (data.get('campaigns') or {}).items()},
            snap.snap_time)


def first_delivery_day(campaign_name):
    """The Eastern-Time day of the campaign's first recorded arrivals in
    the daily delivery record, else None."""
    from zoneinfo import ZoneInfo

    from snapper_ai.models import SystemSnap

    snaps = (SystemSnap.objects
             .filter(scope='epicprod', capture_policy='delivery-daily-v1')
             .order_by('snap_time')
             .only('snap_time', 'state'))
    for snap in snaps.iterator():
        block = ((((snap.state or {}).get('components') or {})
                  .get('delivery') or {}).get('data') or {})
        totals = ((block.get('campaigns') or {}).get(campaign_name) or {}
                  ).get('totals') or {}
        if totals.get('arrived_files') or totals.get('cum_files'):
            return snap.snap_time.astimezone(
                ZoneInfo('America/New_York')).date()
    return None


def campaign_heads(campaign_name):
    """Head rows of the campaign's editions, ordered as every target
    reader orders them (composed name, block, pk)."""
    from pcs.models import Dataset

    return list(Dataset.objects.filter(campaign__name=campaign_name)
                .select_related('physics_config',
                                'physics_config__physics_tag__category')
                .order_by('composed_name', 'block_num', 'pk')
                .distinct('composed_name'))


# The denominator's provenance chain (Metrics): a better-sourced target
# on any edition outranks a weaker one on an earlier edition.
TARGET_SOURCE_RANK = {'included': 0, 'requested': 1, 'derived': 2}


def target_rank(expected, source):
    """A head's place in the denominator rule: 0 for an included target,
    1 requested, 2 derived, 3 any other source; None without a target.
    Lower stands."""
    if expected is None:
        return None
    return TARGET_SOURCE_RANK.get(source or '', len(TARGET_SOURCE_RANK))


def representative_rows(rows):
    """pc label -> the row that stands for the configuration on the
    campaign plan, over rows in edition-head order. A production edition
    stands over an EVGEN-stage record (s0.r0) and a current one over a
    withdrawn one; among the rest the edition whose target the
    denominator reads (pc_targets: included over requested over derived,
    then the first), else the first; among editions alike so far, one
    whose generator version is recorded stands over one carrying the
    unrecorded sentinel. An EVGEN-stage or withdrawn head can still hold the denominator's target; the plan's target cell reads
    and writes that head (``pc_target_heads``), whichever row stands.
    (14 December 2026: the plan
    took the first targeted head, so 126 single-particle configurations
    showed their 26.07.1 edition, a derived target and an unrecorded
    generator, over the included 26.07.3 edition that sets their
    completion. 15 December 2026: pc6412-6414, BeAGLE 3.1 eHe3 with no
    target on any edition, showed their unrecorded 26.07.1 edition, first
    by name, and a blank generator.) Each row is a mapping with
    ``pc_label``, ``evgen_stage``, ``withdrawn``, ``expected_events``,
    ``expected_source`` and optionally ``evgen_unrecorded``; rows without
    a label are left out."""
    none = len(TARGET_SOURCE_RANK) + 1
    best = {}
    for index, row in enumerate(rows):
        label = row.get('pc_label')
        if not label:
            continue
        rank = target_rank(row.get('expected_events'),
                           row.get('expected_source'))
        key = (bool(row.get('evgen_stage')), bool(row.get('withdrawn')),
               none if rank is None else rank,
               bool(row.get('evgen_unrecorded')), index)
        if label not in best or key < best[label][0]:
            best[label] = (key, row)
    return {label: row for label, (_key, row) in best.items()}


def pc_requested_events(rows):
    """pc label -> the largest requested size over a configuration's
    edition rows. Each row is a mapping with ``pc_label`` and
    ``requested_events``; rows without a label or a size are left out.
    A request's size belongs to the configuration, so the plan's one row
    per configuration reads it whichever edition stands for it."""
    requested = {}
    for row in rows:
        label = row.get('pc_label')
        size = row.get('requested_events')
        if label and size is not None:
            requested[label] = max(requested.get(label, size), size)
    return requested


def release_key(edition):
    """A release name as a sortable tuple: '26.07.3' -> (26, 7, 3); a
    name that is not all numbers sorts first."""
    parts = str(edition or '').split('.')
    return tuple(int(p) for p in parts) if all(p.isdigit() for p in parts) else ()


def newest_releases(rows):
    """pc label -> the highest release among a configuration's production
    edition rows that are not withdrawn: a later patch supersedes an
    earlier one (26.07.3 over 26.07.1). Each row is a mapping with
    ``pc_label``, ``edition``, ``evgen_stage`` and ``withdrawn``."""
    newest = {}
    for row in rows:
        label = row.get('pc_label')
        if not label or row.get('evgen_stage') or row.get('withdrawn'):
            continue
        edition = row.get('edition')
        if label not in newest or release_key(edition) > release_key(newest[label]):
            newest[label] = edition
    return newest


def newest_edition_columns(newest, comp):
    """The plan row's Delivered and Completion columns with the newest
    release as the headline: its delivered events and its share of the
    target, and beneath them every edition's line, the newest included
    at zero when it has delivered nothing yet. ``comp`` is the
    configuration's completion entry (``delivered_editions``,
    ``target``, ``delivered_events``). Returns None when there is no
    delivery record or no newest release, so the caller keeps the
    configuration totals."""
    if not newest or comp.get('delivered_events') is None:
        return None
    editions = list(comp.get('delivered_editions') or [])
    if not any(e['edition'] == newest for e in editions):
        editions.append({'edition': newest, 'events': 0, 'files': 0,
                         'withdrawn': False})
    editions.sort(key=lambda e: release_key(e['edition']))
    events = next(e['events'] for e in editions if e['edition'] == newest)
    target = comp.get('target')

    def pct(n):
        return round(100 * min(n / target, 1.0)) if target else None

    split = editions if len(editions) > 1 else []
    return {
        'delivered_events': events,
        'delivered_split': split,
        'completion_pct': pct(events),
        'completion_sort': pct(events),
        'completion_split': ([{'edition': e['edition'],
                               'withdrawn': e.get('withdrawn'),
                               'pct': pct(e['events'])} for e in split]
                             if target else []),
        'headline_edition': newest,
    }


def pc_target_heads(heads):
    """pc label -> the edition head whose target the denominator reads:
    the best-sourced target among a PC's edition heads, included over
    requested over derived over any other source, and among equals the
    first edition head carrying one. A PC with targetless editions beside
    a targeted one keeps the targeted head; a PC with no target has no
    entry. (23 October 2026: pc6498's 26.07.0 edition carried a derived
    500,000 and, first by edition order, hid the included 5,000,000 on
    its 26.07.1 edition.)"""
    per = {}
    rank = {}
    for head in heads:
        if not head.physics_config_id:
            continue
        r = target_rank(head.expected_events, head.expected_events_source)
        if r is None:
            continue
        label = head.physics_config.label
        if label in per and rank[label] <= r:
            continue
        per[label] = head
        rank[label] = r
    return per


def pc_targets(heads):
    """pc label -> (expected, source), read from ``pc_target_heads``.
    Every reader of the denominator uses this rule."""
    return {label: (head.expected_events, head.expected_events_source or '')
            for label, head in pc_target_heads(heads).items()}


def dataset_pc_target(dataset):
    """(expected, source) for a dataset's PC in its campaign by the
    pc_targets rule, or None: a configuration continued on a new edition
    reads the target recorded on an earlier one."""
    from pcs.models import Dataset

    if not (dataset.physics_config_id and dataset.campaign_id):
        return None
    heads = (Dataset.objects
             .filter(campaign_id=dataset.campaign_id,
                     physics_config_id=dataset.physics_config_id)
             .select_related('physics_config')
             .order_by('composed_name', 'block_num', 'pk')
             .distinct('composed_name'))
    return pc_targets(heads).get(dataset.physics_config.label)


def _pc_panda(campaign_name):
    """pc label -> {files, jobs, states} from the cached progress
    snapshot: output files delivered and PanDA jobs submitted, summed
    over the PC's tasks, with the task states seen."""
    from pcs.models import Campaign, ProdTask
    from pcs.services import (campaign_withdrawn_editions,
                              load_campaign_progress_snapshot)

    campaign = Campaign.objects.get(name=campaign_name)
    withdrawn = campaign_withdrawn_editions(campaign_name)
    rows = (load_campaign_progress_snapshot(campaign) or {}).get('rows') or {}
    per = collections.defaultdict(
        lambda: {'files': 0, 'jobs': 0, 'states': set()})
    tasks = (ProdTask.objects.filter(campaign=campaign)
             .exclude(status='past_output')
             .select_related('dataset__physics_config'))
    for task in tasks:
        if not task.dataset.physics_config_id:
            continue
        if task.dataset.detector_version in withdrawn:
            continue
        row = rows.get(str(task.pk)) or {}
        for output in row.get('outputs') or []:
            processing = output.get('processing') or {}
            if not processing.get('status'):
                continue
            slot = per[task.dataset.physics_config.label]
            slot['states'].add(str(processing['status']))
            try:
                slot['jobs'] += int(processing.get('total_jobs')
                                    or output.get('expected_jobs') or 0)
                slot['files'] += int(output.get('file_count') or 0)
            except (TypeError, ValueError):
                continue
    return per


def _prior_campaigns(campaign_name, leaves):
    """Earlier campaign families present in the daily record, newest
    first — the prior-campaign rule's evidence order."""
    def key(name):
        return tuple(int(p) if p.isdigit() else p for p in name.split('.'))
    return sorted((n for n in leaves if n != campaign_name
                   and key(n) < key(campaign_name)), key=key, reverse=True)


def derive_expected_events(campaign_name):
    """Proposed derived targets for the campaign's PCs without one.

    Returns ``{'proposals': [...], 'implausible': [...], 'skipped': {...}}``.
    Each proposal: pc, name (the edition head the target is written
    on — the campaign-versioned edition when one exists), value, rule,
    evidence (the comment text). Rules, in precedence:

    R1 round closure — delivered events close on a round sample size
       and no task is in flight: the round number.
    R2 prior campaign — the same PC's delivered events in the newest
       earlier campaign in the record, snapped to a round size.

    A PC matching no rule is left without a target; the completion
    estimate reports it as uncovered. PanDA job counts are not a
    basis: a task's job total includes every retry, so a task that
    delivered one file from thousands of attempts would derive a
    target thousands of times its sample size.
    """
    leaves, _snap_time = daily_leaves()
    mine = leaves.get(campaign_name) or {}
    priors = _prior_campaigns(campaign_name, leaves)
    heads = campaign_heads(campaign_name)
    targets = pc_targets(heads)
    panda = _pc_panda(campaign_name)

    by_pc = collections.defaultdict(list)
    for head in heads:
        if head.physics_config_id:
            by_pc[head.physics_config.label].append(head)

    def write_head(pc_heads):
        for head in pc_heads:
            if head.detector_version.startswith(campaign_name):
                return head
        return pc_heads[0]

    proposals = []
    implausible = []
    skipped = collections.Counter()
    for pc, pc_heads in sorted(by_pc.items()):
        target = targets.get(pc)
        if target is not None:
            if target[0] >= IMPLAUSIBLE_TARGET:
                for head in pc_heads:
                    if head.expected_events is not None:
                        implausible.append({
                            'pc': pc, 'name': head.composed_name,
                            'value': head.expected_events,
                            'source': head.expected_events_source})
            else:
                skipped['already targeted'] += 1
            continue
        leaf = mine.get(pc) or {}
        delivered = int(leaf.get('events') or 0)
        files = int(leaf.get('cum_files') or 0)
        pj = panda.get(pc)
        in_flight = bool(pj and (pj['states'] & IN_FLIGHT_STATES))
        head = write_head(pc_heads)
        value = rule = evidence = None
        closure = snap_round(delivered)
        if delivered and closure and not in_flight:
            value, rule = closure, 'R1'
            evidence = (f'derived R1 round closure: delivered {delivered:,} '
                        f'events close on {closure:,}, no task in flight')
        else:
            for prior in priors:
                prior_events = int((leaves[prior].get(pc) or {})
                                   .get('events') or 0)
                if prior_events:
                    value = snap_round(prior_events) or prior_events
                    rule = 'R2'
                    evidence = (f'derived R2 prior campaign: {prior} '
                                f'delivered {prior_events:,} events'
                                + (f', snapped to {value:,}'
                                   if value != prior_events else ''))
                    break
        if value is None:
            if not delivered and not files:
                skipped['not started, no evidence'] += 1
            else:
                skipped['delivering, no rule applies'] += 1
            continue
        proposals.append({'pc': pc, 'name': head.composed_name,
                          'value': value, 'rule': rule,
                          'evidence': evidence, 'delivered': delivered})
    return {'proposals': proposals, 'implausible': implausible,
            'skipped': dict(skipped)}


def _pc_priorities(heads):
    """pc label -> best (lowest number) request priority among the
    requests anchored to the PC, else None."""
    from pcs.services import pc_request_projection

    projection = pc_request_projection(heads)
    per = {}
    for head in heads:
        if not head.physics_config_id:
            continue
        for request in projection.get(head.composed_name, ()):
            if request.priority is None or request.priority < 0:
                continue
            label = head.physics_config.label
            per[label] = min(per.get(label, request.priority),
                             request.priority)
    return per


def campaign_completion(campaign_name):
    """The completion estimate block for one campaign; see module doc."""
    leaves, snap_time = daily_leaves()
    mine = leaves.get(campaign_name) or {}
    heads = campaign_heads(campaign_name)
    if not heads:
        return {'available': False,
                'reason': f'no editions recorded for campaign {campaign_name}'}
    if snap_time is None:
        return {'available': False,
                'reason': 'no daily delivery record; the nightly '
                          'delivery_daily_rebuild step builds it'}
    targets = pc_targets(heads)
    panda = _pc_panda(campaign_name)
    priorities = _pc_priorities(heads)

    category_of = {}
    for head in heads:
        if head.physics_config_id:
            tag = head.physics_config.physics_tag
            category_of.setdefault(
                head.physics_config.label,
                tag.category.name if tag and tag.category_id else 'Uncategorized')

    # A withdrawn edition's outputs are test-only and leave the counts
    # (pcs.services.campaign_withdrawn_editions); the daily record keeps
    # every edition's share, so the reading applies the mark.
    from pcs.services import campaign_withdrawn_editions
    withdrawn = campaign_withdrawn_editions(campaign_name)

    pcs = []
    for pc in sorted(category_of):
        leaf = mine.get(pc) or {}
        editions = leaf.get('editions') or {}
        delivered_editions = [
            {'edition': ed, 'events': int(sub.get('events') or 0),
             'files': int(sub.get('files') or 0),
             'withdrawn': ed in withdrawn}
            for ed, sub in sorted(editions.items())
            if int(sub.get('events') or 0) or int(sub.get('files') or 0)]
        if editions:
            delivered = sum(e['events'] for e in delivered_editions
                            if not e['withdrawn'])
            files = sum(e['files'] for e in delivered_editions
                        if not e['withdrawn'])
        else:
            # A record built before the split carried only the totals.
            delivered = int(leaf.get('events') or 0)
            files = int(leaf.get('cum_files') or 0)
        target = targets.get(pc)
        pj = panda.get(pc)
        in_flight = bool(pj and (pj['states'] & IN_FLIGHT_STATES))
        if target is not None and target[0] > 0:
            fraction = min(delivered / target[0], 1.0)
            basis = target[1] or 'target'
        elif not delivered and not files and not in_flight:
            fraction, basis = 0.0, 'not started'
        else:
            fraction, basis = None, 'no target'
        if basis in ('not started', 'no target'):
            status = basis
        elif fraction >= COMPLETE_FRACTION:
            status = 'complete'
        else:
            status = 'below target'
        pcs.append({
            'pc': pc, 'category': category_of[pc],
            'priority': priorities.get(pc),
            'delivered_events': delivered, 'files': files,
            'delivered_editions': delivered_editions,
            'bytes': int(leaf.get('cum_bytes') or 0),
            'unmeasured_files': int(leaf.get('unmeasured_files') or 0),
            'target': target[0] if target else None,
            'target_source': target[1] if target else '',
            'basis': basis, 'completion': fraction, 'status': status,
            'in_flight': in_flight,
        })

    def rollup(rows):
        covered = [r for r in rows if r['completion'] is not None]
        targeted = [r for r in rows if r['target']]
        den = sum(r['target'] for r in targeted)
        num = sum(min(r['delivered_events'], r['target']) for r in targeted)
        return {
            'configurations': len(rows),
            'covered': len(covered),
            'targeted': len(targeted),
            'complete': sum(1 for r in covered
                            if r['completion'] >= COMPLETE_FRACTION),
            'not_started': sum(1 for r in rows if r['basis'] == 'not started'),
            'no_target': sum(1 for r in rows if r['basis'] == 'no target'),
            'in_flight': sum(1 for r in rows if r['in_flight']),
            'fraction_pc': (round(sum(r['completion'] for r in covered)
                                  / len(covered), 4) if covered else None),
            'fraction_events': round(num / den, 4) if den else None,
            'target_events': den,
            'delivered_events': sum(r['delivered_events'] for r in rows),
            'files': sum(r['files'] for r in rows),
            'bytes': sum(r['bytes'] for r in rows),
            'unmeasured_files': sum(r['unmeasured_files'] for r in rows),
        }

    overall = rollup(pcs)
    since = first_delivery_day(campaign_name)
    overall['delivered_since'] = since.isoformat() if since else None
    by_source = collections.Counter(r['target_source'] for r in pcs
                                    if r['target'])
    by_category = {name: rollup([r for r in pcs if r['category'] == name])
                   for name in sorted({r['category'] for r in pcs})}
    by_priority = {}
    for level in sorted({r['priority'] for r in pcs
                         if r['priority'] is not None}):
        by_priority[str(level)] = rollup(
            [r for r in pcs if r['priority'] == level])
    unprioritized = [r for r in pcs if r['priority'] is None]
    if unprioritized:
        by_priority['none'] = rollup(unprioritized)

    return {
        'available': True,
        'campaign': campaign_name,
        'record_as_of': snap_time.isoformat(),
        'method': (
            'per configuration min(delivered events / target, 1); '
            'fraction_pc = mean over configurations with a target or '
            'not started (counted 0); fraction_events = sum of capped '
            'delivered over sum of targets; configurations delivering '
            'without a target are excluded and counted in no_target; '
            'delivered event sums are floors where files are unmeasured'),
        'overall': overall,
        'targets_by_source': dict(by_source),
        'by_category': by_category,
        'by_priority': by_priority,
        'line': completion_line(campaign_name, overall, by_source),
        'configurations': pcs,
    }


def _fmt_events(value):
    if value >= 1_000_000_000:
        return f'{value / 1e9:.2f}G'
    if value >= 1_000_000:
        return f'{value / 1e6:.0f}M'
    return f'{value:,}'


def delivered_summary(overall):
    """The delivered-totals summary, e.g.
    'Delivered since Jul 13: 501M events, 286 TB'."""
    tb = overall['bytes'] / 1e12
    since = overall.get('delivered_since')
    if since:
        import datetime as _dt
        day = _dt.date.fromisoformat(since)
        since_text = f'Delivered since {day:%b} {day.day}'
    else:
        since_text = 'Delivered'
    return (f'{since_text}: {_fmt_events(overall["delivered_events"])} '
            f'events, {tb:.0f} TB')


def panel_priority_row(label, rollup, param):
    """One completion-panel row from a rollup dict; ``param`` is the
    priority filter value its links carry ('' for the all row)."""
    targeted = rollup.get('targeted') or 0
    complete = rollup.get('complete') or 0
    fraction_pc = rollup.get('fraction_pc')
    fraction_events = rollup.get('fraction_events')
    return {
        'label': label,
        'param': param,
        'configurations': rollup.get('configurations') or 0,
        'complete': complete,
        'below_target': targeted - complete,
        'not_started': rollup.get('not_started') or 0,
        'no_target': rollup.get('no_target') or 0,
        'pct_configs': (round(100 * fraction_pc)
                        if fraction_pc is not None else None),
        'pct_events': (round(100 * fraction_events)
                       if fraction_events is not None else None),
    }


def panel_priority_rows(block):
    """Completion-panel rows: one per request priority, then the
    configurations with no prioritized request, then all."""
    by_priority = block.get('by_priority') or {}
    rows = [panel_priority_row(f'priority {key}', by_priority[key], key)
            for key in sorted(k for k in by_priority if k != 'none')]
    if 'none' in by_priority:
        rows.append(panel_priority_row('no priority', by_priority['none'],
                                       'none'))
    if rows:
        rows.append(panel_priority_row('all', block['overall'], ''))
    return rows


def completion_campaigns():
    """The campaigns the completion product covers, newest first: the
    current and producing ones, and the last one while the current
    campaign has a plan, which is drawn from it (CONTINUOUS_PRODUCTION.md,
    Campaign assembly)."""
    from pcs.models import Campaign
    from swf_epicprod.analytics.rollup import resolve_target_campaigns

    names = set(resolve_target_campaigns())
    current = Campaign.objects.filter(lifecycle='current').first()
    if current is not None and (current.data or {}).get('plan'):
        names.update(Campaign.objects.filter(lifecycle='last')
                     .values_list('name', flat=True))
    return sorted(names, reverse=True)


def completion_product_value():
    """Value of the campaign-completion cached product
    (``prod_hub_campaign_completion``): one entry per campaign of
    ``completion_campaigns`` — the delivered-totals summary, the panel's
    by-priority rows, and the per-configuration rows the campaign plan
    page joins in."""
    entries = []
    for name in completion_campaigns():
        block = campaign_completion(name)
        if not block.get('available'):
            logger.error('campaign completion unavailable for %s: %s',
                         name, block.get('reason'))
            entries.append({
                'campaign': name,
                'summary': (f'{name}: completion unavailable '
                            f'({block.get("reason")})'),
                'priority_rows': [], 'pcs': []})
            continue
        entries.append({
            'campaign': name,
            'summary': delivered_summary(block['overall']),
            'overall': block['overall'],
            'priority_rows': panel_priority_rows(block),
            'pcs': block['configurations']})
    return entries


def completion_line(campaign_name, overall, by_source):
    """The one-line campaign summary."""
    fraction = overall.get('fraction_pc')
    if fraction is None:
        head = f'{campaign_name}: completion not estimable (no targets)'
    else:
        sources = ' and '.join(
            f'{count} {label}' for label, count in (
                ('with campaign-included count',
                 by_source.get('included', 0)),
                ('with explicitly requested count',
                 by_source.get('requested', 0)),
                ('derived (guessed)', by_source.get('derived', 0)))
            if count)
        # The line breaks once, after the covered population, so the
        # basis and the totals read as two lines on a page.
        head = (f'{campaign_name}: ~{round(100 * fraction)}% complete, '
                f'the mean completion over {overall["covered"]} of the '
                f'campaign\'s {overall["configurations"]} physics '
                f'configurations: {overall["targeted"]} with an event '
                f'count target, {sources}, plus {overall["not_started"]} '
                f'not started;\n{overall["no_target"]} physics '
                f'configurations have delivered data but no event count '
                f'target, so their completion is unknown and they are '
                f'left out of the average')
    return (f'{head} · {overall["complete"]} physics configurations '
            f'complete · {delivered_summary(overall)}')
