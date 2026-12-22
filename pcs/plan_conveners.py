"""PWG convener recommendations on a campaign's plan
(CONTINUOUS_PRODUCTION.md, Campaign assembly, Convener recommendations).

A convener tells the physics analysis coordinators (PAC) which of a
working group's physics configurations to keep in the campaign:
include, defer or retire, an optional size and a comment, one record per
working group on each plan row, decided or not. The recommendation
decides nothing; a PAC or operations applies the row. Rows whose groups
agree can be accepted in one act; rows where they differ are left to the
PAC, and a decided row whose groups have since recommended something else
is marked for the PAC.

Pure: the group vocabulary, entry validation and the per-row consensus,
with no database. ``services.campaign_plan_convener_set`` stores the
records in ``Campaign.data['convener_recommendations']``.
"""
from datetime import datetime

from .working_groups import PWG_SHEET_CODES

#: The working groups a convener speaks for, as the requestor labels
#: carried on physics configurations (the campaign sheet's codes) ->
#: the working group's name. TRACKING and the detector groups are not
#: working groups: a row that carries only those has no convener stage.
CONVENER_GROUPS = dict(PWG_SHEET_CODES)
CONVENER_GROUPS['EW_BSM'] = 'Beyond Standard Model and Electroweak (BSM & EW)'

CHOICES = ('include', 'defer', 'retire')

#: A convener's words for the choices: keeping a set is including it.
CHOICE_WORDS = {'include': 'keep', 'defer': 'defer', 'retire': 'retire'}

# Consensus states of one plan row, in filter order.
AGREE = 'agree'          # every group on the row recommended, the same choice
DIFFER = 'differ'        # the recommendations name different choices
PARTIAL = 'partial'      # some groups on the row have not recommended yet
WAITING = 'waiting'      # no group on the row has recommended
NO_CONVENER = 'none'     # the row carries no working group
CONSENSUS_ORDER = [AGREE, DIFFER, PARTIAL, WAITING, NO_CONVENER]
CONSENSUS_WORDS = {
    AGREE: 'conveners agree',
    DIFFER: 'conveners differ',
    PARTIAL: 'some groups not yet',
    WAITING: 'not yet recommended',
    NO_CONVENER: 'no convener',
}


def row_groups(requestors):
    """The working groups of a plan row: its requestor labels that name
    a working group, in label order, without repeats."""
    out = []
    for label in requestors or []:
        if label in CONVENER_GROUPS and label not in out:
            out.append(label)
    return out


def clean_entry(entry):
    """One recommendation as given: ``{pc, choice, target_events,
    comment}``. An empty choice clears the group's recommendation on the
    row. Returns ``(pc, record or None)``; raises ValueError naming what
    is wrong."""
    if not isinstance(entry, dict):
        raise ValueError('each entry must be an object')
    pc = str(entry.get('pc') or '').strip()
    if not pc:
        raise ValueError('each entry needs a pc label')
    choice = str(entry.get('choice') or '').strip().lower()
    if choice == 'keep':
        choice = 'include'
    if not choice:
        if (entry.get('target_events') not in (None, '')
                or str(entry.get('comment') or '').strip()):
            raise ValueError(f'{pc}: choose keep, defer or retire before '
                             'giving a size or a comment')
        return pc, None
    if choice not in CHOICES:
        raise ValueError(f'{pc}: choice must be keep (include), defer or '
                         f'retire; got {entry.get("choice")!r}')
    target = entry.get('target_events')
    if target in (None, ''):
        target = None
    else:
        try:
            target = int(target)
        except (TypeError, ValueError):
            raise ValueError(f'{pc}: size must be a whole number of '
                             f'events; got {target!r}')
        if target <= 0:
            raise ValueError(f'{pc}: size must be positive; got {target}')
    if choice != 'include' and target is not None:
        raise ValueError(f'{pc}: a size goes with keep only')
    comment = str(entry.get('comment') or '').strip()
    return pc, {'choice': choice, 'target_events': target,
                'comment': comment}


