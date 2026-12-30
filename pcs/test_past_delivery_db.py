"""PostgreSQL tests of one record per delivered output: the past-campaign
import registers a listed dataset on the edition its production was taken in
as, and pcs.edition_repair folds the second records an earlier import made.
The import runs for real, on index files the tests write."""
import os
import tempfile
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from pcs import services
from pcs.edition_repair import (apply_fold_misread, apply_fold_unrecorded,
                                plan_fold_misread, plan_fold_unrecorded)
from pcs.models import (Campaign, Dataset, EvgenTag, PandaTasks, PhysicsCategory,
                        PhysicsConfig, PhysicsTag, ProdRequest, ProdTask, Questionnaire,
                        RecoTag, SimuTag)

RELEASE = '26.07.1'
CONFIG = 'epic_craterlake'
TAIL = 'DIS/BeAGLE1.03.02-3.1/eHe3/9x166/q2_1to10'
DID = f'epic:/RECO/{RELEASE}/{CONFIG}/{TAIL}'
TASK = f'group.EIC.{RELEASE}.{CONFIG}.' + TAIL.replace('/', '.')
UNNAMED = f'epic:/RECO/{RELEASE}/{CONFIG}/DIS/NC/10x275/minQ2=10'


class PastDeliveryFixture(TestCase):
    def setUp(self):
        for digit, name in ((1, 'Single'), (2, 'DIS'), (5, 'Exclusive')):
            PhysicsCategory.objects.get_or_create(
                digit=digit, defaults={'name': name, 'created_by': 'owner'})
        # The import's anchors, the lowest tag of each kind.
        PhysicsTag.objects.create(tag_number=1001, created_by='owner',
                                  category=PhysicsCategory.objects.get(digit=1),
                                  parameters={'process': 'SINGLE'})
        self.e1 = self.evgen(1, 'pythia8', '8.310')
        SimuTag.objects.create(tag_number=1, created_by='owner')
        RecoTag.objects.create(tag_number=1, created_by='owner')
        self.beagle = self.evgen(53, 'BeAGLE', '1.03.02-3.1')
        self.campaign = Campaign.objects.create(name='26.07', lifecycle='past',
                                                created_by='owner')
        Campaign.objects.create(name='26.12', lifecycle='current', created_by='owner')
        for state, number in (('pcs_next_evgen', 100), ('pcs_next_simu', 100),
                              ('pcs_next_reco', 100), ('pcs_next_physics', 400)):
            self.allocate_from(state, number)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def allocate_from(self, key, number):
        from monitor_app.models import PersistentState
        state, _ = PersistentState.objects.get_or_create(id=1, defaults={'state_data': {}})
        state.state_data = dict(state.state_data or {}, **{key: number})
        state.save()

    def evgen(self, number, generator, version):
        return EvgenTag.objects.create(
            tag_number=number, created_by='owner',
            parameters={'generator': generator, 'generator_version': version})

    def import_index(self, *dids, files=10):
        """One nightly import of an index that lists ``dids``."""
        for stage in ('FULL', 'RECO'):
            mine = [d for d in dids if d.startswith(f'epic:/{stage}/')]
            folder = os.path.join(self.dir.name, 'docs', stage, RELEASE)
            os.makedirs(folder, exist_ok=True)
            os.makedirs(os.path.join(self.dir.name, 'docs', '_data'), exist_ok=True)
            with open(os.path.join(self.dir.name, 'docs', '_data',
                                   f'{stage.lower()}_content.yml'), 'w') as f:
                f.write(f'- text: {RELEASE}\n' if mine else '[]\n')
            with open(os.path.join(folder, 'index.md'), 'w') as f:
                for did in mine:
                    f.write(f'=== {did} ===\n'
                            f'  RSE: BNL-XRD   Files: {files}/{files} (complete)\n'
                            f'  Total Size: 2.0 GB ({files} files)\n\n')
        summary = services.import_epic_prod_past_campaigns(
            epic_prod_path=self.dir.name, created_by='nightly')
        self.assertEqual(summary['errors'], [])
        return summary

    def edition(self, did=DID, source=None, evgen=None, status='submitted', name=None,
                metadata=None, reco=None):
        """A working edition of the configuration ``did`` derives, with its task."""
        tail = did.split(CONFIG + '/', 1)[1]
        physics, _ = services.find_or_create_physics_tag(
            services.derive_physics(tail, beam=''), created_by='owner')
        simu, pair = services.campaign_stage_tags(RELEASE, created_by='owner')
        ds = Dataset(dataset_name=name or TASK, detector_version=RELEASE,
                     detector_config=CONFIG, campaign=self.campaign,
                     physics_tag=physics, evgen_tag=evgen or self.beagle, simu_tag=simu,
                     reco_tag=reco or pair, created_by='sweep',
                     metadata=dict(metadata or {}, **({'source': source} if source else {})))
        ds.save()
        task = ProdTask.objects.create(
            name=ds.dataset_name, dataset=ds, status=status, campaign=self.campaign,
            prod_config=services._ensure_csvimport_anchors()[4], created_by='sweep')
        return ds, task

    def taken_in(self, **kw):
        return self.edition(source={'kind': 'panda_taskname', 'location': TASK}, **kw)

    def outputs(self, task):
        return [o['did'] for o in
                (ProdTask.objects.get(pk=task.pk).overrides or {}).get('outputs') or []]

    def past_rows(self):
        return Dataset.objects.filter(dataset_name__startswith='past.')


