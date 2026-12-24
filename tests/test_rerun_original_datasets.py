"""Reruns that write into the original datasets, the try in the file name
(pcs.commands.rerun_layout, _add_try_env, reco_row_try; run.sh TASKNAME;
swf_epicprod.output_datasets)."""
import datetime as dt
import importlib.util
import os
import re
import subprocess
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest import mock

from pcs import manifests
from pcs.commands import (RERUN_ORIGINAL_DATASETS_KEY, _add_try_env, _delivered_row_keys,
                          _residual_rows, reco_row_key, reco_row_try, rerun_layout)
from swf_epicprod.analytics.delivery_daily import count_each_row_once
from swf_epicprod.analytics.file_events import source_of
from swf_epicprod.output_datasets import (OUTPUT_TRY_ENV, longest_output_did, output_datasets,
                                          output_tag)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DIR = 'DIS/NC/18x275/q2_1'
BASE = f'/RECO/26.12.1/epic_craterlake/{DIR}'
OLD_TRY2 = f'/RECO/26.12.1/epic_craterlake/try2/{DIR}'


def reco(chunk, mark='', location=BASE):
    return f'{location}/run001.{chunk:04d}{mark}.eicrecon.edm4eic.root'


class RowKeys(unittest.TestCase):

    def test_the_try_of_the_file_name_is_read_and_left_out_of_the_row(self):
        key = reco_row_key(reco(7))
        self.assertEqual(key, ('26.12.1', 'epic_craterlake', DIR, 'run001', '0007'))
        self.assertEqual(reco_row_try(reco(7)), (key, 1))
        self.assertEqual(reco_row_try(reco(7, '.try2')), (key, 2))
        self.assertEqual(reco_row_try(reco(7, '.try12')), (key, 12))
        self.assertEqual(reco_row_try(reco(7, '.try2.p4614093')), (key, 2))
        self.assertEqual(reco_row_try(reco(7, location=OLD_TRY2)), (key, 2))

    def test_a_prefixed_task(self):
        name = reco(7, '.try3', f'/RECO/26.12.1/epic_craterlake/Bkg_x/10um/{DIR}')
        self.assertEqual(reco_row_try(name, 'Bkg_x/10um'), (reco_row_key(reco(7)), 3))

    def test_only_a_whole_mark_after_the_chunk_is_a_try(self):
        self.assertEqual(reco_row_try(reco(7, '.trying')), (None, None))
        self.assertEqual(reco_row_try(f'{BASE}/run.try2.0007.eicrecon.edm4eic.root'),
                         (('26.12.1', 'epic_craterlake', DIR, 'run.try2', '0007'), 1))

    def test_the_events_store_reads_the_same_source_and_chunk(self):
        for mark in ('', '.try2', '.try2.p4614093'):
            self.assertEqual(source_of(reco(7, mark)), ('run001', 7))


class Readers(unittest.TestCase):

    def test_the_record_counts_the_latest_try_in_one_dataset(self):
        def record(name, hour):
            return name, '26.12', dt.datetime(2026, 12, 24, hour, tzinfo=dt.timezone.utc), 100
        # Chunk 1 run by both layouts and by a third try, registered in
        # another order; chunk 2 by the first try alone.
        records = [record(reco(1), 9), record(reco(1, location=OLD_TRY2), 8),
                   record(reco(1, '.try3'), 7), record(reco(2), 1)]
        kept, left_out = count_each_row_once(records)
        self.assertEqual(sorted(r[0] for r in kept), sorted([reco(1, '.try3'), reco(2)]))
        self.assertEqual(left_out, {BASE: 1, OLD_TRY2: 1})

    def test_the_residual_credits_a_rerun_file_in_the_original_dataset(self):
        names = [reco(0), reco(1), reco(2, '.try2')]
        ghosts = {reco(1)}
        services = SimpleNamespace(
            fetch_jlab_rucio_did_files=lambda scope, name: [{'name': n} for n in names],
            fetch_jlab_rucio_dataset_arrival=lambda scope, name: [
                {'rse': 'EIC-XRD', 'length': 3, 'available_length': 2}],
            fetch_jlab_rucio_unarrived_files=lambda scope, asked: ghosts & set(asked))
        task = SimpleNamespace(overrides={'outputs': [{'stage': 'RECO', 'did': f'epic:{BASE}'}]})
        with mock.patch.dict(sys.modules, {'pcs.services': services}), \
                mock.patch('pcs.commands.output_prefix', return_value=''):
            delivered = _delivered_row_keys(task)
        csv_rows = manifests.format_rows(
            [(f'{DIR}/run001', 'hepmc3.tree.root', 100, c) for c in range(4)])
        residual, _cov = _residual_rows(None, csv_rows, delivered)
        self.assertEqual(residual, [csv_rows[1], csv_rows[3]])

    def test_the_duplicate_check_orders_copies_by_try(self):
        spec = importlib.util.spec_from_file_location(
            'check_try_duplicates', os.path.join(ROOT, 'scripts', 'check_try_duplicates.py'))
        with mock.patch('django.setup'):
            check = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(check)
            except Exception as exc:  # the script needs the Django project
                self.skipTest(f'no Django project: {exc}')
        row = (DIR, 'run001', '0001')
        copies = check.copies_in_order(
            [OLD_TRY2, BASE], {OLD_TRY2: {row: {2: 20}}, BASE: {row: {1: 10, 3: 30}}})
        self.assertEqual(copies, {row: [(BASE, 30), (OLD_TRY2, 20), (BASE, 10)]})


