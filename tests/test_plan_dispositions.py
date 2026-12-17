"""What instancing does with a configuration, from the target campaign's
plan row and the editions' propagation states.

Pure: pcs.plan_dispositions, no database.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from pcs.plan_dispositions import instancing_disposition  # noqa: E402


def entry(disposition, target=None, priority=None):
    return {'disposition': disposition, 'target_events': target,
            'priority': priority}


def test_no_plan_no_state_continues():
    assert instancing_disposition(set(), []) == ('continue', {'by_plan': False})


def test_no_plan_edition_state_stands():
    assert instancing_disposition({'final'}, [])[0] == 'final'
    assert instancing_disposition({'hold'}, None)[0] == 'hold'


def test_no_plan_editions_disagree():
    cls, detail = instancing_disposition({'hold', 'final'}, [])
    assert cls == 'conflict'
    assert detail['dispositions'] == ['final', 'hold']


def test_plan_retire_ends_a_continuing_configuration():
    """The applied retire decides even though no edition says final."""
    cls, detail = instancing_disposition(set(), [entry('retire')])
    assert (cls, detail['by_plan']) == ('final', True)


def test_plan_defer_holds_a_continuing_configuration():
    cls, detail = instancing_disposition({'continue'}, [entry('defer')])
    assert (cls, detail['by_plan']) == ('hold', True)


def test_plan_retire_stands_over_an_edition_hold():
    assert instancing_disposition({'hold'}, [entry('retire')])[0] == 'final'


def test_plan_include_carries_its_entry():
    row = entry('include', 1000000, 2)
    cls, detail = instancing_disposition(set(), [row])
    assert cls == 'continue'
    assert detail == {'by_plan': True, 'entry': row}


def test_plan_include_against_a_decided_end_is_a_conflict():
    cls, detail = instancing_disposition({'final'}, [entry('include', 10, 1)])
    assert cls == 'conflict'
    assert detail['dispositions'] == ['plan include', 'final']


def test_plan_entries_disagree():
    cls, detail = instancing_disposition(
        set(), [entry('include', 10, 1), entry('retire')])
    assert cls == 'conflict'
    assert detail['dispositions'] == ['plan include', 'plan retire']


def test_plan_includes_with_differing_targets_conflict():
    cls, _ = instancing_disposition(
        set(), [entry('include', 10, 1), entry('include', 20, 1)])
    assert cls == 'conflict'


def test_entry_without_a_disposition_is_no_entry():
    assert instancing_disposition({'final'}, [{}, None]) == (
        'final', {'by_plan': False})


def test_plan_include_against_a_hold_is_a_conflict():
    cls, detail = instancing_disposition({'hold'}, [entry('include', 10, 1)])
    assert cls == 'conflict'
    assert detail['dispositions'] == ['plan include', 'hold']


def test_plan_defer_stands_over_an_edition_final():
    assert instancing_disposition({'final'}, [entry('defer')])[0] == 'hold'


def test_plan_retire_stands_over_disagreeing_editions():
    assert instancing_disposition(
        {'hold', 'final'}, [entry('retire')])[0] == 'final'


def test_unknown_plan_disposition_is_a_conflict_not_an_include():
    cls, detail = instancing_disposition(set(), [entry('keep', 10, 1)])
    assert cls == 'conflict'
    assert detail['dispositions'] == ['plan keep']


def test_two_identical_includes_continue():
    row = entry('include', 10, 1)
    cls, detail = instancing_disposition(set(), [row, dict(row)])
    assert cls == 'continue'
    assert detail['entry'] == row


def test_include_with_a_zero_target_keeps_the_zero():
    cls, detail = instancing_disposition(set(), [entry('include', 0, 3)])
    assert cls == 'continue'
    assert detail['entry']['target_events'] == 0


def test_undecided_row_is_held_back_while_the_plan_governs():
    """Pending or denied: no applied entry, the campaign has a plan."""
    assert instancing_disposition(set(), [], plan_governs=True) == (
        'undecided', {'by_plan': False})


def test_no_plan_at_all_still_continues():
    assert instancing_disposition(set(), [], plan_governs=False)[0] == 'continue'


def test_edition_state_stands_for_an_undecided_row():
    assert instancing_disposition({'final'}, [], plan_governs=True)[0] == 'final'
    assert instancing_disposition({'hold'}, [], plan_governs=True)[0] == 'hold'


def test_applied_rows_decide_the_same_when_the_plan_governs():
    assert instancing_disposition(
        set(), [entry('include', 10, 1)], plan_governs=True)[0] == 'continue'
    assert instancing_disposition(
        set(), [entry('retire')], plan_governs=True)[0] == 'final'
