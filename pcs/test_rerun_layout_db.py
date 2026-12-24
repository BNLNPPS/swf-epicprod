"""The submission spec of a rerun (build_evgen_task_params), over real
task and attempt records: its own tryN datasets while the setting
rerun_original_datasets is off, the first try's datasets when it is on
(docs/EPICPROD_RETRIES.md, Where a rerun writes)."""

from unittest.mock import patch

from django.test import TestCase

from monitor_app.models import SysConfig
from pcs import manifests
from pcs.commands import RERUN_ORIGINAL_DATASETS_KEY, build_evgen_task_params
from pcs.models import (Campaign, Dataset, EvgenTag, PandaTasks, PhysicsCategory,
                        PhysicsTag, ProdConfig, ProdTask, RecoTag, SimuTag)

INPUT = '/EVGEN/DIS/NC/18x275/q2_1'
SWITCH = 'EPICPROD_SWITCH_OUTPUT_TRY'


class RerunSpecTest(TestCase):

    def setUp(self):
        files = patch('pcs.services.fetch_jlab_rucio_did_files', return_value=[
            {'name': f'{INPUT}/run001.hepmc3.tree.root', 'events': 250}])
        files.start()
        self.addCleanup(files.stop)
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

        with patch.object(SysConfig, 'get_setting', return_value=True):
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
            with self.assertRaisesRegex(ValueError, 'keeps the chunks of the tries before it'):
                self.rerun()
