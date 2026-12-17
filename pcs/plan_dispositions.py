"""What instancing does with one physics configuration, from the two
records that speak for it (CONTINUOUS_PRODUCTION.md, Campaign assembly;
CAMPAIGN_CONTINUUM.md, Instancing).

- The target campaign's plan: the applied row of the configuration,
  ``include``, ``defer`` or ``retire``, with a target and a priority when
  included. It is the decision for that campaign.
- The editions' propagation states: ``hold`` or ``final`` set on any
  edition of the configuration (``continue`` is the default and says
  nothing).

An applied plan row decides; a configuration the plan has no applied row
for is decided by its editions, as before the plan existed. Pure: no
database, no Django.
"""

# The instancing class a plan disposition that produces nothing lands in.
PLAN_CLASS = {'retire': 'final', 'defer': 'hold'}


def instancing_disposition(edition_states, plan_entries):
    """``(cls, detail)`` for one configuration.

    ``edition_states`` is the set of decided propagation states across
    the configuration's editions, ``continue`` left out.
    ``plan_entries`` is the target campaign's applied plan entries for
    the configuration (normally one, none when the plan has no applied
    row for it).

    ``cls`` is ``continue``, ``hold``, ``final`` or ``conflict``.
    ``detail`` carries ``by_plan`` (the plan decided), ``entry`` (the
    include entry whose target and priority the new edition takes) and,
    for a conflict, ``dispositions`` (what disagrees, plan values
    prefixed ``plan``).

    - plan ``retire`` -> ``final`` and plan ``defer`` -> ``hold``,
      whatever the editions say: nothing is produced either way, and the
      plan is the campaign's own decision;
    - plan ``include`` -> ``continue``, unless an edition says ``hold``
      or ``final``: an include against a decided end is a conflict for a
      person, not a silent revival;
    - plan entries that disagree with each other, or a disposition
      that is none of the three -> ``conflict``;
    - no plan entry -> the editions decide: one state stands, two
      conflict, none continues.
    """
    states = set(edition_states or ()) - {'continue'}
    entries = [e for e in (plan_entries or ()) if e and e.get('disposition')]
    plan = sorted({e['disposition'] for e in entries})
    if len(plan) > 1:
        return 'conflict', {'by_plan': True, 'dispositions':
                            [f'plan {d}' for d in plan] + sorted(states)}
    if plan:
        disposition = plan[0]
        if disposition in PLAN_CLASS:
            return PLAN_CLASS[disposition], {'by_plan': True}
        if disposition != 'include':
            return 'conflict', {'by_plan': True, 'dispositions':
                                [f'plan {disposition}'] + sorted(states)}
        if states:
            return 'conflict', {'by_plan': True, 'dispositions':
                                [f'plan {disposition}'] + sorted(states)}
        anchors = {(e.get('target_events'), e.get('priority')) for e in entries}
        if len(anchors) > 1:
            return 'conflict', {'by_plan': True, 'dispositions':
                                ['plan include with differing target or priority']}
        return 'continue', {'by_plan': True, 'entry': entries[0]}
    if len(states) > 1:
        return 'conflict', {'by_plan': False, 'dispositions': sorted(states)}
    if states:
        return next(iter(states)), {'by_plan': False}
    return 'continue', {'by_plan': False}