class ImportTests(PastDeliveryFixture):
    def test_new_row_takes_the_generator_its_path_names(self):
        self.import_index(DID, UNNAMED)
        tags = {d.metadata['source']['location']: d.evgen_tag for d in self.past_rows()}
        self.assertEqual(tags[DID], self.beagle)
        self.assertEqual(tags[UNNAMED].parameters['generator'], services.UNRECORDED)

    def test_delivery_of_an_edition_taken_in_from_panda_makes_no_row(self):
        ds, task = self.taken_in()
        config = ds.physics_config_id
        for files in (10, 12):
            self.import_index(DID, files=files)
            ds.refresh_from_db()
            self.assertFalse(self.past_rows().exists())
            self.assertEqual(self.outputs(task), [DID])
            self.assertEqual((ds.metadata['source']['location'], ds.file_count),
                             (DID, files))
            self.assertEqual(ds.metadata['past_output']['alternate_paths'], [TASK])
            self.assertEqual(ds.physics_config_id, config)

    def test_edition_is_found_by_configuration_not_tag_label(self):
        """Two tags can record one generator; the import takes the lower."""
        _ds, task = self.taken_in(evgen=self.evgen(70, 'BeAGLE', '1.03.02-3.1'))
        self.import_index(DID)
        self.assertFalse(self.past_rows().exists())
        self.assertEqual(self.outputs(task), [DID])

    def test_edition_composed_in_pcs_keeps_its_source(self):
        """Its source is the EVGEN input submission reads. The listing keeps
        a row of its own, told apart by the unrecorded tag."""
        for source in ({'kind': 'csv_manifest', 'location': f'/cache/eic/EPIC/EVGEN/{TAIL}'},
                       None):
            with self.subTest(source=source):
                ds, _task = self.edition(source=source, name=f'composed-{bool(source)}')
                self.import_index(DID)
                ds.refresh_from_db()
                self.assertEqual((ds.metadata or {}).get('source'), source)
                row = self.past_rows().get()
                self.assertEqual(row.evgen_tag.parameters['generator'], services.UNRECORDED)
                self.assertNotEqual(row.composed_name, ds.composed_name)
                for d in (row, ds):
                    ProdTask.objects.filter(dataset=d).delete()
                    d.delete()

    def test_what_is_not_the_delivered_edition(self):
        full_reco, _ = RecoTag.objects.get_or_create(
            tag_number=0, defaults={'created_by': 'owner', 'status': 'locked'})
        cases = {
            'trial': {'metadata': {'trial': 1}},
            'production sample': {'metadata': {'production_sample': {'source': 'x'}}},
            'FULL edition': {'reco': full_reco},
            'only a past-output task': {'status': 'past_output'},
        }
        for name, kw in cases.items():
            with self.subTest(name):
                ds, task = self.taken_in(**kw)
                probe = Dataset(physics_tag=ds.physics_tag, detector_version=RELEASE,
                                detector_config=CONFIG,
                                metadata={'source': {'location': DID}})
                self.assertIsNone(services.delivered_edition(
                    probe, campaign=self.campaign, stage='RECO'))
                task.delete()
                ds.delete()

    def test_two_candidates_are_not_chosen_between(self):
        ds, _ = self.taken_in()
        self.taken_in(evgen=self.evgen(70, 'BeAGLE', '1.03.02-3.1'), name='second')
        probe = Dataset(physics_tag=ds.physics_tag, detector_version=RELEASE,
                        detector_config=CONFIG, metadata={'source': {'location': DID}})
        self.assertIsNone(services.delivered_edition(
            probe, campaign=self.campaign, stage='RECO'))

    def test_an_edition_owns_every_dataset_it_was_delivered_as(self):
        _ds, task = self.taken_in()
        second = DID.replace(f'{CONFIG}/', f'{CONFIG}/try2/')
        for _night in range(2):
            self.import_index(DID, second)
            self.assertFalse(self.past_rows().exists())
            owners = services._output_owner_names(self.campaign)
            self.assertEqual({owners[DID], owners[second]}, {task.name})
            self.assertEqual(sorted(self.outputs(task)), sorted([DID, second]))


