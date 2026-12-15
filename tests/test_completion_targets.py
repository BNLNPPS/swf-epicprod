"""The denominator rule: a PC's target among its edition heads (completion.pc_targets)."""
import unittest
from types import SimpleNamespace

from swf_epicprod.analytics.completion import pc_targets, representative_rows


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


if __name__ == '__main__':
    unittest.main()


def row(label, edition, expected=None, source='', evgen_stage=False, withdrawn=False):
    return {'pc_label': label, 'edition': edition, 'evgen_stage': evgen_stage,
            'withdrawn': withdrawn, 'expected_events': expected,
            'expected_source': source}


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
        heads = [head('pc6498', None, ''), head('pc6498', 500000, 'derived'),
                 head('pc6498', 5000000, 'included')]
        rows = [row('pc6498', '26.06.0'), row('pc6498', '26.07.0', 500000, 'derived'),
                row('pc6498', '26.07.1', 5000000, 'included')]
        chosen = representative_rows(rows)['pc6498']
        self.assertEqual((chosen['expected_events'], chosen['expected_source']),
                         pc_targets(heads)['pc6498'])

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
