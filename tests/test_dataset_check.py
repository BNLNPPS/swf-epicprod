"""The dataset check (pcs/dataset_check.py): what an ended task's output
datasets hold against the jobs it ran. No catalog and no database."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from pcs import dataset_check as d  # noqa: E402

DATASET = '/RECO/26.12.1/epic_craterlake/SINGLE/e-/1GeV'
FULL = DATASET.replace('/RECO/', '/FULL/')
ROWS = [('SINGLE/e-/1GeV', 'e-_1GeV', f'{i:04d}') for i in range(3)]
NOW = datetime(2026, 12, 24, 19, tzinfo=timezone.utc)


def reco(chunk, mark=''):
    return f'{DATASET}/e-_1GeV.{chunk:04d}{mark}.eicrecon.edm4eic.root'


def full(chunk):
    return f'{FULL}/e-_1GeV.{chunk:04d}.edm4hep.root'


class CompareTest(unittest.TestCase):
    def counts(self, datasets, **more):
        found = d.compare(ROWS, datasets, **more)
        return {k: len(v) for k, v in found.items() if isinstance(v, list) and v}

    def test_one_file_a_job_is_sound(self):
        self.assertEqual(self.counts({DATASET: ([reco(0), reco(1), reco(2)], set())}), {})

    def test_a_derived_name_delivers_its_row(self):
        self.assertEqual(self.counts({DATASET: ([reco(0), reco(1, '.p7166'), reco(2)], set())}), {})

    def test_a_row_twice_a_row_missing_and_a_stranger(self):
        files = [reco(0), reco(1), reco(1, '.p7166'), DATASET + '/other.0000.eicrecon.edm4eic.root']
        self.assertEqual(self.counts({DATASET: (files, set())}), {'doubled': 1, 'missing': 1, 'unexpected': 1})

    def test_an_entry_without_a_file_delivers_nothing(self):
        # the Upsilon datasets of 26.07.1: a second entry with no replica anywhere
        self.assertEqual(self.counts({DATASET: ([reco(0), reco(1), reco(2), reco(2, '.p7')], {reco(2, '.p7')})}),
                         {'doubled': 1, 'no_file': 1})
        self.assertEqual(self.counts({DATASET: ([reco(0), reco(1), reco(2)], {reco(2)})}), {'no_file': 1, 'missing': 1})

    def test_a_later_try_is_not_a_second_copy(self):
        again = DATASET.replace('/SINGLE/', '/try2/SINGLE/')
        both = {DATASET: ([reco(0), reco(1)], set()),
                again: ([n.replace('/SINGLE/', '/try2/SINGLE/') for n in (reco(1), reco(2))], set())}
        self.assertEqual(self.counts(both), {})

    def test_every_level_owes_every_job_and_an_excluded_one_is_not_owed(self):
        both = {DATASET: ([reco(0), reco(1), reco(2)], set()), FULL: ([full(0), full(1)], set())}
        self.assertEqual(d.compare(ROWS, both)['missing'], ['FULL SINGLE/e-/1GeV/e-_1GeV.0002'])
        self.assertEqual(self.counts(both, excluded=[ROWS[2]]), {})
        self.assertEqual(self.counts({DATASET: ([], set())}), {'missing': 3})


class DueTest(unittest.TestCase):
    def test_a_sound_task_is_read_for_a_day_and_an_unsound_one_until_it_is_sound(self):
        for hours, sound, expected in ((1, True, True), (30, True, False), (300, False, True)):
            ended = NOW - timedelta(hours=hours)
            last = {'sound': sound, 'ended_at': ended.isoformat()}
            self.assertEqual(d.due(ended, last, NOW), expected, hours)
        self.assertTrue(d.due(NOW - timedelta(days=9), None, NOW))
        # a rerun ended since
        self.assertTrue(d.due(NOW - timedelta(hours=30), {'sound': True, 'ended_at': 'before'}, NOW))


if __name__ == '__main__':
    unittest.main()
