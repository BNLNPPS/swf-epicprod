"""The dataset check of Event Service attempts (pcs/dataset_check_es.py): the
events a dataset's closes hold against the events the attempt was given. No
catalog and no database."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from pcs import dataset_check_es as es  # noqa: E402

STEM = '/RECO/26.12.1/epic_craterlake/SINGLE/neutron/5GeV/neutron_5GeV'
OWED = {7: ('gun.json', 1000), 8: ('gun.json', 1000)}


def close(job, index, mark=''):
    return f'{STEM}.{job}.{index:04d}{mark}{es.SUFFIX}'


class CompareTest(unittest.TestCase):
    # the second input is the second stretch of one plan: events 1001 to 2000
    closes = {close(71, 1): [(7, 1, 501)], close(71, 2): [(7, 501, 1001), (8, 1001, 1101)], close(72, 1): [(8, 1101, 2001)]}

    def found(self, names, closes=None, absent=(), recorded=(71, 72), counts=None):
        files = {n: (counts or {}).get(n, 0) for n in names}
        out = es.compare(OWED, closes or self.closes, set(recorded), {71, 72, 73}, files, set(absent))
        return {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()
                if k in ('missing', 'doubled', 'no_file', 'unexpected') and v}

    def test_every_event_once_is_sound(self):
        self.assertEqual(self.found(self.closes), {})

    def test_a_close_not_in_the_dataset_or_without_a_file_is_missing(self):
        self.assertEqual(self.found([close(71, 1), close(71, 2)]), {'missing': 900})
        self.assertEqual(self.found(self.closes, absent=[close(72, 1)]), {'missing': 900, 'no_file': 1})

    def test_events_made_again_by_the_next_job_are_doubled(self):
        again = {**self.closes, close(73, 1): [(8, 1501, 2001)]}
        self.assertEqual(self.found(again, again, recorded=(71, 72, 73)), {'doubled': 500})

    def test_a_clean_copy_stands_for_its_original(self):
        again = {**self.closes, close(73, 1): [(8, 1501, 2001)]}
        names = [close(71, 1), close(71, 2), close(72, 1, 'd'), close(73, 1)]
        self.assertEqual(self.found(names, again, recorded=(71, 72, 73)), {})

    def test_a_job_without_a_record_counts_by_the_catalog(self):
        names, first = [close(71, 1), close(71, 2), close(72, 1)], {k: v for k, v in self.closes.items() if '.71.' in k}
        for events, expected in ((900, {}), (800, {'missing': 100}), (950, {'doubled': 50})):
            self.assertEqual(self.found(names, first, recorded=(71,), counts={close(72, 1): events}), expected)

    def test_a_file_of_no_job_is_unexpected(self):
        self.assertEqual(self.found([*self.closes, close(99, 1), STEM + '.0001' + es.SUFFIX]), {'unexpected': 2})


class NameTest(unittest.TestCase):
    def test_the_job_and_the_original_of_a_close_of_a_later_try(self):
        for mark in ('', '.try2', '.p73', '.try2.p73'):
            with self.subTest(mark=mark):
                self.assertEqual(es.job_of(close(71, 1, mark)), 71)
                self.assertEqual(es.job_of(close(71, 1, 'd' + mark)), 71)
                self.assertEqual(es.original_of(close(71, 1, 'd' + mark)), close(71, 1, mark))
                self.assertEqual(es.original_of(close(71, 1, mark)), close(71, 1, mark))
        for name in (STEM + '.0001' + es.SUFFIX, STEM + '.0001.try2' + es.SUFFIX, close('loopback', 1)):
            self.assertIsNone(es.job_of(name))


class SharesTest(unittest.TestCase):
    """Two attempts that write into one dataset."""
    def setUp(self):
        self.first = (OWED, {close(71, 1): [(7, 1, 1001)]}, {71}, {71})
        self.second = (OWED, {close(81, 1, '.try2'): [(8, 1001, 2001)]}, {81}, {81, 82})
        self.files = {close(71, 1, 'd'): 1000, close(81, 1, '.try2'): 1000, close(82, 1, '.try2'): 5}

    def test_each_attempt_answers_for_the_files_of_its_jobs(self):
        out = es.shares([self.files, self.files], [self.first, self.second])
        self.assertEqual([sorted(f) for f in out], [[close(71, 1, 'd')], [close(81, 1, '.try2'), close(82, 1, '.try2')]])
        self.assertEqual([es.compare(*a, f, set())['unexpected'] for a, f in zip((self.first, self.second), out)], [[], []])

    def test_a_file_of_no_job_is_reported_once_and_not_for_an_attempt_not_checked(self):
        stray, ordinary = close(99, 1, '.try2'), STEM + '.0001.try3' + es.SUFFIX
        files = {**self.files, stray: 1, ordinary: 2000}
        out = es.shares([files, files], [self.first, self.second], lambda name: '.try3.' in name)
        self.assertEqual([(stray in f, ordinary in f) for f in out], [(True, False), (False, False)])


class SettleTest(unittest.TestCase):
    def attempt(self, *files):
        """(name, events owed, events held) of each input file."""
        owed = {i: (name, n) for i, (name, n, _) in enumerate(files)}
        closes = {close(71, i): [(i, 1, held + 1)] for i, (_, _, held) in enumerate(files)}
        return es.compare(owed, closes, {71}, {71}, dict.fromkeys(closes, 0), set())

    def test_a_later_attempt_makes_the_missing_events_of_the_same_file(self):
        short, other, again = self.attempt(('a', 100, 90), ('b', 100, 100)), self.attempt(('b', 50, 50)), self.attempt(('a', 10, 10))
        self.assertEqual([f['missing'] for f in es.settle([short, other])], [10, 0])
        self.assertEqual(short['missing_sample'], ['10 events of a'])
        self.assertEqual([f['missing'] for f in es.settle([short, other, again])], [0, 0, 0])

    def test_events_two_attempts_failed_to_deliver_are_missing_once(self):
        failed, rerun = self.attempt(('a', 100, 0)), self.attempt(('a', 100, 90))
        self.assertEqual([f['missing'] for f in es.settle([failed, rerun])], [0, 10])

    def test_an_earlier_attempt_makes_nothing_for_a_later_one(self):
        self.assertEqual([f['missing'] for f in es.settle([self.attempt(('a', 100, 100)), self.attempt(('a', 100, 60))])], [0, 40])


if __name__ == '__main__':
    unittest.main()