class FoldTests(PastDeliveryFixture):
    """The state the September 2026 imports left: the edition with the task,
    and a past-output edition on the unrecorded tag holding its output."""

    def setUp(self):
        super().setUp()
        self.ds, self.task = self.taken_in()
        self.row = Dataset(
            dataset_name='past.RECO.26.07.1.0123456789ab', detector_version=RELEASE,
            detector_config=CONFIG, campaign=self.campaign,
            physics_tag=self.ds.physics_tag, evgen_tag=services.evgen_unrecorded_tag(),
            simu_tag=self.ds.simu_tag, reco_tag=self.ds.reco_tag, file_count=10,
            data_size=99, created_by='nightly',
            metadata={'stage': 'reco', 'source': {'kind': 'rucio_did', 'location': DID},
                      'past_output': {'stage': 'RECO', 'version': RELEASE, 'rses': []}})
        self.row.save()
        self.past_task = ProdTask.objects.create(
            name=self.row.dataset_name, dataset=self.row, status='past_output',
            campaign=self.campaign, prod_config=self.task.prod_config, created_by='nightly',
            overrides={'outputs': [{'did': DID, 'stage': 'RECO', 'file_count': 10}]})
        self.pc = self.ds.physics_config.label
        self.assertEqual(self.row.physics_config, self.ds.physics_config)

    def fold(self, **kw):
        return apply_fold_unrecorded(
            [self.pc], **dict(dict(actor='owner', reason='one output, one record',
                                   expect_editions=1), **kw))

    def assert_nothing_written(self):
        self.assertTrue(Dataset.objects.filter(pk=self.row.pk).exists())
        self.assertEqual(self.outputs(self.past_task), [DID])
        self.assertEqual(self.outputs(self.task), [])
        self.assertNotIn('fold', Dataset.objects.get(pk=self.ds.pk).metadata)

    def test_fold_leaves_one_edition_and_the_next_import_keeps_it(self):
        former = self.row.composed_name
        request = ProdRequest.objects.create(
            data={'physics_config_anchor': former}, created_by='owner')
        self.fold()
        for _night in range(2):
            self.assertEqual(list(Dataset.objects.filter(physics_config__label=self.pc)),
                             [self.ds])
            self.assertEqual(self.outputs(self.task), [DID])
            self.assertFalse(ProdTask.objects.filter(pk=self.past_task.pk).exists())
            self.assertEqual(services._output_owner_names(self.campaign)[DID],
                             self.task.name)
            self.assertEqual(services.resolve_dataset(former), self.ds)
            self.import_index(DID)
        self.ds.refresh_from_db()
        self.assertEqual((self.ds.evgen_tag, self.ds.file_count), (self.beagle, 10))
        folded = self.ds.metadata['fold'][-1]
        self.assertEqual((folded['by'], folded['folded']['composed_name'],
                          folded['folded']['tasks'][0]['outputs'][0]['did']),
                         ('owner', former, DID))
        request.refresh_from_db()
        self.assertEqual(request.data['physics_config_anchor'], self.ds.composed_name)

    def test_other_paths_of_the_folded_edition_come_along(self):
        other = DID.replace(f'{CONFIG}/', f'{CONFIG}/try2/')
        self.row.metadata['past_output']['alternate_paths'] = [other]
        self.row.save()
        self.fold()
        self.ds.refresh_from_db()
        self.assertEqual(self.ds.metadata['past_output']['alternate_paths'], [TASK, other])
        self.assertEqual(services._output_owner_names(self.campaign)[other], self.task.name)

    def test_refusals_write_nothing(self):
        for name, kw in {'count': {'expect_editions': 2}, 'actor': {'actor': ''},
                         'reason': {'reason': ''}}.items():
            with self.subTest(name), self.assertRaises(ValidationError):
                self.fold(**kw)
            self.assert_nothing_written()

    def test_a_task_with_attempts_is_not_deleted(self):
        PandaTasks.objects.create(prod_task=self.past_task, task_name='t', jedi_task_id=1)
        with self.assertRaises(ValidationError):
            self.fold()
        self.assert_nothing_written()

    def test_the_tag_that_stays_must_record_the_generator(self):
        """An edition on the e1 placeholder joins the configuration by its
        path; its tag names another generator."""
        Dataset.objects.filter(pk=self.ds.pk).update(evgen_tag=self.e1)
        self.assertIn('e1 on edition', plan_fold_unrecorded([self.pc])[0]['problems'][0])
        with self.assertRaises(ValidationError):
            self.fold()
        self.assert_nothing_written()

    def test_the_only_record_of_an_output_is_not_folded(self):
        self.task.delete()
        self.ds.delete()
        self.assertEqual(plan_fold_unrecorded([self.pc]), [])

    def test_command_writes_only_with_apply(self):
        out = StringIO()
        call_command('pcs_fold_unrecorded', stdout=out)
        self.assertIn(self.row.composed_name, out.getvalue())
        self.assertIn('nothing written', out.getvalue())
        self.assert_nothing_written()
        with self.assertRaises(CommandError):
            call_command('pcs_fold_unrecorded', apply=True, expect_editions=1,
                         actor='owner', reason='r', stdout=out)
        self.assert_nothing_written()
        call_command('pcs_fold_unrecorded', pcs=[self.pc], apply=True, expect_editions=1,
                     actor='owner', reason='r', stdout=out)
        self.assertFalse(Dataset.objects.filter(pk=self.row.pk).exists())


