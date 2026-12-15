"""Convener recommendations on a future campaign's plan: the group
vocabulary, entry validation and where a row's groups stand.

Pure: pcs.plan_conveners, no database.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from pcs.plan_conveners import (  # noqa: E402
    AGREE, DIFFER, NO_CONVENER, PARTIAL, WAITING,
    clean_entry, consensus, row_groups)


def rec(choice, size=None, comment=''):
    return {'choice': choice, 'target_events': size, 'comment': comment}


def test_row_groups_keeps_working_groups_only():
    assert row_groups(['TRACKING']) == []
    assert row_groups(['INCLUSIVE', 'TRACKING', 'EDT', 'INCLUSIVE']) == [
        'INCLUSIVE', 'EDT']
    assert row_groups(['EW_BSM', 'JETS_HF', 'SEMI_INCLUSIVE']) == [
        'EW_BSM', 'JETS_HF', 'SEMI_INCLUSIVE']
    assert row_groups(None) == []


def test_clean_entry_keep_is_include():
    pc, r = clean_entry({'pc': 'pc433', 'choice': 'Keep',
                         'target_events': '5000000', 'comment': ' F2 '})
    assert pc == 'pc433'
    assert r == {'choice': 'include', 'target_events': 5000000,
                 'comment': 'F2'}


def test_clean_entry_empty_choice_clears():
    assert clean_entry({'pc': 'pc433', 'choice': ''}) == ('pc433', None)


@pytest.mark.parametrize('entry, words', [
    ({'choice': 'include'}, 'pc label'),
    ({'pc': 'pc1', 'choice': 'approve'}, 'choice must be'),
    ({'pc': 'pc1', 'choice': 'include', 'target_events': 'lots'}, 'whole number'),
    ({'pc': 'pc1', 'choice': 'include', 'target_events': 0}, 'positive'),
    ({'pc': 'pc1', 'choice': 'defer', 'target_events': 10}, 'keep only'),
])
def test_clean_entry_refuses(entry, words):
    with pytest.raises(ValueError, match=words):
        clean_entry(entry)


def test_no_working_group_has_no_convener_stage():
    assert consensus([], {'INCLUSIVE': rec('include')})['state'] == NO_CONVENER


def test_waiting_until_someone_recommends():
    c = consensus(['INCLUSIVE', 'EDT'], {})
    assert c['state'] == WAITING
    assert c['missing'] == ['INCLUSIVE', 'EDT']


def test_two_groups_agree_take_the_larger_size():
    c = consensus(['INCLUSIVE', 'SEMI_INCLUSIVE'],
                  {'INCLUSIVE': rec('include', 5000000),
                   'SEMI_INCLUSIVE': rec('include', 2000000)})
    assert c == {'state': AGREE, 'disposition': 'include',
                 'target_events': 5000000, 'missing': []}


def test_agree_on_keep_with_no_size_leaves_it_to_the_pac():
    c = consensus(['EDT'], {'EDT': rec('include')})
    assert (c['state'], c['disposition'], c['target_events']) == (
        AGREE, 'include', None)


def test_agree_on_defer_carries_no_size():
    c = consensus(['EDT', 'INCLUSIVE'],
                  {'EDT': rec('defer'), 'INCLUSIVE': rec('defer')})
    assert (c['state'], c['disposition'], c['target_events']) == (
        AGREE, 'defer', None)


def test_differ_is_left_to_the_pac():
    c = consensus(['EDT', 'INCLUSIVE'],
                  {'EDT': rec('include', 2000000), 'INCLUSIVE': rec('defer')})
    assert c['state'] == DIFFER
    assert c['disposition'] == ''


def test_differ_wins_over_a_missing_group():
    c = consensus(['EDT', 'INCLUSIVE', 'JETS_HF'],
                  {'EDT': rec('include'), 'INCLUSIVE': rec('retire')})
    assert c['state'] == DIFFER
    assert c['missing'] == ['JETS_HF']


def test_partial_when_a_group_has_not_spoken():
    c = consensus(['EDT', 'INCLUSIVE'], {'EDT': rec('include', 10)})
    assert c['state'] == PARTIAL
    assert c['missing'] == ['INCLUSIVE']


def test_a_group_no_longer_on_the_row_is_ignored():
    c = consensus(['EDT'], {'EDT': rec('include', 10),
                            'INCLUSIVE': rec('retire')})
    assert c['state'] == AGREE
    assert c['target_events'] == 10