def attempt(number, rows=None, jedi=True):
    metadata = {'manifest': manifests.make_record(rows, 'submission')} if rows else {}
    return SimpleNamespace(try_number=number, jedi_task_id=40000 + number if jedi else None,
                           metadata=metadata)


def cut(size, chunks, start=0):
    return [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', size, c) for c in range(start, chunks)]


class Layout(unittest.TestCase):

    def layout(self, attempts, rows, setting=True, try_number=2, **kw):
        asked = []

        class SysConfig:
            @staticmethod
            def get_setting(key, default=None):
                asked.append((key, default))
                return setting
        models = ModuleType('monitor_app.models')
        models.SysConfig = SysConfig
        task = SimpleNamespace(panda_tasks=SimpleNamespace(all=lambda: attempts),
                               overrides={'outputs': [{'did': 'epic:/RECO/swept', 'stage': 'RECO'}]})
        with mock.patch.dict(sys.modules, {'monitor_app': ModuleType('monitor_app'),
                                           'monitor_app.models': models}):
            out = rerun_layout(task, SimpleNamespace(try_number=try_number),
                               manifests.format_rows(rows), **kw)
        self.assertLessEqual(set(asked), {(RERUN_ORIGINAL_DATASETS_KEY, False)})
        return out

    def test_a_first_try_has_no_layout(self):
        self.assertIsNone(self.layout([], cut(100, 3), try_number=1))

    def test_off_keeps_the_try_directory(self):
        out = self.layout([attempt(1, cut(100, 3))], cut(100, 3), setting=False)
        self.assertEqual((out['try'], out['original_datasets']), (2, False))

    def test_the_same_chunks_go_into_the_original_datasets(self):
        out = self.layout([attempt(1, cut(100, 5)), attempt(2, cut(100, 5, 3))],
                          cut(100, 5, 4), try_number=3, residual=True)
        self.assertEqual((out['try'], out['original_datasets']), (3, True))

    def test_the_datasets_are_the_tasks_own(self):
        first = attempt(1, cut(100, 3))
        first.metadata['output_datasets'] = [{'dataset': 'epic:/FULL/a'}, {'dataset': 'epic:/RECO/a'}]
        unsubmitted = attempt(2, jedi=False)
        unsubmitted.metadata['output_datasets'] = [{'dataset': 'epic:/RECO/b'}]
        out = self.layout([first, unsubmitted], cut(100, 3), try_number=3)
        self.assertEqual(out['datasets'], ['epic:/FULL/a', 'epic:/RECO/a', 'epic:/RECO/swept'])
        self.assertEqual(self.layout([first], cut(100, 3), setting=False)['datasets'], [])

    def test_another_chunk_size_refuses_an_entire_rerun(self):
        with self.assertRaisesRegex(ValueError, 'was 100 events from event 0 in attempt 1 and is 50'):
            self.layout([attempt(1, cut(100, 5))], cut(50, 10))

    def test_a_short_last_chunk_is_compared_too(self):
        last = manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 40, 5, 500)
        same = cut(100, 5) + [last]
        self.assertTrue(self.layout([attempt(1, same)], same)['original_datasets'])
        with self.assertRaises(ValueError):
            self.layout([attempt(1, same)], cut(100, 6))

    def test_a_residual_among_attempts_cut_differently_keeps_its_own(self):
        out = self.layout([attempt(1, cut(100, 5)), attempt(2, cut(50, 10))], cut(50, 10, 8),
                          try_number=3, residual=True)
        self.assertTrue(out['original_datasets'])  # chunks 8 and 9 were never cut at 100
        out = self.layout([attempt(1, cut(100, 5)), attempt(2, cut(50, 10))], cut(50, 10, 4),
                          try_number=3, residual=True)
        self.assertFalse(out['original_datasets'])
        self.assertIn('cut differently', out['reason'])

    def test_an_attempt_with_no_record_keeps_its_own(self):
        out = self.layout([attempt(1)], cut(100, 5))
        self.assertFalse(out['original_datasets'])
        self.assertIn('attempt 1 has no recorded manifest', out['reason'])

    def test_a_submission_that_never_reached_panda_is_not_an_attempt(self):
        rows = cut(100, 5)
        out = self.layout([attempt(1, rows), attempt(2, jedi=False)], rows, try_number=3)
        self.assertTrue(out['original_datasets'])
        out = self.layout([attempt(1, jedi=False)], rows)
        self.assertFalse(out['original_datasets'])

    def test_event_service_and_trials_keep_their_own(self):
        rows = cut(100, 5)
        out = self.layout([attempt(1, rows)], rows, own_layout='a trial writes under its own root')
        self.assertEqual((out['original_datasets'], out['reason']),
                         (False, 'a trial writes under its own root'))