DEMP_DID = f'epic:/RECO/{RELEASE}/{CONFIG}/EXCLUSIVE/DEMP/DEMPgen-1.2.5/9x275/q2_3_10/pi+'
DEMP_TASK = f'group.EIC.{RELEASE}.{CONFIG}.EXCLUSIVE.DEMP.DEMPgen-1.2.5.9x275.q2_3_10.pi_plus'


class FoldMisreadTests(PastDeliveryFixture):
    """A task taken in without its final state and on a truncated generator
    version, and the past-output edition the import then made beside it."""

    def setUp(self):
        super().setUp()
        params = services.derive_physics('EXCLUSIVE/DEMP/DEMPgen-1.2.5/9x275/q2_3_10', beam='')
        misread = PhysicsTag.objects.create(
            tag_number=5390, category=PhysicsCategory.objects.get(digit=5),
            parameters=params, created_by='sweep')
        self.truncated = self.evgen(58, 'DEMPgen', '1.2')
        self.ds, self.task = self.edition(
            did=DEMP_DID, name=DEMP_TASK, evgen=self.truncated,
            source={'kind': 'panda_taskname', 'location': DEMP_TASK})
        self.ds.physics_tag = misread
        self.ds.save()
        PandaTasks.objects.create(prod_task=self.task, task_name=DEMP_TASK, jedi_task_id=38964)
        self.import_index(DEMP_DID, files=331)
        self.row = self.past_rows().get()
        self.past_task = ProdTask.objects.get(dataset=self.row)
        self.pair = (self.ds.physics_config.label, self.row.physics_config.label)
        self.assertNotEqual(*self.pair)

    def fold(self, pair=None, **kw):
        return apply_fold_misread([pair or self.pair], **dict(
            dict(actor='owner', reason='one sample, one configuration'), **kw))

    def assert_refused(self, text, pair=None, **kw):
        with self.assertRaises(ValidationError) as caught:
            self.fold(pair, **kw)
        self.assertIn(text, ' '.join(caught.exception.messages))
        self.assertTrue(Dataset.objects.filter(pk=self.row.pk).exists())
        self.assertEqual(self.outputs(self.past_task), [DEMP_DID])
        self.assertEqual(self.outputs(self.task), [])
        self.assertEqual(set(PhysicsConfig.objects.filter(label__in=self.pair)
                             .values_list('lifecycle', flat=True)), {'active'})

    def test_task_and_output_end_on_the_configuration_that_stays(self):
        former, name = self.ds.composed_name, self.row.composed_name
        PhysicsConfig.objects.filter(label=self.pair[0]).update(requestors=['EDT'])
        anchored = ProdRequest.objects.create(
            data={'physics_config_anchor': former}, created_by='owner')
        both, one = (Questionnaire.objects.create(
            content_hash=str(len(pks)), created_by='owner', submitted_at=timezone.now(),
            data={'prod_matches': [{'task_id': pk, 'status': 'accepted'} for pk in pks]})
            for pks in ((self.past_task.pk, self.task.pk), (self.past_task.pk,)))
        self.fold(retire_evgen=['e58'])
        for _night in range(2):
            self.ds.refresh_from_db()
            self.assertEqual(list(Dataset.objects.filter(physics_config__label=self.pair[1])),
                             [self.ds])
            self.assertEqual((self.ds.composed_name, self.ds.file_count), (name, 331))
            self.assertEqual(self.ds.evgen_tag.parameters['generator_version'], '1.2.5')
            self.assertFalse(self.past_rows().exists())
            self.assertEqual(self.outputs(self.task), [DEMP_DID])
            self.assertEqual(services._output_owner_names(self.campaign)[DEMP_DID],
                             self.task.name)
            self.assertEqual(services.resolve_dataset(former), self.ds)
            self.import_index(DEMP_DID, files=331)
        self.assertEqual(self.task.panda_tasks.get().jedi_task_id, 38964)
        old, kept = (PhysicsConfig.objects.get(label=label) for label in self.pair)
        self.assertEqual((old.lifecycle, old.superseded_by, kept.requestors),
                         ('superseded', kept, ['EDT']))
        self.truncated.refresh_from_db()
        self.assertEqual(self.truncated.lifecycle, 'retired')
        self.assertEqual(self.ds.metadata['fold'][-1]['folded']['composed_name'], name)
        for request in (anchored, both, one):
            request.refresh_from_db()
        self.assertEqual(anchored.data['physics_config_anchor'], name)
        for request in (both, one):
            self.assertEqual([m['task_id'] for m in request.data['prod_matches']],
                             [self.task.pk])

    def test_a_pair_the_names_do_not_prove_is_refused(self):
        Dataset.objects.filter(pk=self.ds.pk).update(metadata=dict(
            self.ds.metadata, source={'kind': 'panda_taskname',
                                      'location': DEMP_TASK.replace('pi_plus', 'pi_minus')}))
        self.assert_refused('does not derive p')
        Dataset.objects.filter(pk=self.ds.pk).update(metadata=dict(
            self.ds.metadata, source={'kind': 'panda_taskname',
                                      'location': DEMP_TASK.replace('1.2.5', '1.2.4')}))
        self.assert_refused('does not derive e')

    def test_what_else_would_be_lost_is_refused(self):
        self.campaign.data = {'plan': {self.pair[0]: {'disposition': 'include'}}}
        self.campaign.save()
        self.assert_refused('is on the plan of 26.07')
        self.campaign.data = {'plan': {self.pair[1]: {'disposition': 'defer'}}}
        self.campaign.save()
        self.assertEqual(plan_fold_misread([self.pair])[0]['problems'], [])
        self.assert_refused('working tasks', pair=self.pair[::-1])
        self.assert_refused('acting person', actor='')
        other, _task = self.edition(evgen=self.truncated)
        self.assert_refused('still on 1 editions', retire_evgen=['e58'])
        PandaTasks.objects.create(prod_task=self.past_task, task_name='t', jedi_task_id=1)
        self.assert_refused('has PanDA attempts')

    def test_command_writes_only_with_apply(self):
        out, pair = StringIO(), '='.join(self.pair)
        call_command('pcs_fold_misread', pairs=[pair], stdout=out)
        self.assertIn('nothing written', out.getvalue())
        self.assertTrue(Dataset.objects.filter(pk=self.row.pk).exists())
        for kw in ({'pairs': [pair]}, {'pairs': ['pc1'], 'actor': 'o', 'reason': 'r'}):
            with self.assertRaises(CommandError):
                call_command('pcs_fold_misread', apply=True, stdout=out, **kw)
        call_command('pcs_fold_misread', pairs=[pair], apply=True, actor='owner',
                     reason='r', retire_evgen=['e58'], stdout=out)
        self.assertIn('1 pairs folded, e58 retired', out.getvalue())
        self.assertFalse(Dataset.objects.filter(pk=self.row.pk).exists())
