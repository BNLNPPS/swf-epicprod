"""The dataset check (pcs/dataset_check.py): what an ended task's output
datasets hold against the jobs it ran. No catalog and no database."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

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


class SharedDatasetTest(unittest.TestCase):
    """An Event Service task whose attempts write into one dataset."""
    def close(self, job, mark=''):
        return reco(1, mark).replace('e-_1GeV.', f'e-_1GeV.{job}.', 1)

    def finding(self, attempts, files, event_service, since=1, offset=100):
        """``attempts`` {try: job}, each given and holding 100 events of the
        input, ``offset`` further on in each."""
        def read(jedi):
            job = attempts[jedi]
            name = self.close(job, f'.try{jedi}' if jedi > 1 else '')
            return {jedi: ('gun.json', 100)}, {name: [(jedi, 1, 101)]}, {job}, {job}

        output = {'output_datasets': [{'dataset': f'epic:{DATASET}', 'level': 'RECO'}]}
        rows = [SimpleNamespace(jedi_task_id=n, try_number=n, metadata=dict(
            output, event_service={'input_offset': offset * (n - 1)})) for n in attempts]
        task = SimpleNamespace(pk=7, name='example', composed_name='example',
                               panda_tasks=SimpleNamespace(all=lambda: rows))
        with patch.object(d, '_event_service', return_value=set(event_service)), \
                patch.object(d, 'sample_since', return_value=since), \
                patch.object(d, 'output_prefix', return_value=''), \
                patch.object(d, 'read_events', return_value=(dict.fromkeys(files, 100), set())) as listed, \
                patch('pcs.dataset_check_es.read_attempt', side_effect=read):
            out = d.check_es_task(task, NOW - timedelta(days=2), now=NOW)
        self.assertEqual((out['error'], listed.call_count), ('', 1))
        return {k: out[k] for k in ('missing', 'doubled', 'no_file', 'unexpected') if out[k]}, out['files']

    def test_a_further_run_and_the_first_are_each_checked_against_their_own_files(self):
        files = [self.close(71), self.close(81, '.try2')]
        self.assertEqual(self.finding({1: 71, 2: 81}, files, {1, 2}), ({}, 2))
        self.assertEqual(self.finding({1: 71, 2: 81}, files[:1], {1, 2}), ({'missing': 100}, 1))
        self.assertEqual(self.finding({1: 71, 2: 81}, [*files, self.close(99)], {1, 2}), ({'unexpected': 1}, 3))

    def test_events_two_attempts_wrote_are_doubled(self):
        files = [self.close(71), self.close(81, '.try2')]
        self.assertEqual(self.finding({1: 71, 2: 81}, files, {1, 2}, offset=60), ({'doubled': 40}, 2))

    def test_the_files_of_an_ordinary_attempt_or_a_replaced_sample_are_not_read(self):
        self.assertEqual(self.finding({1: 71, 2: 81}, [reco(0), self.close(81, '.try2')], {2}), ({}, 1))
        self.assertEqual(self.finding({1: 71, 2: 81}, [self.close(71), self.close(81, '.try2')], {1, 2}, since=2), ({}, 1))


class SampleMadeAgainTest(unittest.TestCase):
    def test_a_file_of_the_replaced_sample_delivers_no_row(self):
        files = [reco(0), reco(1), reco(0, '.try2')]
        task = SimpleNamespace(pk=7, name='example', composed_name='example', panda_tasks=SimpleNamespace(
            all=lambda: [SimpleNamespace(jedi_task_id=n, try_number=n, metadata={}) for n in (1, 2)]))
        lines = [(f'{r[0]}/{r[1]}', 'hepmc3.tree.root', 100, int(r[2])) for r in ROWS[:2]]
        for since, missing in ((1, 0), (2, 1)):
            with patch.object(d, 'owed', return_value=(task.panda_tasks.all()[1], [DATASET], lines, ROWS[:2])), \
                    patch.object(d, 'sample_since', return_value=since), \
                    patch.object(d, 'output_prefix', return_value=''), \
                    patch('pcs.accepted_loss.accepted_rows', return_value=[]), \
                    patch.object(d, 'read_dataset', return_value=(files, set())):
                found = d.check_task(task, NOW - timedelta(days=2), now=NOW)
            self.assertEqual((found['error'], found['missing']), ('', missing), since)


class OwedAfterASampleMadeAgainTest(unittest.TestCase):
    def test_only_the_new_attempts_datasets_are_owed(self):
        """Try 1 kept FULL, try 2 made the sample again without it."""
        from pcs import manifests
        rows = [manifests.Row(f'{r[0]}/{r[1]}', 'hepmc3.tree.root', 100, int(r[2])) for r in ROWS[:2]]
        full = DATASET.replace('/RECO/', '/FULL/')
        tries = [SimpleNamespace(jedi_task_id=n, try_number=n, metadata={
            'manifest': manifests.make_record(rows, 'submission'),
            'output_datasets': [{'dataset': f'epic:{name}', 'level': name[1:5]} for name in names]})
            for n, names in ((1, (DATASET, full)), (2, (DATASET,)))]
        task = SimpleNamespace(panda_tasks=SimpleNamespace(all=lambda: tries))
        for since, names in ((1, sorted((DATASET, full))), (2, [DATASET])):
            with patch.object(d, 'sample_since', return_value=since):
                self.assertEqual(d.owed(task)[1], names)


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
