"""Reruns that write into the original datasets, the try in the file name
(pcs.commands.rerun_layout, _add_try_env, reco_row_try; run.sh TASKNAME;
swf_epicprod.output_datasets)."""
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from pcs import manifests
from pcs.commands import (BY_ROW, NOTHING_LEAVES, WITH_SAMPLE, _add_try_env,
                          _delivered_row_keys, _residual_rows, reco_row_key, reco_row_try, rerun_layout)
from pcs.replaced_copies import Held
from swf_epicprod.analytics.delivery_daily import count_each_row_once
from swf_epicprod.analytics.file_events import source_of
from swf_epicprod.output_datasets import (OUTPUT_TRY_ENV, lasting_storage, longest_output_did,
                                          output_datasets, output_tag)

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

    def test_event_service_closes(self):
        name = f'{BASE}/run001.6789012.0044{{}}.eicrecon.edm4eic.root'
        key = ('26.12.1', 'epic_craterlake', DIR, 'run001.6789012', '0044')
        self.assertEqual(reco_row_try(name.format('')), (key, 1))
        self.assertEqual(reco_row_try(name.format('.try2')), (key, 2))
        # A clean copy (scripts/es-dedup.py) is a file of its own.
        self.assertEqual(reco_row_try(name.format('d.try2')), (key[:4] + ('0044d',), 2))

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


def attempt(number, rows=None, jedi=True, **metadata):
    if rows:
        metadata['manifest'] = manifests.make_record(rows, 'submission')
    return SimpleNamespace(try_number=number, jedi_task_id=40000 + number if jedi else None,
                           metadata=metadata)


