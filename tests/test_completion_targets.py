"""The denominator rule: a PC's target among its edition heads (completion.pc_targets)."""
import unittest
from types import SimpleNamespace

from swf_epicprod.analytics.completion import (newest_edition_columns,
                                               newest_releases,
                                               pc_requested_events,
                                               pc_target_heads, pc_targets,
                                               representative_rows)


def head(label, expected, source, pc_id=1):
    return SimpleNamespace(physics_config_id=pc_id,
                           physics_config=SimpleNamespace(label=label),
                           expected_events=expected,
                           expected_events_source=source)


class PcTargetsTests(unittest.TestCase):
    def test_included_on_a_later_edition_outranks_derived_on_an_earlier(self):
        heads = [head('pc6498', None, ''), head('pc6498', 500000, 'derived'),
                 head('pc6498', 5000000, 'included')]
        self.assertEqual(pc_targets(heads), {'pc6498': (5000000, 'included')})

    def test_requested_outranks_derived_and_yields_to_included(self):
        self.assertEqual(pc_targets([head('a', 1, 'derived'), head('a', 2, 'requested')]),
                         {'a': (2, 'requested')})
        self.assertEqual(pc_targets([head('a', 2, 'requested'), head('a', 3, 'included')]),
                         {'a': (3, 'included')})

    def test_among_equal_sources_the_first_edition_stands(self):
        self.assertEqual(pc_targets([head('a', 1, 'included'), head('a', 2, 'included')]),
                         {'a': (1, 'included')})

    def test_targetless_editions_keep_the_targeted_one(self):
        self.assertEqual(pc_targets([head('a', 7, 'derived'), head('a', None, '')]),
                         {'a': (7, 'derived')})

    def test_unknown_source_ranks_last_and_no_target_gives_no_entry(self):
        self.assertEqual(pc_targets([head('a', 9, 'legacy'), head('a', 4, 'derived')]),
                         {'a': (4, 'derived')})
        self.assertEqual(pc_targets([head('a', None, ''), head('b', None, '', pc_id=None)]), {})



def edition_head(label, edition, expected, source):
    h = head(label, expected, source)
    h.edition = edition
    return h


def row(label, edition, expected=None, source='', evgen_stage=False, withdrawn=False,
        evgen_unrecorded=False):
    return {'pc_label': label, 'edition': edition, 'evgen_stage': evgen_stage,
            'withdrawn': withdrawn, 'expected_events': expected,
            'expected_source': source, 'evgen_unrecorded': evgen_unrecorded}


class RepresentativeRowsTests(unittest.TestCase):
    def pick(self, rows):
        return {k: v['edition'] for k, v in representative_rows(rows).items()}

    def test_included_on_a_later_edition_stands_over_derived_on_an_earlier(self):
        # pc3: 26.07.1 delivered with a derived 1M and an unrecorded
        # generator; 26.07.3 carries the included 1M.
        rows = [row('pc3', '26.02.0', evgen_stage=True),
                row('pc3', '26.07.1', 1000000, 'derived'),
                row('pc3', '26.07.3', 1000000, 'included')]
        self.assertEqual(self.pick(rows), {'pc3': '26.07.3'})

    def test_the_row_is_the_edition_pc_targets_reads(self):
        # One fixture for both rules: the row and the denominator's head
        # are the same edition when no EVGEN-stage or withdrawn head
        # holds a target.
        editions = [('26.06.0', None, ''), ('26.07.0', 500000, 'derived'),
                    ('26.07.1', 5000000, 'included')]
        heads = [edition_head('pc6498', *e) for e in editions]
        rows = [row('pc6498', e[0], e[1], e[2]) for e in editions]
        self.assertEqual(representative_rows(rows)['pc6498']['edition'],
                         pc_target_heads(heads)['pc6498'].edition)

    def test_a_hidden_head_keeps_the_denominator(self):
        # pc6536's shape: the included target is on the EVGEN-stage
        # record. The row is the production edition; the denominator's
        # head is the record, which the plan's Target cell reads and a
        # save writes beside the row.
        heads = [edition_head('a', '26.07.1.s0.r0', 499952, 'included'),
                 edition_head('a', '26.07.1.s9.r9', 499952, 'requested')]
        rows = [row('a', '26.07.1.s0.r0', 499952, 'included', evgen_stage=True),
                row('a', '26.07.1.s9.r9', 499952, 'requested')]
        self.assertEqual(representative_rows(rows)['a']['edition'], '26.07.1.s9.r9')
        self.assertEqual(pc_target_heads(heads)['a'].edition, '26.07.1.s0.r0')
        self.assertEqual(pc_targets(heads), {'a': (499952, 'included')})

    def test_a_recorded_generator_stands_over_an_unrecorded_one(self):
        # pc6412's shape: no target on any edition; the unrecorded e52
        # edition sorts first by name, the BeAGLE 3.1 e53 edition after.
        rows = [row('pc6412', '26.07.1.e52', evgen_unrecorded=True),
                row('pc6412', '26.07.1.e53')]
        self.assertEqual(self.pick(rows), {'pc6412': '26.07.1.e53'})

    def test_a_target_still_stands_over_a_recorded_generator(self):
        # The denominator's edition keeps the row, generator or not.
        rows = [row('a', '26.07.1', 1000000, 'included', evgen_unrecorded=True),
                row('a', '26.07.2')]
        self.assertEqual(self.pick(rows), {'a': '26.07.1'})

    def test_unrecorded_production_still_stands_over_a_recorded_evgen_stage(self):
        rows = [row('a', '26.07.1', evgen_unrecorded=True),
                row('a', '26.02.0', evgen_stage=True)]
        self.assertEqual(self.pick(rows), {'a': '26.07.1'})

    def test_unrecorded_current_still_stands_over_a_recorded_withdrawn(self):
        rows = [row('a', '26.07.1', withdrawn=True),
                row('a', '26.07.3', evgen_unrecorded=True)]
        self.assertEqual(self.pick(rows), {'a': '26.07.3'})

    def test_the_first_recorded_edition_among_several(self):
        rows = [row('a', 'e52', evgen_unrecorded=True), row('a', 'e53'),
                row('a', 'e54')]
        self.assertEqual(self.pick(rows), {'a': 'e53'})

    def test_all_unrecorded_keeps_the_first(self):
        rows = [row('a', 'e52', evgen_unrecorded=True),
                row('a', 'e53', evgen_unrecorded=True)]
        self.assertEqual(self.pick(rows), {'a': 'e52'})

    def test_a_production_edition_stands_over_the_evgen_stage_record(self):
        rows = [row('a', '26.02.0', 5, 'included', evgen_stage=True),
                row('a', '26.07.1')]
        self.assertEqual(self.pick(rows), {'a': '26.07.1'})

    def test_a_current_edition_stands_over_a_withdrawn_one(self):
        rows = [row('a', '26.07.0', 5, 'included', withdrawn=True),
                row('a', '26.07.1')]
        self.assertEqual(self.pick(rows), {'a': '26.07.1'})

    def test_equal_sources_and_no_targets_keep_the_first(self):
        self.assertEqual(self.pick([row('a', '1', 1, 'derived'), row('a', '2', 2, 'derived')]),
                         {'a': '1'})
        self.assertEqual(self.pick([row('a', '1'), row('a', '2')]), {'a': '1'})
        self.assertEqual(self.pick([row('a', '1'), row('a', '2', 3, 'derived')]), {'a': '2'})

    def test_rows_without_a_configuration_are_left_out(self):
        self.assertEqual(self.pick([row('', '1', 1, 'included')]), {})

