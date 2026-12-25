"""The dataset check of Event Service attempts (pcs/dataset_check_es.py): the
events a dataset's closes hold against the events the attempt was given. No
catalog and no database."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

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


class Records:
    """EpicProdJob.objects over {job: its last record}."""
    def __init__(self, records):
        self.records, self.asked = records, None

    def filter(self, pandaid__in):
        self.asked = sorted(pandaid__in)
        return self

    def only(self, *_fields):
        return self

    def iterator(self, chunk_size):
        return iter([SimpleNamespace(pandaid=job, data={'es_record': {'record': self.records[job]}})
                     for job in self.asked if job in self.records])


class UnsettledTest(unittest.TestCase):
    """What a job's record says of the closes it does not show as standing."""
    @staticmethod
    def unit(number, first, last, **more):
        return {'unit_id': f'40001-71-7-{number}-1', 'range': {'startEvent': first, 'lastEvent': last}, **more}

    def record(self):
        # 1 stands, 2 was given up, 3 cannot be told in full, 4 was
        # registering at the end; 5 was, and the job then saw it stand.
        return {'closes': [{'index': 1, 'ok': True, 'did': 'epic:a'}, {'index': 2, 'ok': False, 'outcome': 'failed'},
                           {'index': 3, 'ok': False}, {'index': 5, 'ok': True}],
                'done': [self.unit(1, 1, 10, close=1), self.unit(9, 81, 90, close=5)],
                'failed': [self.unit(2, 11, 20, close=2), self.unit(3, 21, 30, close=2), self.unit(4, 31, 40),
                           {'unit_id': '40001-71-7-5-1', 'close': 3}],
                'awaiting_close': [self.unit(6, 41, 50), self.unit(7, 51, 55), self.unit(9, 81, 90)],
                'closing': [{'index': 4, 'units': ['40001-71-7-6-1', '40001-71-7-7-1']},
                            {'index': 5, 'units': ['40001-71-7-9-1']}]}

    def read(self, records, jobs):
        self.model = Records(records)
        with mock.patch.dict(sys.modules, {'monitor_app.models': SimpleNamespace(EpicProdJob=SimpleNamespace(objects=self.model))}):
            return es.unsettled_closes(jobs)

    def test_the_closes_of_a_record(self):
        for record in (self.record(), json.dumps(self.record())):
            out = self.read({71: record, 72: {}}, [71, 72, 73])
            self.assertEqual(out.registering, {(71, 4): [(7, 41, 51), (7, 51, 56)]})
            self.assertEqual(out.failed, {(71, 2): [(7, 11, 21), (7, 21, 31)]})
            self.assertEqual(out.numbers, {71: {1, 2, 3, 4, 5}})

    def test_the_units_a_job_reported_fatal(self):
        """Also of a job without a close; a failure that may yet pass is not
        one."""
        record = self.record()
        record['failed'].append(self.unit(8, 61, 70, fatal=True))
        alone = {'failed': [self.unit(8, 61, 70, fatal=True), self.unit(9, 71, 80), {'unit_id': 'x', 'fatal': True}]}
        out = self.read({71: record, 72: alone, 73: self.record()}, [71, 72, 73])
        self.assertEqual(out.fatal, {71: [(7, 61, 71)], 72: [(7, 61, 71)]})
        self.assertEqual(out.failed[71, 2], [(7, 11, 21), (7, 21, 31)])
        attempt = SimpleNamespace(jobs={71, 74}, owed={7: ('run001.root', 100)}, base=200)
        self.assertEqual(es.spans_of(attempt, out.fatal), {'run001.root': [(261, 270)]})
        attempt.owed = {8: ('run001.root', 100)}
        self.assertEqual(es.spans_of(attempt, out.fatal), {})

    def test_the_file_of_an_unsettled_close_counts_where_the_numbers_agree(self):
        owed, stands = {7: ('gun.json', 100)}, {close(71, 1): [(7, 1, 11)]}
        def found(files, jobs=(71,)):
            self.model = Records({71: self.record()})
            with mock.patch.dict(sys.modules, {'monitor_app.models': SimpleNamespace(EpicProdJob=SimpleNamespace(objects=self.model))}):
                out = es.with_unsettled(owed, stands, set(jobs), files)
            self.assertLessEqual(stands.items(), out.items())
            return {name for name in out if name not in stands}
        landed = close(71, 4)
        self.assertEqual(found({landed: 15, close(71, 2): 20}), {landed, close(71, 2)})
        for files in ({landed: 14}, {landed: 16}, {landed: None}, {close(71, 4, 'd'): 16}, {close(71, 3): 10}, {close(71, 9): 10}):
            self.assertEqual(found(files), set(), files)
        self.assertEqual(found({close(71, 4, 'd'): 9}), {landed})
        # Under a derived name, on record or not; a job of another attempt.
        self.assertEqual(found({close(71, 1, '.p71'): 10}), {close(71, 1, '.p71')})
        self.assertIsNone(self.model.asked)
        self.assertEqual(found({landed: 15}, jobs=[72]), set())
        self.assertIsNone(self.model.asked)
        owed = {8: ('gun.json', 100)}    # the record is of another input
        self.assertEqual(found({landed: 15}), set())

    def test_the_check_counts_it_as_the_nightly_step_does(self):
        files = {close(71, 1): 10, close(71, 4): 15}
        with mock.patch.object(es, 'unsettled_closes', return_value=self.read({71: self.record()}, [71])):
            closes = es.with_unsettled({7: ('gun.json', 25)}, {close(71, 1): [(7, 1, 11)]}, {71}, files)
        out = es.compare({7: ('gun.json', 25)}, closes, {71}, {71}, files, set())
        self.assertEqual((out['delivered'], out['missing'], out['unexpected']), (25, 0, []))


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
