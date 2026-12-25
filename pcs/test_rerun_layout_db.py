"""The submission spec of a rerun (build_evgen_task_params), over real
task and attempt records: its own tryN datasets while the setting
rerun_original_datasets is off, the first try's datasets when it is on
(docs/EPICPROD_RETRIES.md, Where a rerun writes)."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from monitor_app.models import SysConfig
from pcs import earlier_tries, manifests
from pcs.commands import RERUN_ORIGINAL_DATASETS_KEY, build_evgen_task_params, next_attempt, sample_since
from pcs.models import (Campaign, Dataset, EvgenTag, PandaTasks, PhysicsCategory,
                        PhysicsTag, ProdConfig, ProdTask, RecoTag, SimuTag)
from pcs.replaced_copies import KEEP_ENV, summary
from pcs.services import ServiceError, prodtask_record_submission, prodtask_record_submission_failure
from swf_epicprod import evgen_es
from swf_epicprod.payload.replace_earlier import output_name

INPUT = '/EVGEN/DIS/NC/18x275/q2_1'
SWITCH = 'EPICPROD_SWITCH_OUTPUT_TRY'


class RerunSpecTest(TestCase):

    def setUp(self):
        # JLab Rucio: the files of each dataset, and none of any other.
        self.catalog = {INPUT: ['run001.hepmc3.tree.root']}
        files = patch('pcs.services.fetch_jlab_rucio_did_files', side_effect=self.files_of)
        files.start()
        self.addCleanup(files.stop)
        # PanDA: no task of these names.
        names = patch('pcs.services._panda_task_name_exists', return_value=False)
        names.start()
        self.addCleanup(names.stop)
        by = {'created_by': 'owner'}
        category, _ = PhysicsCategory.objects.get_or_create(
            digit=1, defaults={'name': 'Test', **by})
        campaign = Campaign.objects.create(name='26.12', **by)
        dataset = Dataset(
            detector_version='26.12.1', detector_config='epic_craterlake', campaign=campaign,
            physics_tag=PhysicsTag.objects.create(
                tag_number=7401, category=category,
                parameters={'beam_energy_electron': 18, 'beam_energy_hadron': 275}, **by),
            evgen_tag=EvgenTag.objects.create(tag_number=7401, **by),
            simu_tag=SimuTag.objects.create(tag_number=7401, **by),
            reco_tag=RecoTag.objects.create(tag_number=7401, **by),
            metadata={'rucio': {'matched': [{'did': f'epic:{INPUT}', 'stage': 'evgen'}]}}, **by)
        dataset.save()
        self.config = ProdConfig.objects.create(
            name='test-config', copy_reco=True, copy_full=False, copy_log=True, use_rucio=True,
            panda_site='BNL_OSG_PanDA_1', target_hours_per_job=2,
            container_image='/cvmfs/singularity.opensciencegrid.org/eicweb/eic_xl:26.12.1-stable',
            data={'events_per_job': 100}, **by)
        self.task = ProdTask.objects.create(
            name=dataset.composed_name, dataset=dataset, prod_config=self.config,
            campaign=campaign, **by)
        self.first = self.attempt(1, 40001)
        self.spec = build_evgen_task_params(self.task, panda_tasks=self.first)
        self.record(self.spec['csvRows'])

    def files_of(self, scope, name):
        if name not in self.catalog:
            raise ServiceError(f'DID not found in JLab Rucio: {scope}:{name}', status=404)
        return [{'name': f'{name}/{f}', 'events': 250} for f in self.catalog[name]]

    def attempt(self, number, jedi=None):
        return PandaTasks.objects.create(
            prod_task=self.task, try_number=number, jedi_task_id=jedi,
            task_name=f'{self.task.name}.try{number}' if number > 1 else self.task.name)

    def record(self, rows):
        self.first.metadata = {'manifest': manifests.make_record(
            manifests.parse_rows('\n'.join(rows)), 'submission'),
            'output_datasets': [{'dataset': f"epic:{o['dataset']}", 'created': True}
                                for o in self.spec['outputs']]}
        self.first.save()

    def rerun(self):
        return build_evgen_task_params(self.task, panda_tasks=self.second)

    def test_the_layouts(self):
        self.assertEqual(len(self.spec['csvRows']), 3)
        self.assertIsNone(self.spec['rerun'])
        self.assertNotIn(SWITCH, self.spec['env'])
        self.assertNotIn('TAG_PREFIX', self.spec['env'])
        self.second = self.attempt(2)

        off = self.rerun()
        self.assertEqual((off['env'].get(SWITCH), off['env']['TAG_PREFIX']), (None, 'try2'))
        self.assertFalse(off['rerun']['original_datasets'])
        # Read once, the setting is on the System page, off.
        self.assertIs(SysConfig.get_setting(RERUN_ORIGINAL_DATASETS_KEY), False)
        self.assertTrue(off['outputs'])
        self.assertNotEqual(off['outputs'], self.spec['outputs'])

        self.assertNotIn('replaces', off)
        self.assertNotIn(KEEP_ENV, off['env'])

        self.settings(on=True)
        on = self.rerun()
        self.assertEqual((on['env'][SWITCH], on['env'].get('TAG_PREFIX')), ('2', None))
        self.assertEqual((on['rerun']['try'], on['rerun']['original_datasets']), (2, True))
        self.assertEqual(on['outputs'], self.spec['outputs'])
        self.assertEqual(on['rerun']['datasets'],
                         [f"epic:{o['dataset']}" for o in on['outputs']])
        self.assertEqual(on['csvRows'], self.spec['csvRows'])

        self.config.data = {'events_per_job': 50}
        self.config.save()
        self.task.refresh_from_db()
        # Nothing delivered at 100 events a job: the new size it is.
        self.assertEqual(len(self.rerun()['csvRows']), 5)
        self.hold('run001.0000')
        again = self.rerun()
        self.assertEqual(again['csvRows'], self.spec['csvRows'])
        self.assertEqual((again['rerun']['rows_of'], list(again['replaces'])), (1, ['1']))

    def settings(self, on, **more):
        SysConfig.update_config({RERUN_ORIGINAL_DATASETS_KEY: on, **more})

    def hold(self, *names):
        """The RECO dataset holds these files; returns its path."""
        dataset = self.spec['outputs'][0]['dataset']
        self.catalog[dataset] = [f'{n}.eicrecon.edm4eic.root' for n in names]
        return dataset

    def test_each_row_lists_the_copies_it_replaces(self):
        self.settings(on=True)
        dataset = self.hold('run001.0000', 'run001.0000.p461', 'run001.0000.try2', 'run001.0002',
                            'notes')
        self.attempt(2, 40002).__class__.objects.filter(try_number=2).update(metadata=self.first.metadata)
        self.second = self.attempt(3)
        spec = self.rerun()
        self.assertEqual(spec['replaces'], {
            '1': [f'{dataset}/run001.0000{m}.eicrecon.edm4eic.root' for m in ('', '.p461', '.try2')],
            '3': [f'{dataset}/run001.0002.eicrecon.edm4eic.root']})
        self.assertEqual(spec['env'][KEEP_ENV], '172800')
        self.assertEqual(summary(spec, 2), {
            'try': 3, 'original_datasets': True, 'reason': 'the chunks are those of 2 earlier attempts',
            'old_files': 'row', 'earlier_files': 4, 'rows_of': None,
            'rows': 2, 'files': 4, 'keep_s': 172800, 'names': spec['replaces']['1'][:2]})
        # The list is the job's to check again: each name is of its row.
        for row, names in spec['replaces'].items():
            own = f"{dataset}/run001.{int(row) - 1:04d}.try3.eicrecon.edm4eic.root"
            self.assertTrue(all(output_name(n)[0] == output_name(own)[0] for n in names))

    def test_the_full_copies_are_listed_too(self):
        self.settings(on=True)
        self.config.copy_full = True
        self.config.save()
        self.task = ProdTask.objects.get(pk=self.task.pk)
        self.spec = build_evgen_task_params(self.task, panda_tasks=self.first)
        self.record(self.spec['csvRows'])
        reco, full = (next(o['dataset'] for o in self.spec['outputs'] if o['level'] == level)
                      for level in ('RECO', 'FULL'))
        # A file of the rerun's own try, as a job's first attempt leaves one.
        self.catalog[reco] = [f'run001.0001{m}.eicrecon.edm4eic.root' for m in ('', '.try2', '.try3')]
        self.catalog[full] = [f'run001.0001{m}.edm4hep.root' for m in ('', '.try2')]
        self.second = self.attempt(2)
        self.assertEqual(self.rerun()['replaces'], {
            '2': [f'{full}/run001.0001.edm4hep.root', f'{reco}/run001.0001.eicrecon.edm4eic.root']})

    def test_the_preview_takes_the_number_submission_would(self):
        with patch('pcs.services._panda_task_name_exists', side_effect=lambda name: name.endswith('.try2')):
            self.assertEqual(next_attempt(self.task).try_number, 2)  # off: nothing asked of PanDA
            self.settings(on=True)
            self.assertEqual(next_attempt(self.task).try_number, 3)

    def test_a_dataset_that_is_gone_or_not_the_tasks(self):
        self.settings(on=True)
        self.second = self.attempt(2)
        self.assertEqual(self.rerun()['replaces'], {})
        self.hold('run001.0000')
        self.first.metadata = dict(self.first.metadata, output_datasets=[])
        self.first.save()
        self.assertEqual(self.rerun()['replaces'], {})

    def test_an_unreadable_listing_refuses_the_spec(self):
        self.settings(on=True)
        self.second = self.attempt(2)

        def unreachable(scope, name):
            if name.startswith('/RECO'):
                raise ServiceError('Could not reach JLab Rucio', status=502)
            return self.files_of(scope, name)
        with patch('pcs.services.fetch_jlab_rucio_did_files', side_effect=unreachable), \
                self.assertRaisesRegex(ServiceError, 'Could not reach'):
            self.rerun()

    def test_how_long_a_copy_is_kept(self):
        self.second = self.attempt(2)
        self.settings(True, rerun_replaced_keep_hours=0)
        self.assertEqual(self.rerun()['env'][KEEP_ENV], '0')
        for bad in (-1, 'two days', True, None):
            self.settings(True, rerun_replaced_keep_hours=bad)
            with self.assertRaisesRegex(ValueError, 'not a number of hours'):
                self.rerun()

    def test_the_previews(self):
        user = get_user_model().objects.create_user('operator', password='x', is_staff=True)
        client = APIClient()
        client.force_authenticate(user)
        base = f'/pcs/api/prod-tasks/{self.task.name}/'
        dataset = self.hold('run001.0000', 'run001.0001')
        with patch('pcs.commands.build_evgen_task_params') as build:
            off = client.get(base + 'rerun-entire-preview/')
            build.assert_not_called()
        self.assertEqual((off.status_code, off.json()['original_datasets'], off.json()['files']), (200, False, 0))

        self.settings(on=True)
        entire = client.get(base + 'rerun-entire-preview/').json()
        self.assertEqual((entire['try'], entire['rows'], entire['files']), (2, 2, 2))
        self.assertEqual(PandaTasks.objects.count(), 1)  # a preview allocates nothing

        self.task.overrides = {'outputs': [{'stage': 'RECO', 'did': f'epic:{dataset}'}]}
        self.task.panda_task_id = 40001
        self.task.save()
        ghost = f'{dataset}/run001.0001.eicrecon.edm4eic.root'
        with patch('pcs.services.fetch_jlab_rucio_dataset_arrival', return_value=[]), \
                patch('pcs.services.fetch_jlab_rucio_unarrived_files', return_value={ghost}), \
                patch('pcs.residual_exclusions.preview', return_value={}):
            residual = client.get(base + 'residual-preview/').json()
        self.assertEqual((residual['rows_total'], residual['rows_residual']), (3, 2))
        self.assertEqual((residual['rerun']['files'], residual['rerun']['names']), (1, [ghost]))

        self.config.data = {'events_per_job': 50}
        self.config.save()
        recut = client.get(base + 'rerun-entire-preview/').json()
        self.assertEqual((recut['rows_of'], recut['files']), (1, 2))

    def event_service(self, **more):
        return dict(evgen_es.event_service(self.task, {'dataset': f'epic:{INPUT}', 'files': [
            {'lfn': 'run001.hepmc3.tree.root', 'events': 250}]}), **more)

    def test_event_service_after_ordinary_jobs_and_back(self):
        self.settings(on=True)
        dataset = self.hold('run001.0000', 'run001.0001')
        self.task.overrides = {'event_service': self.event_service()}
        self.second = self.attempt(2)
        spec = self.rerun()
        self.assertEqual((spec['env'][SWITCH], spec['env'].get('TAG_PREFIX')), ('2', None))
        self.assertEqual(spec['outputs'][0]['dataset'], dataset)
        rerun = spec['rerun']
        self.assertEqual((rerun['old_files'], rerun['since'], rerun['earlier_files'], rerun['covers']),
                         ('sample', 2, 2, {'run001.hepmc3.tree.root': 250}))
        self.assertNotIn('replaces', spec)
        told = summary(spec)
        self.assertEqual((told['old_files'], told['earlier_files'], told['files']), ('sample', 2, 0))

        prodtask_record_submission(task=self.task, jedi_task_id=40002, panda_tasks_id=self.second.pk,
                                   manifest_rows=spec['csvRows'], rerun=rerun)
        self.second.refresh_from_db()
        self.assertEqual(self.second.metadata['rerun']['old_files'], 'sample')
        self.assertNotIn('datasets', self.second.metadata['rerun'])
        task = ProdTask.objects.get(pk=self.task.pk)
        self.assertEqual(sample_since(task), 2)
        self.assertEqual(list(earlier_tries.tasks_with_earlier_tries()), [task])

        # Its left-over events, and the old files still there.
        self.hold('run001.0000', 'run001.0001', 'run001.6789012.0000.try2')
        third = self.attempt(3)
        third.metadata = {'event_service': self.event_service(
            events=50, events_per_file=50, file_events={'run001.hepmc3.tree.root': 50}, input_offset=200)}
        left = build_evgen_task_params(ProdTask.objects.get(pk=self.task.pk), panda_tasks=third)
        self.assertEqual((left['env'][SWITCH], left['rerun']['old_files'], left['rerun']['since']), ('3', 'none', 2))
        self.assertEqual(left['outputs'][0]['dataset'], dataset)
        self.assertNotIn('replaces', left)

        # The whole sample by ordinary jobs again.
        task = ProdTask.objects.get(pk=self.task.pk)
        task.overrides = {}
        back = build_evgen_task_params(task, panda_tasks=third.__class__(prod_task=task, try_number=3, task_name='x'))
        self.assertEqual((back['rerun']['old_files'], back['rerun']['since'], back['rerun']['earlier_files']),
                         ('sample', 3, 3))
        self.assertEqual(back['outputs'][0]['dataset'], dataset)

    def test_a_failed_submission_keeps_its_datasets(self):
        self.settings(on=True)
        self.first.delete()
        failed = self.attempt(1)
        prodtask_record_submission_failure(
            task=self.task, panda_tasks_id=failed.pk, reason='kernel exited rc=1',
            output_datasets=[{'dataset': f"epic:{self.spec['outputs'][0]['dataset']}", 'created': True}])
        self.second = self.attempt(2)
        self.assertEqual(self.rerun()['rerun']['datasets'], [f"epic:{self.spec['outputs'][0]['dataset']}"])

    def test_the_attempt_records_the_counts(self):
        second = self.attempt(2)
        prodtask_record_submission(task=self.task, jedi_task_id=40002, panda_tasks_id=second.pk,
                                   replaces={'rows': 2, 'files': 4, 'keep_s': 172800, 'names': ['x']})
        second.refresh_from_db()
        self.assertEqual(second.metadata['replaces'], {'rows': 2, 'files': 4, 'keep_s': 172800})