class PcRequestedEventsTests(unittest.TestCase):
    def test_a_request_on_another_edition_reaches_the_row(self):
        # The request projects onto the unrecorded 26.07.1 edition; the
        # row is the recorded 26.07.4 one. The configuration keeps the ask.
        rows = [{'pc_label': 'pc6569', 'requested_events': 500000},
                {'pc_label': 'pc6569', 'requested_events': 1000000},
                {'pc_label': 'pc6569', 'requested_events': None}]
        self.assertEqual(pc_requested_events(rows), {'pc6569': 1000000})

    def test_no_size_and_no_label_are_left_out(self):
        rows = [{'pc_label': 'a', 'requested_events': None},
                {'pc_label': '', 'requested_events': 5}]
        self.assertEqual(pc_requested_events(rows), {})


class NewestEditionTests(unittest.TestCase):
    def test_a_later_patch_supersedes(self):
        rows = [row('a', '26.02.0', evgen_stage=True), row('a', '26.07.1'),
                row('a', '26.07.3'), row('a', '26.07.4', withdrawn=True),
                row('a', '26.07.10')]
        self.assertEqual(newest_releases(rows), {'a': '26.07.10'})

    def test_headline_is_the_newest_with_every_edition_beneath(self):
        comp = {'delivered_events': 1500000, 'target': 1000000,
                'delivered_editions': [
                    {'edition': '26.07.1', 'events': 1000000, 'files': 1, 'withdrawn': False},
                    {'edition': '26.07.3', 'events': 500000, 'files': 1, 'withdrawn': False}]}
        cols = newest_edition_columns('26.07.3', comp)
        self.assertEqual(cols['delivered_events'], 500000)
        self.assertEqual(cols['completion_pct'], 50)
        self.assertEqual([e['edition'] for e in cols['delivered_split']],
                         ['26.07.1', '26.07.3'])
        self.assertEqual([e['pct'] for e in cols['completion_split']], [100, 50])

    def test_an_undelivered_newest_shows_zero_beside_the_old(self):
        comp = {'delivered_events': 1000000, 'target': 1000000,
                'delivered_editions': [
                    {'edition': '26.07.1', 'events': 1000000, 'files': 1, 'withdrawn': False}]}
        cols = newest_edition_columns('26.07.4', comp)
        self.assertEqual((cols['delivered_events'], cols['completion_pct']), (0, 0))
        self.assertEqual([(e['edition'], e['events']) for e in cols['delivered_split']],
                         [('26.07.1', 1000000), ('26.07.4', 0)])

    def test_one_edition_has_no_lines_beneath(self):
        comp = {'delivered_events': 10, 'target': None,
                'delivered_editions': [{'edition': '26.07.1', 'events': 10, 'files': 1, 'withdrawn': False}]}
        cols = newest_edition_columns('26.07.1', comp)
        self.assertEqual((cols['delivered_events'], cols['completion_pct'],
                          cols['delivered_split']), (10, None, []))

    def test_no_record_keeps_the_totals(self):
        self.assertIsNone(newest_edition_columns('26.07.1', {}))
        self.assertIsNone(newest_edition_columns(None, {'delivered_events': 5}))

if __name__ == '__main__':
    unittest.main()