class Names(unittest.TestCase):
    ENV = {'COPYRECO': 'true', 'COPYFULL': 'true', 'DETECTOR_VERSION': '26.12.1',
           'DETECTOR_CONFIG': 'epic_craterlake'}
    ROW = f'{DIR}/run001,hepmc3.tree.root,100,0007'

    def test_the_environment_of_each_layout(self):
        env = dict(self.ENV)
        _add_try_env(env, SimpleNamespace(try_number=2), True)
        self.assertEqual((env[OUTPUT_TRY_ENV], env.get('TAG_PREFIX')), ('2', None))
        env = {'TAG_PREFIX': 'Bkg_x'}
        _add_try_env(env, SimpleNamespace(try_number=2), True)
        self.assertEqual(env, {'TAG_PREFIX': 'Bkg_x', OUTPUT_TRY_ENV: '2'})
        env = {'TAG_PREFIX': 'Bkg_x'}
        _add_try_env(env, SimpleNamespace(try_number=2))
        self.assertEqual(env, {'TAG_PREFIX': 'Bkg_x/try2'})
        env = {}
        _add_try_env(env, SimpleNamespace(try_number=1), True)
        self.assertEqual(env, {})

    def test_the_datasets_are_the_first_trys(self):
        rerun = dict(self.ENV, **{OUTPUT_TRY_ENV: '2'})
        first, again = ([o['dataset'] for o in output_datasets({'env': e, 'csvRows': [self.ROW]}, {})]
                        for e in (self.ENV, rerun))
        self.assertEqual(first, again)
        self.assertEqual(output_tag(rerun, self.ROW), f'26.12.1/epic_craterlake/{DIR}')

    def test_the_longest_name_carries_the_try(self):
        spec = {'env': dict(self.ENV, **{OUTPUT_TRY_ENV: '12'}), 'csvRows': [self.ROW]}
        length, name = longest_output_did(spec, output_datasets(spec, {}))
        self.assertEqual(name, f'{BASE}/run001.0000.try12.eicrecon.edm4eic.root')
        self.assertEqual(length, len(name))


class PayloadName(unittest.TestCase):
    """The naming lines of run.sh themselves, in bash."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, 'swf_epicprod', 'payload', 'run.sh')) as f:
            text = f.read()
        block = re.search(r'^TASKNAME=\$\{TAG_SUFFIX.*?^fi$', text, re.M | re.S)
        cls.block = block.group(0)

    def run_block(self, **env):
        script = ('set -Euo pipefail\nREPORT_NOTE=""\ntrap \'echo "note=${REPORT_NOTE}"\' EXIT\n'
                  f'BASENAME=EVGEN/{DIR}/run001\nTASK=.0007\n{self.block}\necho "name=${{TASKNAME}}"\n')
        done = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                              env=dict({'PATH': os.environ['PATH']}, **env))
        return done.returncode, done.stdout

    def test_a_first_try_is_named_as_before(self):
        self.assertIn('name=run001.0007\n', self.run_block()[1])
        self.assertIn('name=v2_run001.0007\n', self.run_block(TAG_SUFFIX='v2')[1])
        self.assertIn('name=run001.0007\n', self.run_block(**{OUTPUT_TRY_ENV: ''})[1])

    def test_a_rerun_is_named_as_the_readers_read_it(self):
        for number in ('2', '10'):
            code, out = self.run_block(**{OUTPUT_TRY_ENV: number})
            self.assertEqual(code, 0)
            name = re.search(r'name=(.*)', out).group(1)
            self.assertEqual(reco_row_try(f'{BASE}/{name}.eicrecon.edm4eic.root'),
                             (reco_row_key(reco(7)), int(number)))

    def test_a_value_that_is_not_a_later_try_stops_the_job(self):
        for bad in ('0', '1', '02', 'try2', '2 ', '-2'):
            code, out = self.run_block(**{OUTPUT_TRY_ENV: bad})
            self.assertEqual(code, 93, bad)
            self.assertNotIn('name=', out)
            self.assertIn('note=EPICPROD_SWITCH_OUTPUT_TRY', out)


if __name__ == '__main__':
    unittest.main()