def cut(size, chunks, start=0):
    return [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', size, c) for c in range(start, chunks)]


def held(number, *chunks, stem='run001'):
    """Files of a try, as pcs.replaced_copies lists them."""
    return [Held(f'{BASE}/{stem}.{c:04d}.try{number}.eicrecon.edm4eic.root', 'RECO',
                 (DIR, stem, f'{c:04d}'), number, 100) for c in chunks]


class Layout(unittest.TestCase):

    def layout(self, attempts, rows, files=(), try_number=2, **kw):
        """rerun_layout of a try over ``rows``, the datasets holding
        ``files``. Keeps the rows it runs in self.rows, and the earlier files
        it finds in self.held."""
        task = SimpleNamespace(panda_tasks=SimpleNamespace(all=lambda: attempts),
                               overrides={'outputs': [{'did': 'epic:/RECO/swept', 'stage': 'RECO'}]})
        given = manifests.format_rows(rows)
        with mock.patch('pcs.replaced_copies.output_files', return_value=list(files)):
            out, csv_rows, self.held = rerun_layout(task, SimpleNamespace(try_number=try_number), given, **kw)
        self.rows = manifests.parse_rows('\n'.join(csv_rows))
        return out

    def test_a_first_try_has_no_layout(self):
        self.assertIsNone(self.layout([], cut(100, 3), try_number=1))
        self.assertEqual(self.rows, cut(100, 3))

    def test_the_same_chunks_leave_one_by_one(self):
        out = self.layout([attempt(1, cut(100, 5)), attempt(2, cut(100, 5, 3))], cut(100, 5, 4),
                          held(1, 0, 1, 2, 3) + held(2, 3), try_number=3, kind='residual')
        self.assertEqual((out['try'], out['original_datasets'], out['old_files'], out['since']),
                         (3, True, BY_ROW, 1))
        self.assertEqual(len(self.held), 5)

    def test_the_datasets_are_the_tasks_own(self):
        first = attempt(1, cut(100, 3), output_datasets=[{'dataset': 'epic:/FULL/a'}, {'dataset': 'epic:/RECO/a'}])
        # A submission that failed after creating its datasets named them too.
        unsubmitted = attempt(2, jedi=False, output_datasets=[{'dataset': 'epic:/RECO/b'}])
        later = attempt(4, output_datasets=[{'dataset': 'epic:/RECO/c'}])
        out = self.layout([first, unsubmitted, later], cut(100, 3), try_number=3)
        self.assertEqual(out['datasets'], ['epic:/FULL/a', 'epic:/RECO/a', 'epic:/RECO/b', 'epic:/RECO/swept'])

    def test_an_entire_rerun_keeps_the_chunks_it_repeats(self):
        out = self.layout([attempt(1, cut(100, 5))], cut(50, 10), held(1, 0, 1))
        self.assertEqual((out['old_files'], out['rows_of'], out['rows_of_task']), (BY_ROW, 1, 40001))
        self.assertEqual(self.rows, cut(100, 5))
        self.assertIn('was 100 events from event 0 in attempt 1 and is 50', out['recut'])
        # More events asked for since: new chunks follow the old ones.
        self.layout([attempt(1, cut(100, 5))], cut(50, 12), held(1, 0))
        self.assertEqual(self.rows, cut(100, 5) + [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 50, 5, 500),
                                                   manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 50, 6, 550)])

    def test_a_first_attempt_that_delivered_nothing_binds_no_one(self):
        out = self.layout([attempt(1, cut(100, 5))], cut(100, 9))
        self.assertEqual((out['old_files'], out.get('rows_of')), (BY_ROW, None))
        # Its files may still come, and its chunks are not these.
        for first in (attempt(1, cut(100, 5)), attempt(1)):
            with mock.patch('pcs.manifests.attempt_manifest', side_effect=manifests.ManifestUnavailable('gone')):
                out = self.layout([first], cut(50, 10))
            self.assertEqual((out['old_files'], out['since'], out.get('rows_of')), (WITH_SAMPLE, 2, None))
            self.assertIn('no file yet', out['reason'])
            self.assertEqual(self.rows, cut(50, 10))

    def test_a_short_last_chunk_is_compared_too(self):
        same = cut(100, 5) + [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 40, 5, 500)]
        self.assertNotIn('rows_of', self.layout([attempt(1, same)], same, held(1, 0)))
        self.assertEqual(self.layout([attempt(1, same)], cut(100, 6), held(1, 0))['rows_of'], 1)
        self.assertEqual(self.rows, same + [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 60, 6, 540)])

    def test_attempts_that_disagree_among_themselves(self):
        both = [attempt(1, cut(100, 5)), attempt(2, cut(50, 10))]
        files = held(1, 0, 1) + held(2, 0)
        out = self.layout(both, cut(50, 10), files, try_number=3)
        self.assertEqual((out['old_files'], out['since']), (WITH_SAMPLE, 3))
        # A residual makes only what is missing: nothing can leave for it.
        out = self.layout(both, cut(50, 10, 4), files, try_number=3, kind='residual')
        self.assertFalse(out['original_datasets'])
        self.assertIn('cut differently', out['reason'])
        out = self.layout(both, cut(50, 10, 8), files, try_number=3, kind='residual')
        self.assertEqual(out['old_files'], BY_ROW)  # chunks 8 and 9 were never cut at 100

    def test_a_residual_is_not_the_attempt_repeated(self):
        attempts = [attempt(1, cut(100, 5)), attempt(2, cut(100, 5, 3), residual={'rows_residual': 2})]
        out = self.layout(attempts, cut(50, 10), held(1, 0, 1, 2) + held(2, 3, 4), try_number=3)
        self.assertEqual((out['old_files'], out['rows_of']), (BY_ROW, 1))
        self.assertEqual(self.rows, cut(100, 5))
        # An attempt of explicit rows from the middle of a file.
        out = self.layout([attempt(1, cut(100, 5, 3))], cut(50, 10), held(1, 3))
        self.assertEqual((out['old_files'], self.rows), (WITH_SAMPLE, cut(50, 10)))

    def test_an_attempt_whose_rows_cannot_be_known(self):
        gone = mock.patch('pcs.manifests.attempt_manifest', side_effect=manifests.ManifestUnavailable('sandbox gone'))
        with gone:
            out = self.layout([attempt(1)], cut(100, 5), held(1, 0))
            self.assertEqual((out['old_files'], out['reason']), (WITH_SAMPLE, 'attempt 1: sandbox gone'))
            self.assertFalse(self.layout([attempt(1)], cut(100, 5), held(1, 0), kind='residual')['original_datasets'])
        with mock.patch('pcs.manifests.attempt_manifest', return_value=(cut(100, 5), {})):
            self.assertEqual(self.layout([attempt(1)], cut(100, 5), held(1, 0))['old_files'], BY_ROW)
        # Files of a try no attempt records.
        self.assertEqual(self.layout([attempt(1, cut(100, 5))], cut(100, 5), held(2, 0), try_number=3)['old_files'],
                         WITH_SAMPLE)

    def test_event_service(self):
        rows = cut(100, 5)
        closes = held(1, 1, 2, stem='run001.6789012')
        out = self.layout([attempt(1, rows)], rows, closes, kind='event_service')
        self.assertEqual((out['original_datasets'], out['old_files'], out['since'], out['earlier_files']),
                         (True, WITH_SAMPLE, 2, 2))
        out = self.layout([attempt(1, rows)], rows, closes, kind='leftover')
        self.assertEqual((out['original_datasets'], out['old_files'], out['since'], self.held),
                         (True, NOTHING_LEAVES, 1, []))
        # An ordinary rerun after it: its files answer to no row.
        self.assertEqual(self.layout([attempt(1, rows)], rows, closes)['old_files'], WITH_SAMPLE)

    def test_datasets_of_its_own_keep_the_chunks_too(self):
        """The delivered record matches the tries by chunk number wherever
        they are."""
        apart = 'the jobs write to X, and the earlier RECO dataset is kept at Y'
        out = self.layout([attempt(1, cut(100, 5))], cut(50, 10), held(1, 0, 1), own_layout=apart)
        self.assertEqual((out['original_datasets'], out['datasets'], out['reason'], out['rows_of'], out['rows_of_task']),
                         (False, [], apart, 1, 40001))
        self.assertEqual((self.rows, self.held, 'old_files' in out), (cut(100, 5), [], False))
        self.assertIn('was 100 events', out['recut'])
        out = self.layout([attempt(1, cut(100, 5))], cut(100, 5), held(1, 0), own_layout=apart)
        self.assertEqual((out['reason'], 'rows_of' in out, 'old_files' in out), (apart, False, False))
        # No chunk to match: a sample of its own.
        both = [attempt(1, cut(100, 5)), attempt(2, cut(50, 10))]
        for attempts, more in ((both, {'try_number': 3}), ([attempt(1, cut(100, 5))], {'kind': 'event_service'})):
            files = held(1, 0, 1) + held(2, 0) * ('try_number' in more)
            out = self.layout(attempts, cut(50, 10), files, own_layout=apart, **more)
            self.assertEqual((out['original_datasets'], out['reason'], out['old_files'], out['since'], self.held),
                             (False, apart, WITH_SAMPLE, more.get('try_number', 2), []))
            self.assertTrue(out['unmatched'])
            self.assertEqual(self.rows, cut(50, 10))
        # What only adds replaces no sample.
        for kind in ('residual', 'leftover'):
            out = self.layout(both, cut(50, 10, 4), held(1, 0, 1) + held(2, 0), try_number=3, kind=kind, own_layout=apart)
            self.assertEqual((out['original_datasets'], out['reason'], 'old_files' in out), (False, apart, False))

    def test_a_residual_of_a_sample_made_again(self):
        rows = cut(100, 5)
        again = attempt(2, rows, rerun={'original_datasets': True, 'old_files': WITH_SAMPLE})
        out = self.layout([attempt(1, rows), again], cut(100, 5, 3),
                          held(1, 1, stem='run001.6789012') + held(1, 3) + held(2, 0, 1, 2), try_number=3, kind='residual')
        self.assertEqual((out['old_files'], out['since']), (BY_ROW, 2))
        # What is of the sample try 2 replaced is not a job's to take out.
        self.assertEqual({f.number for f in self.held}, {2})

    def test_a_trial_keeps_its_own(self):
        out = self.layout([attempt(1, cut(100, 5))], cut(100, 5), own_layout='a trial writes under its own root')
        self.assertEqual((out['original_datasets'], out['reason']),
                         (False, 'a trial writes under its own root'))

    def test_a_generated_sample_continues_without_a_start(self):
        self.layout([attempt(1, cut(100, 2))], cut(150, 2), held(1, 0), positions=False)
        self.assertEqual(manifests.format_rows(self.rows)[-1], f'{DIR}/run001,hepmc3.tree.root,100,0002')

    def test_a_run_generated_by_its_one_job_is_not_continued(self):
        def runs(size):
            return [manifests.Row(f'{DIR}/dis_run{r:03d}', 'hepmc3.tree.root', size, 0) for r in (1, 2)]
        out = self.layout([attempt(1, runs(100))], runs(250), held(1, 0, stem='dis_run001'), positions=False)
        self.assertEqual((out['old_files'], self.rows), (WITH_SAMPLE, runs(250)))