def save_message(campaign_name, group, records):
    """What one save recommended, in a sentence: ``records`` maps each
    changed row to its record, None where it was cleared. Up to four rows
    of a choice are named, more are counted."""
    def rows(labels):
        labels = sorted(labels, key=lambda pc: (len(pc), pc))
        return ', '.join(labels) if len(labels) <= 4 else f'{len(labels)} rows'

    parts = []
    for choice in CHOICES:
        labels = [pc for pc, r in records.items() if r and r['choice'] == choice]
        if labels:
            parts.append(f'{CHOICE_WORDS[choice]} for {rows(labels)}')
    said = f'recommends {", ".join(parts)}' if parts else ''
    cleared = [pc for pc, r in records.items() if not r]
    if cleared:
        said += ('; clears ' if said else 'clears ') + f'the recommendation on {rows(cleared)}'
    return f'Campaign plan {campaign_name}: {group} convener {said}'


def ownership_clashes(recs, cleaned, group, convener):
    """What in a save is not the convener's to change. ``recs`` is the
    campaign's {pc: {group: record}}, ``cleaned`` {pc: record or None}
    for ``group``. The convener role names no group, so a login speaks
    for one group on a row, and a group's record is changed or cleared
    only by the login that set it; this keeps one person from writing
    every group's record and making a row read as agreed. Returns
    readable clash strings, empty when the save is allowed."""
    clashes = []
    for pc, record in cleaned.items():
        row = recs.get(pc) or {}
        previous = row.get(group)
        if previous and previous.get('by') != convener:
            clashes.append(f'{pc} ({group} recommended by {previous.get("by")})')
            continue
        other = sorted(g for g, r in row.items()
                       if g != group and (r or {}).get('by') == convener)
        if other and record is not None:
            clashes.append(f'{pc} (you speak for {", ".join(other)} there)')
    return clashes


def since_decision(groups, recommendations, disposition, target_events,
                   decided_at):
    """The groups whose recommendation came after a row's decision and
    differs from it, in the row's group order: another choice, or, on a
    row that is included, another size. ``disposition`` is the decision
    in force, empty for a denied row, from which any recommendation
    differs; ``decided_at`` its time, None while the row is undecided."""
    if decided_at is None:
        return []
    out = []
    for group in groups:
        record = (recommendations or {}).get(group) or {}
        if record.get('choice') not in CHOICES or not record.get('at'):
            continue
        if datetime.fromisoformat(record['at']) <= decided_at:
            continue
        size = record.get('target_events')
        if record['choice'] != disposition or (
                size is not None and size != target_events):
            out.append(group)
    return out


def consensus(groups, recommendations):
    """Where the conveners of a plan row stand.

    ``groups`` are the row's working groups (``row_groups``);
    ``recommendations`` maps a group to its record. Returns ``{'state',
    'disposition', 'target_events', 'missing'}``: under AGREE the
    disposition to apply and, for include, the largest size any group
    asked for (one sample serves every group; None when none gave one).
    Recommendations from groups no longer on the row are ignored."""
    recs = {g: r for g, r in (recommendations or {}).items()
            if g in groups and r and r.get('choice') in CHOICES}
    missing = [g for g in groups if g not in recs]
    result = {'state': NO_CONVENER, 'disposition': '',
              'target_events': None, 'missing': missing}
    if not groups:
        return result
    if not recs:
        result['state'] = WAITING
        return result
    choices = {r['choice'] for r in recs.values()}
    if len(choices) > 1:
        result['state'] = DIFFER
        return result
    if missing:
        result['state'] = PARTIAL
        return result
    choice = choices.pop()
    result['state'] = AGREE
    result['disposition'] = choice
    if choice == 'include':
        sizes = [r['target_events'] for r in recs.values()
                 if r.get('target_events') is not None]
        result['target_events'] = max(sizes) if sizes else None
    return result