class Storage(unittest.TestCase):

    def test_only_a_lasting_rule_in_force_keeps_a_dataset(self):
        rules = [{'rse_expression': 'LANCASTER-XRD', 'expires_at': None, 'state': 'REPLICATING'},
                 {'rse_expression': 'JLAB-TAPE-SE', 'expires_at': None, 'state': 'STUCK'},
                 {'rse_expression': 'EIC-XRD', 'expires_at': None, 'state': 'SUSPENDED'},
                 {'rse_expression': 'BNL-XRD', 'expires_at': 'Fri, 01 Jan 2027 00:00:00 UTC', 'state': 'OK'}]
        self.assertEqual(lasting_storage(rules), (['JLAB-TAPE-SE', 'LANCASTER-XRD'], ['EIC-XRD (SUSPENDED)']))
        self.assertEqual(lasting_storage([]), ([], []))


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
        # An Event Service unit: its close carries the try.
        self.assertIn('name=run001.0007\n', self.run_block(EPICPROD_RECO_HANDOFF='/x', **{OUTPUT_TRY_ENV: '2'})[1])
        self.assertIn('name=run001.0007\n', self.run_block(**{OUTPUT_TRY_ENV: ''})[1])

    def test_a_rerun_is_named_as_the_readers_read_it(self):
        for number in ('2', '10'):
            code, out = self.run_block(**{OUTPUT_TRY_ENV: number})
            self.assertEqual(code, 0)
            name = re.search(r'name=(.*)', out).group(1)
            self.assertEqual(reco_row_try(f'{BASE}/{name}.eicrecon.edm4eic.root'),
                             (reco_row_key(reco(7)), int(number)))

    @unittest.skipUnless(shutil.which('jq'), 'no jq here')
    def test_an_event_service_units_handoff_carries_the_try(self):
        with open(os.path.join(ROOT, 'swf_epicprod', 'payload', 'run.sh')) as f:
            call = re.search(r'^ +jq -n --arg file.*?(?=\n +> )', f.read(), re.M | re.S).group(0)
        script = ('BASENAME=a/run001\nRECO_DIR=RECO/x\nMETADATA_JSON_RECO="{}"\nSTASH_RSE=B\nTASKNAME=t\n'
                  'EPICPROD_RECO_HANDOFF=/h\n' + call.rstrip(' \\'))
        for value in ('2', ''):
            done = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                  env={'PATH': os.environ['PATH'], OUTPUT_TRY_ENV: value})
            self.assertEqual(done.stderr, '')
            record = json.loads(done.stdout)
            self.assertEqual((record['name'], record['try']), ('run001', value))

    def test_a_value_that_is_not_a_later_try_stops_the_job(self):
        for bad in ('0', '1', '02', 'try2', '2 ', '-2'):
            code, out = self.run_block(**{OUTPUT_TRY_ENV: bad})
            self.assertEqual(code, 94, bad)
            self.assertNotIn('name=', out)
            self.assertIn('note=EPICPROD_SWITCH_OUTPUT_TRY', out)


if __name__ == '__main__':
    unittest.main()
