"""PostgreSQL integration tests for instancing against the target
campaign's plan (pcs.instancing, pcs.plan_dispositions): an applied
retire or defer creates nothing, an applied include creates the edition
with the row's target and priority, a row awaiting a decision is held
back and picked up by a later run, and a campaign with no plan mints as
before. The derivation is patched so each physics tag is one
configuration; everything else (Dataset.save, ensure_physics_config, the
plan and expected-events services, the action stream) runs for real."""

import itertools
import threading
import time
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase

from ai.models import Proposal
from pcs.instancing import (execute_campaign_instancing,
                            plan_campaign_instancing)
from pcs.models import (Campaign, Dataset, EvgenTag, PhysicsCategory,
                        PhysicsTag, ProdConfig, ProdTask, RecoTag, SimuTag)
from pcs.services import ServiceError, campaign_plan_entries_set

SOURCE, TARGET = '26.07', '26.12'

#: Tag numbers unique across the module (the permanence guards forbid
#: reusing an issued number).
NUMBERS = itertools.count(7501)


def fake_key(dataset):
    evgen = ('gen', '', '', '')
    return {'key': (dataset.physics_tag.tag_label, evgen, '', ''),
            'evgen': evgen, 'evgen_source': 'test', 'sample': '',
            'resolved': True}


class PlanFixture:
    """Two continuing configurations in the source campaign, and the
    helpers to decide or propose their rows in the target's plan."""

    def setUp(self):
        # The release's image is published, wherever the tests run; the
        # tests of an unpublished image say so themselves.
        published = patch('pcs.services.standard_prodconfig_image_present',
                          lambda release: True)
        published.start()
        self.addCleanup(published.stop)
        with patch('pcs.physics_config.physics_config_key', fake_key):
            self.source = Campaign.objects.create(name=SOURCE, created_by='owner')
            category, _ = PhysicsCategory.objects.get_or_create(
                digit=1, defaults={'name': 'Test', 'created_by': 'owner'})
            self.category = category
            self.e = EvgenTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
            self.s = SimuTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
            self.r = RecoTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
            self.config = ProdConfig.objects.create(name='test-config', created_by='owner')
            self.a = self.configuration()
            self.b = self.configuration()

    def configuration(self, propagation='continue', priority=3):
        """One configuration with a working edition in the source
        campaign; returns its source edition."""
        tag = PhysicsTag.objects.create(tag_number=next(NUMBERS),
                                        category=self.category, created_by='owner')
        ds = Dataset(detector_version=SOURCE, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=tag, evgen_tag=self.e,
                     simu_tag=self.s, reco_tag=self.r, propagation=propagation,
                     created_by='owner')
        ds.save()
        ProdTask.objects.create(name=ds.composed_name, status='submitted',
                                dataset=ds, prod_config=self.config,
                                campaign=self.source, priority=priority,
                                created_by='owner')
        return ds

    def label(self, ds):
        return Dataset.objects.get(pk=ds.pk).physics_config.label

    def apply(self, ds, disposition, target=None, priority=None):
        campaign_plan_entries_set(
            TARGET, {self.label(ds): {'disposition': disposition,
                                      'target_events': target,
                                      'priority': priority}},
            'test decision', changed_by='owner')

    def propose(self, ds, status='proposed'):
        return Proposal.objects.create(
            action='campaign_plan', subject_type='physics_config',
            subject_key=self.label(ds), counterpart_key=TARGET,
            payload={'disposition': 'include'}, comment='test',
            proposer='test', input_hash=f'h{ds.pk}{status}', status=status,
            created_by='test')

    def classes(self):
        plan = plan_campaign_instancing(SOURCE, TARGET)
        by_source = {}
        for cls in ('merge', 'aligned', 'mint', 'no_context', 'name_collision',
                    'hold', 'final', 'undecided', 'unresolved', 'conflict'):
            for item in plan[cls]:
                by_source[item['source_editions'][0]] = (cls, item)
        return plan, by_source

    def cls(self, ds):
        return self.classes()[1][ds.composed_name][0]

    def target_editions(self):
        return Dataset.objects.filter(campaign__name=TARGET)


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class InstancingPlanTests(PlanFixture, TestCase):
    def test_no_plan_mints_as_before(self):
        plan, by_source = self.classes()
        self.assertEqual({self.cls(self.a), self.cls(self.b)}, {'mint'})
        self.assertNotIn('by_plan', by_source[self.a.composed_name][1])
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['minted']), 2)
        self.assertEqual(result['summary']['plan_targets_set'], 0)
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        self.assertEqual((task.status, task.priority), ('draft', 3))  # carried
        self.assertIsNone(task.dataset.expected_events)

    def test_applied_retire_and_defer_create_nothing(self):
        self.apply(self.a, 'retire')
        self.apply(self.b, 'defer')
        plan, by_source = self.classes()
        self.assertEqual(self.cls(self.a), 'final')
        self.assertEqual(self.cls(self.b), 'hold')
        self.assertTrue(by_source[self.a.composed_name][1]['by_plan'])
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(result['minted'], [])
        self.assertFalse(self.target_editions().exists())
        # the source edition's own state is not rewritten
        self.assertEqual(Dataset.objects.get(pk=self.a.pk).propagation, 'continue')

    def test_applied_include_copies_target_and_priority(self):
        self.apply(self.a, 'include', target=5000, priority=1)
        self.apply(self.b, 'retire')
        plan, by_source = self.classes()
        cls, item = by_source[self.a.composed_name]
        self.assertEqual((cls, item['plan']),
                         ('mint', {'target_events': 5000, 'priority': 1}))
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['minted']), 1)
        self.assertEqual(result['summary']['plan_targets_set'], 1)
        edition = self.target_editions().get()
        self.assertEqual(edition.physics_tag_id, self.a.physics_tag_id)
        self.assertEqual((edition.expected_events, edition.expected_events_source),
                         (5000, 'included'))
        task = ProdTask.objects.get(dataset=edition)
        self.assertEqual((task.status, task.priority), ('draft', 1))

    def test_undecided_row_is_held_back_then_picked_up(self):
        """A staged start: one row applied, one still pending."""
        self.apply(self.a, 'include', target=1000, priority=2)
        self.propose(self.b)
        self.assertEqual((self.cls(self.a), self.cls(self.b)), ('mint', 'undecided'))
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['minted']), 1)
        self.assertEqual(result['summary']['undecided'], 1)
        self.assertEqual(self.target_editions().count(), 1)
        # the first run's edition is left alone; the pending row still waits
        self.assertEqual((self.cls(self.a), self.cls(self.b)), ('aligned', 'undecided'))
        # the row is decided, and the next run creates it
        self.apply(self.b, 'include', target=2000, priority=3)
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['minted']), 1)
        self.assertEqual(self.target_editions().count(), 2)
        second = self.target_editions().get(physics_tag=self.b.physics_tag)
        self.assertEqual(second.expected_events, 2000)
        # and a third run changes nothing
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual((result['minted'], result['merged']), ([], []))
        self.assertEqual(self.target_editions().count(), 2)

    def test_proposals_alone_hold_everything_back(self):
        """No row applied yet: the plan is in the making, nothing mints."""
        self.propose(self.a)
        self.propose(self.b, status='denied')
        self.assertEqual({self.cls(self.a), self.cls(self.b)}, {'undecided'})
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(result['minted'], [])
        self.assertFalse(self.target_editions().exists())

    def test_edition_state_stands_for_an_undecided_row(self):
        ended = self.configuration(propagation='final')
        self.propose(self.a)
        self.assertEqual(self.cls(ended), 'final')

    def test_include_against_an_ended_edition_is_a_conflict(self):
        ended = self.configuration(propagation='final')
        self.apply(ended, 'include', target=10, priority=1)
        plan, by_source = self.classes()
        cls, item = by_source[ended.composed_name]
        self.assertEqual((cls, item['dispositions']),
                         ('conflict', ['plan include', 'final']))
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertFalse(self.target_editions()
                         .filter(physics_tag=ended.physics_tag).exists())

    def test_retire_after_the_edition_exists_removes_nothing(self):
        """The stated limit: the plan is applied at creation, once."""
        self.apply(self.a, 'include', target=1000, priority=2)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.apply(self.a, 'retire')
        self.assertEqual(self.cls(self.a), 'final')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertTrue(self.target_editions()
                        .filter(physics_tag=self.a.physics_tag).exists())


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class SourceEditionTests(PlanFixture, TestCase):
    """Which edition a successor is copied from: the newest produced
    one, never the generator-stage record (s0.r0) that sorts before it."""

    def generator_record(self, produced, version='26.02.0', task_status='draft'):
        """The EVGEN-stage record of a configuration: the zero simu and
        reco tags, an earlier version segment so it sorts first, and a
        draft task of its own as the gun samples have."""
        s0, _ = SimuTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        r0, _ = RecoTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=produced.physics_tag,
                     evgen_tag=self.e, simu_tag=s0, reco_tag=r0,
                     metadata={'stage': 'evgen'}, created_by='owner')
        ds.save()
        if task_status:
            ProdTask.objects.create(name=ds.composed_name, status=task_status,
                                    dataset=ds, prod_config=self.config,
                                    campaign=self.source, priority=1,
                                    created_by='owner')
        return ds

    def test_successor_takes_the_produced_editions_tags(self):
        record = self.generator_record(self.a)
        self.assertLess(record.composed_name, self.a.composed_name)  # sorts first
        plan, by_source = self.classes()
        cls, item = by_source[record.composed_name]
        self.assertEqual((cls, item['source_edition']), ('mint', self.a.composed_name))
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        edition = self.target_editions().get(physics_tag=self.a.physics_tag)
        # never the record's zero tags: the release's own pair
        self.assertNotEqual((edition.simu_tag.tag_number, edition.reco_tag.tag_number),
                            (0, 0))
        self.assertEqual(edition.simu_tag.parameters['sim_version'], '26.12.0')
        # the request context is the produced edition's task, not the record's
        self.assertEqual(ProdTask.objects.get(dataset=edition).priority, 3)

    def produced(self, base, version, simu, priority):
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=base.physics_tag,
                     evgen_tag=self.e, simu_tag=simu, reco_tag=self.r,
                     created_by='owner')
        ds.save()
        ProdTask.objects.create(name=ds.composed_name, status='submitted',
                                dataset=ds, prod_config=self.config,
                                campaign=self.source, priority=priority,
                                created_by='owner')
        return ds

    def test_newest_produced_edition_is_the_source(self):
        older_s = SimuTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
        newer_s = SimuTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
        older = self.produced(self.a, '26.07.10', older_s, priority=1)
        newer = self.produced(self.a, '26.07.11', newer_s, priority=2)
        self.assertLess(older.composed_name, newer.composed_name)  # older sorts first
        plan, by_source = self.classes()
        self.assertEqual(by_source[older.composed_name][1]['source_edition'],
                         newer.composed_name)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        edition = self.target_editions().get(physics_tag=self.a.physics_tag)
        # the request context carried is the newest edition's task's
        self.assertEqual(ProdTask.objects.get(dataset=edition).priority, 2)

    def test_generator_record_alone_is_no_context(self):
        """A sample registered and drafted but never produced: its only
        record names no simulation, so nothing is copied from it."""
        only = self.configuration()
        s0, _ = SimuTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        Dataset.objects.filter(pk=only.pk).update(metadata={'stage': 'evgen'},
                                                  simu_tag=s0)
        ProdTask.objects.filter(dataset=only).update(status='draft')
        self.assertEqual(self.cls(only), 'no_context')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertFalse(self.target_editions()
                         .filter(physics_tag=only.physics_tag).exists())


class OverloadedTagTests(PlanFixture, TestCase):
    """Whether an edition with no path of its own stands on its evgen tag,
    with the real derivation (physics_config.group_editions). Once a path
    anywhere does not match the tag, the edition stands only where the
    paths of the same physics on that tag agree with it."""

    AGREES = 'EVGEN/DIS/pythia8.316-1.0/NC/noRad/ep/18x275/q2_1to10'
    ADDS_A_PRESET = 'EVGEN/SIDIS/D0_ABCONV/HFsim-PYTHIA/pythia8.316-1.0/ep/9x275/q2_1'
    OTHER_VERSION = 'EVGEN/DIS/pythia8.310-1.0/NC/noRad/ep/18x275/q2_1to10'

    def setUp(self):
        super().setUp()
        self.tag = EvgenTag.objects.create(
            tag_number=next(NUMBERS), created_by='owner',
            parameters={'generator': 'pythia8', 'radiative': 'off',
                        'generator_version': '8.316-1.0'})
        self.produced = self.edition()

    def edition(self, location='', physics=None, version=SOURCE):
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, evgen_tag=self.tag, simu_tag=self.s,
                     reco_tag=self.r, created_by='owner',
                     metadata={'source': {'location': location}} if location else {},
                     physics_tag=physics or PhysicsTag.objects.create(
                         tag_number=next(NUMBERS), category=self.category,
                         created_by='owner'))
        ds.save()
        ProdTask.objects.create(name=ds.composed_name, status='submitted',
                                dataset=ds, prod_config=self.config,
                                campaign=self.source, created_by='owner')
        return ds

    def path_of_the_same_physics(self, location, version):
        return self.edition(location, self.produced.physics_tag, version)

    def class_of(self, ds):
        plan = self.classes()[0]
        return [cls for cls in plan['summary'] for item in plan[cls]
                if ds.composed_name in item.get('source_editions', ())]

    def class_of_produced(self):
        return self.class_of(self.produced)

    def test_a_tag_every_path_matches_stands(self):
        self.edition(self.AGREES)
        self.assertEqual(self.class_of_produced(), ['mint'])

    def test_a_path_with_another_version_makes_it_unresolved(self):
        other = self.edition(self.OTHER_VERSION)
        self.assertEqual(self.class_of_produced(), ['unresolved'])
        # the edition whose path speaks stands on its path
        self.assertEqual(self.class_of(other), ['mint'])

    def test_a_path_that_adds_a_preset_makes_it_unresolved(self):
        other = self.edition(self.ADDS_A_PRESET)
        self.assertEqual(self.class_of_produced(), ['unresolved'])
        self.assertEqual(self.class_of(other), ['mint'])

    def test_a_path_of_the_same_physics_that_agrees_lets_it_stand(self):
        self.edition(self.ADDS_A_PRESET)
        self.edition(self.OTHER_VERSION)
        self.path_of_the_same_physics(self.AGREES, '26.07.1')
        self.assertEqual(self.class_of_produced(), ['mint'])

    def test_an_agreeing_path_of_other_physics_is_no_support(self):
        self.edition(self.ADDS_A_PRESET)
        self.edition(self.AGREES)
        self.assertEqual(self.class_of_produced(), ['unresolved'])

    def test_paths_of_the_same_physics_that_disagree_are_no_support(self):
        self.path_of_the_same_physics(self.AGREES, '26.07.1')
        self.path_of_the_same_physics(self.ADDS_A_PRESET, '26.07.2')
        self.assertEqual(self.class_of_produced(), ['unresolved'])


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class CampaignReleaseTests(PlanFixture, TestCase):
    """A populated edition is the target campaign's own: its first
    release, that release's stage tags, and the release's form of the
    production configuration the last successful source edition ran."""

    def release_config(self, name='26.07.3 Standard Production - 500 Events Per Job',
                       release='26.07.3', **data):
        return ProdConfig.objects.create(
            name=name, jug_xl_tag=f'{release}-stable',
            container_image=f'/cvmfs/x/eic_xl:{release}-stable',
            description=f'{release} production', rucio_rse='EIC-XRD',
            data={'events_per_job': 500, **data}, created_by='owner')

    def produced(self, base, version, config, outputs=None, status='submitted'):
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=base.physics_tag,
                     evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                     created_by='owner')
        ds.save()
        ProdTask.objects.create(
            name=ds.composed_name, status=status, dataset=ds, prod_config=config,
            campaign=self.source, created_by='owner',
            overrides={'outputs': outputs} if outputs else {})
        return ds

    def test_first_populate_mints_the_release_and_its_tags(self):
        from pcs.instancing import first_release
        self.assertEqual((first_release('26.12'), first_release('27.03'),
                          first_release('26.06.0')),
                         ('26.12.0', '27.03.0', '26.06.0'))
        plan = plan_campaign_instancing(SOURCE, TARGET)
        self.assertEqual((plan['release'], plan['stage_tags']), ('26.12.0', []))
        self.assertFalse(SimuTag.objects.filter(parameters__sim_version='26.12.0').exists())
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        simu = SimuTag.objects.get(parameters__sim_version='26.12.0')
        reco = RecoTag.objects.get(parameters__reco_version='26.12.0')
        self.assertEqual((simu.parameters, reco.parameters),
                         ({'sim_version': '26.12.0', 'detector_sim': 'npsim'},
                          {'reco_config': 'standard', 'reco_version': '26.12.0'}))
        editions = list(self.target_editions())
        self.assertEqual(len(editions), 2)
        for edition in editions:
            self.assertEqual((edition.detector_version, edition.simu_tag_id,
                              edition.reco_tag_id, edition.campaign.name),
                             ('26.12.0', simu.pk, reco.pk, TARGET))
            self.assertIn(f'.26.12.0.epic_craterlake.', edition.composed_name)
            self.assertTrue(edition.composed_name.endswith(
                f'{simu.tag_label}.{reco.tag_label}'))
        # a second run reuses the pair and mints nothing
        plan = plan_campaign_instancing(SOURCE, TARGET)
        self.assertEqual(plan['stage_tags'], [simu.tag_label, reco.tag_label])
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(result['minted'], [])
        self.assertEqual(SimuTag.objects.filter(parameters__sim_version='26.12.0').count(), 1)

    def test_existing_release_tags_are_reused(self):
        from pcs.services import campaign_stage_tags
        simu, reco = campaign_stage_tags('26.12.0', created_by='owner')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual({e.simu_tag_id for e in self.target_editions()}, {simu.pk})
        self.assertEqual({e.reco_tag_id for e in self.target_editions()}, {reco.pk})

    def test_task_takes_the_releases_form_of_the_source_configuration(self):
        config = self.release_config()
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        plan, by_source = self.classes()
        item = by_source[self.a.composed_name][1]
        self.assertEqual((item['prod_config'], item.get('prod_config_new')),
                         ('26.12.0 Standard Production - 500 Events Per Job', True))
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        new = task.prod_config
        self.assertEqual(new.name, '26.12.0 Standard Production - 500 Events Per Job')
        self.assertEqual((new.jug_xl_tag, new.container_image),
                         ('26.12.0-stable', '/cvmfs/x/eic_xl:26.12.0-stable'))
        # the description says where it came from and keeps the source's words
        self.assertTrue(new.description.startswith(
            "26.12.0 form of '26.07.3 Standard Production - 500 Events Per Job'"))
        self.assertIn('26.07.3 production', new.description)
        # every other setting is the source configuration's
        self.assertEqual((new.rucio_rse, new.data, new.copy_reco),
                         (config.rucio_rse, config.data, config.copy_reco))
        # the source configuration is untouched, and b keeps its release-less one
        self.assertEqual(ProdConfig.objects.get(pk=config.pk).jug_xl_tag, '26.07.3-stable')
        other = ProdTask.objects.get(campaign__name=TARGET,
                                     dataset__physics_tag=self.b.physics_tag)
        self.assertEqual(other.prod_config_id, self.config.pk)

    def test_counterpart_is_shared_and_found_on_a_later_run(self):
        config = self.release_config()
        ProdTask.objects.filter(dataset__in=[self.a, self.b]).update(prod_config=config)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        tasks = ProdTask.objects.filter(campaign__name=TARGET)
        self.assertEqual(tasks.count(), 2)
        self.assertEqual(len({t.prod_config_id for t in tasks}), 1)
        self.assertEqual(ProdConfig.objects.filter(name__startswith='26.12.0').count(), 1)
        later = self.configuration()
        ProdTask.objects.filter(dataset=later).update(prod_config=config)
        plan, by_source = self.classes()
        self.assertNotIn('prod_config_new', by_source[later.composed_name][1])
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(ProdConfig.objects.filter(name__startswith='26.12.0').count(), 1)

    def test_configuration_follows_the_last_successful_edition(self):
        """A newer edition that delivered nothing does not set the
        configuration; the newest edition with recorded outputs does."""
        good = self.release_config('26.07.1 Standard Production', '26.07.1')
        failed = self.release_config('26.07.3 Standard Production - High Memory', '26.07.3')
        ProdTask.objects.filter(dataset=self.a).delete()
        Dataset.objects.filter(pk=self.a.pk).delete()
        base = self.b  # reuse a fixture configuration's tag for the helper
        tag = PhysicsTag.objects.create(tag_number=next(NUMBERS),
                                        category=self.category, created_by='owner')
        base.physics_tag = tag
        delivered = self.produced(base, '26.07.1', good,
                                  outputs=[{'did': 'epic:/RECO/x', 'stage': 'RECO'}])
        self.produced(base, '26.07.3', failed)
        plan, by_source = self.classes()
        item = next(i for c, i in by_source.values()
                    if i.get('source_edition') == delivered.composed_name)
        self.assertEqual(item['prod_config'], '26.12.0 Standard Production')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET, dataset__physics_tag=tag)
        self.assertEqual(task.prod_config.name, '26.12.0 Standard Production')

    def test_unpublished_image_mints_nothing_at_all(self):
        """No editions, no configurations and no stage tags for a release
        whose image is not published, whatever a configuration names."""
        config = self.release_config()
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        with patch('pcs.services.standard_prodconfig_image_present', lambda release: False):
            plan = plan_campaign_instancing(SOURCE, TARGET)
            result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertFalse(plan['image_present'])
        self.assertEqual(len(result['errors']), 1)
        self.assertIn('not on CVMFS', result['errors'][0])
        self.assertEqual((result['minted'], result['created_stage_tags'],
                          result['created_prod_configs']), ([], [], []))
        self.assertFalse(self.target_editions().exists())
        self.assertFalse(ProdConfig.objects.filter(name__startswith='26.12.0').exists())
        self.assertFalse(SimuTag.objects.filter(parameters__sim_version='26.12.0').exists())
        self.assertFalse(RecoTag.objects.filter(parameters__reco_version='26.12.0').exists())

    def test_run_reports_the_tags_and_configurations_it_created(self):
        config = self.release_config()
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        first = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        simu = SimuTag.objects.get(parameters__sim_version='26.12.0')
        reco = RecoTag.objects.get(parameters__reco_version='26.12.0')
        self.assertEqual(first['created_stage_tags'], [simu.tag_label, reco.tag_label])
        self.assertEqual(first['created_prod_configs'],
                         ['26.12.0 Standard Production - 500 Events Per Job'])
        self.assertEqual(first['release'], '26.12.0')
        second = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual((second['created_stage_tags'], second['created_prod_configs']),
                         ([], []))

    def test_populate_at_a_named_release(self):
        """A campaign whose .0 was never published is populated at .1."""
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner',
                                             release='26.12.1')
        self.assertEqual(len(result['minted']), 2)
        self.assertEqual({e.detector_version for e in self.target_editions()},
                         {'26.12.1'})
        self.assertTrue(SimuTag.objects.filter(parameters__sim_version='26.12.1').exists())
        self.assertFalse(SimuTag.objects.filter(parameters__sim_version='26.12.0').exists())

    def test_a_release_of_another_campaign_is_refused(self):
        for bad in ('27.03.0', '26.12', 'nightly', '26.12.x'):
            with self.assertRaises(ServiceError):
                plan_campaign_instancing(SOURCE, TARGET, release=bad)
            with self.assertRaises(ServiceError):
                execute_campaign_instancing(SOURCE, TARGET, created_by='owner',
                                            release=bad)
        self.assertFalse(self.target_editions().exists())

    def test_sources_that_differ_do_not_share_a_counterpart(self):
        """26.07.1 and 26.07.3 Particle Gun give the same 26.12.0 name
        with different settings: each task keeps its own source's."""
        new = self.release_config('26.07.3 Particle Gun', '26.07.3', events_per_job=2000)
        old = self.release_config('26.07.1 Particle Gun', '26.07.1', events_per_job=100)
        ProdTask.objects.filter(dataset=self.a).update(prod_config=new)
        ProdTask.objects.filter(dataset=self.b).update(prod_config=old)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        by_tag = {t.dataset.physics_tag_id: t.prod_config
                  for t in ProdTask.objects.filter(campaign__name=TARGET)
                  .select_related('dataset', 'prod_config')}
        a, b = by_tag[self.a.physics_tag_id], by_tag[self.b.physics_tag_id]
        self.assertNotEqual(a.pk, b.pk)
        self.assertEqual({a.name, b.name},
                         {'26.12.0 Particle Gun', '26.12.0 Particle Gun - as 26.07.1',
                          '26.12.0 Particle Gun - as 26.07.3'} & {a.name, b.name})
        self.assertEqual((a.data['events_per_job'], b.data['events_per_job']),
                         (2000, 100))
        self.assertEqual({a.jug_xl_tag, b.jug_xl_tag}, {'26.12.0-stable'})

    def test_an_existing_configuration_with_other_settings_is_left_alone(self):
        """The template-made standard configuration is not rebound to
        tasks whose source ran with other settings, nor overwritten."""
        source = self.release_config('26.07.3 Standard Production', '26.07.3')
        ProdConfig.objects.filter(pk=source.pk).update(copy_log=False)
        template_made = self.release_config('26.12.0 Standard Production', '26.12.0')
        self.assertTrue(template_made.copy_log)
        ProdTask.objects.filter(dataset=self.a).update(prod_config=source)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        self.assertEqual(task.prod_config.name,
                         '26.12.0 Standard Production - as 26.07.3')
        self.assertFalse(task.prod_config.copy_log)
        self.assertTrue(ProdConfig.objects.get(pk=template_made.pk).copy_log)

    def test_an_existing_configuration_with_the_same_settings_is_used(self):
        source = self.release_config('26.07.3 Standard Production', '26.07.3')
        same = self.release_config('26.12.0 Standard Production', '26.12.0')
        ProdTask.objects.filter(dataset=self.a).update(prod_config=source)
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        self.assertEqual(task.prod_config_id, same.pk)
        self.assertEqual(result['created_prod_configs'], [])

    def test_release_is_read_from_the_container_image_too(self):
        """Submission uses the image first: a configuration with no image
        tag but a 26.07.3 image is not passed through to 26.12.0."""
        config = ProdConfig.objects.create(
            name='Image only', jug_xl_tag='',
            container_image='/cvmfs/x/eic_xl:26.07.3-stable',
            data={'exec': 'run --release 26.07.3 --keep 26.07.30'}, created_by='owner')
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        new = ProdTask.objects.get(campaign__name=TARGET,
                                   dataset__physics_tag=self.a.physics_tag).prod_config
        self.assertEqual((new.name, new.container_image),
                         ('26.12.0 Image only', '/cvmfs/x/eic_xl:26.12.0-stable'))
        # the release is replaced where a setting names it, and only whole
        self.assertEqual(new.data['exec'], 'run --release 26.12.0 --keep 26.07.30')

    def test_configuration_naming_two_releases_is_not_minted(self):
        config = ProdConfig.objects.create(
            name='Mixed', jug_xl_tag='26.07.1-stable',
            container_image='/cvmfs/x/eic_xl:26.07.3-stable', created_by='owner')
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        plan, by_source = self.classes()
        self.assertIn('more than one release',
                      by_source[self.a.composed_name][1]['prod_config_problem'])
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual([e.physics_tag_id for e in self.target_editions()],
                         [self.b.physics_tag_id])

    def test_nightly_configuration_is_used_as_it_is(self):
        config = ProdConfig.objects.create(
            name='Test / Validation', jug_xl_tag='nightly',
            container_image='/cvmfs/x/eic_xl:nightly', created_by='owner')
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        self.assertEqual(task.prod_config_id, config.pk)

    def test_simulation_only_source_stays_r0(self):
        r0, _ = RecoTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        Dataset.objects.filter(pk=self.a.pk).update(reco_tag=r0)
        plan, by_source = self.classes()
        item = next(i for c, i in by_source.values()
                    if i.get('full_only'))
        self.assertTrue(item['full_only'])
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        edition = self.target_editions().get(physics_tag=self.a.physics_tag)
        self.assertEqual(edition.reco_tag_id, r0.pk)
        self.assertEqual(edition.simu_tag.parameters['sim_version'], '26.12.0')
        other = self.target_editions().get(physics_tag=self.b.physics_tag)
        self.assertEqual(other.reco_tag.parameters['reco_version'], '26.12.0')


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class LastSuccessfulEditionTests(PlanFixture, TestCase):
    """Which source edition stands for a configuration."""

    OUTPUTS = [{'did': 'epic:/RECO/x', 'stage': 'RECO'}]

    def edition(self, base, version, *, priority, status='submitted',
                outputs=None, metadata=None):
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=base.physics_tag,
                     evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                     metadata=metadata or {}, created_by='owner')
        ds.save()
        ProdTask.objects.create(
            name=ds.composed_name, status=status, dataset=ds,
            prod_config=self.config, campaign=self.source, priority=priority,
            created_by='owner', overrides={'outputs': outputs} if outputs else {})
        return ds

    def source_of(self, base):
        plan, by_source = self.classes()
        return next(i['source_edition'] for c, i in by_source.values()
                    if i.get('source_edition')
                    and Dataset.objects.get(composed_name=i['source_edition'])
                    .physics_tag_id == base.physics_tag_id)

    def test_release_order_is_numeric(self):
        """26.07.10 is after 26.07.3, though it sorts before it."""
        ten = self.edition(self.a, '26.07.10', priority=1)
        three = self.edition(self.a, '26.07.3', priority=2)
        self.assertLess(ten.composed_name, three.composed_name)
        self.assertEqual(self.source_of(self.a), ten.composed_name)

    def test_a_trial_is_never_the_source(self):
        """A trial proves a configuration; it carries a canary's
        configuration and priority, not the production's."""
        trial = self.edition(self.a, '26.07.9', priority=1, outputs=self.OUTPUTS,
                             metadata={'trial': 1})
        self.assertEqual(self.source_of(self.a), self.a.composed_name)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        task = ProdTask.objects.get(campaign__name=TARGET,
                                    dataset__physics_tag=self.a.physics_tag)
        self.assertEqual(task.priority, 3)
        del trial

    def test_a_withdrawn_release_is_never_the_source(self):
        good = self.edition(self.a, '26.07.3', priority=2, outputs=self.OUTPUTS)
        self.edition(self.a, '26.07.4', priority=1, outputs=self.OUTPUTS)
        Campaign.objects.filter(pk=self.source.pk).update(
            data={'withdrawn_editions': {'26.07.4': {'note': 'test only'}}})
        self.assertEqual(self.source_of(self.a), good.composed_name)

    def test_a_failed_task_with_outputs_did_not_succeed(self):
        good = self.edition(self.a, '26.07.1', priority=2, outputs=self.OUTPUTS)
        self.edition(self.a, '26.07.3', priority=1, status='failed',
                     outputs=self.OUTPUTS)
        self.assertEqual(self.source_of(self.a), good.composed_name)

    def test_delivered_then_submitted_then_draft(self):
        draft = self.edition(self.b, '26.07.5', priority=1, status='draft')
        submitted = self.edition(self.b, '26.07.3', priority=2)
        self.assertEqual(self.source_of(self.b), submitted.composed_name)
        delivered = self.edition(self.b, '26.07.1', priority=2, outputs=self.OUTPUTS)
        self.assertEqual(self.source_of(self.b), delivered.composed_name)
        del draft

    def test_a_request_row_produced_in_place_is_a_source(self):
        """Submitted in place, it wears real tags and still says stage
        evgen in its metadata: it is a produced edition."""
        Dataset.objects.filter(pk=self.a.pk).update(metadata={'stage': 'evgen'})
        self.assertEqual(self.cls(self.a), 'mint')

    def test_a_generator_record_in_the_target_does_not_stand_for_the_edition(self):
        """A sample registered for the new campaign, or an edition minted
        as s0.r0 by the old rule, is not an edition already made."""
        s0, _ = SimuTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        r0, _ = RecoTag.objects.get_or_create(tag_number=0, defaults={'created_by': 'owner'})
        target = Campaign.objects.create(name=TARGET, created_by='owner')
        leftover = Dataset(detector_version=TARGET, detector_config='epic_craterlake',
                           campaign=target, physics_tag=self.a.physics_tag,
                           evgen_tag=self.e, simu_tag=s0, reco_tag=r0,
                           created_by='owner')
        leftover.save()
        self.assertEqual(self.cls(self.a), 'mint')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        made = self.target_editions().filter(physics_tag=self.a.physics_tag,
                                             detector_version='26.12.0')
        self.assertEqual(made.count(), 1)
        self.assertEqual(self.cls(self.a), 'aligned')


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class AdoptedEditionTests(PlanFixture, TestCase):
    def test_adopted_edition_takes_its_own_releases_configuration(self):
        """An edition intake already observed at 26.12.1 is adopted with
        the 26.12.1 form of the source's configuration, not July's."""
        config = ProdConfig.objects.create(
            name='26.07.3 Standard Production', jug_xl_tag='26.07.3-stable',
            container_image='/cvmfs/x/eic_xl:26.07.3-stable', created_by='owner')
        ProdTask.objects.filter(dataset=self.a).update(prod_config=config)
        target = Campaign.objects.create(name=TARGET, created_by='owner')
        observed = Dataset(detector_version='26.12.1', detector_config='epic_craterlake',
                           campaign=target, physics_tag=self.a.physics_tag,
                           evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                           created_by='owner')
        observed.save()
        ProdTask.objects.create(name='legacy-name', status='past_output',
                                dataset=observed, prod_config=self.config,
                                campaign=target, created_by='owner')
        self.assertEqual(self.cls(self.a), 'merge')
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(result['merged'], [observed.composed_name])
        task = ProdTask.objects.get(dataset=observed)
        self.assertEqual((task.status, task.prod_config.name),
                         ('submitted', '26.12.1 Standard Production'))
        self.assertEqual(task.prod_config.jug_xl_tag, '26.12.1-stable')


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class CommittedRows(PlanFixture):
    """The rows must be committed for the two connections to see them,
    and the permanence guards refuse the TRUNCATE a TransactionTestCase
    flush issues, so the test removes what it can itself (tasks,
    editions, campaigns, its configuration) and leaves its tags, which
    carry numbers no other test uses."""

    def _fixture_teardown(self):
        pass

    def tearDown(self):
        ProdTask.objects.filter(campaign__name__in=(SOURCE, TARGET)).delete()
        Dataset.objects.filter(campaign__name__in=(SOURCE, TARGET)).delete()
        Campaign.objects.filter(name__in=(SOURCE, TARGET)).delete()
        ProdConfig.objects.filter(name='test-config').delete()
        super().tearDown()


class TwoPressesTests(CommittedRows, TransactionTestCase):
    def test_two_presses_mint_once(self):
        """Two Populate presses at once: the second waits for the first
        and then finds its editions, instead of minting a second set
        under a second pair of stage tags."""
        import pcs.instancing as instancing
        real_plan = instancing.plan_campaign_instancing

        def slow_plan(*args, **kwargs):
            plan = real_plan(*args, **kwargs)
            time.sleep(1.0)  # hold the planned state while the other run starts
            return plan

        results = {}

        def press(who):
            try:
                with patch('pcs.physics_config.physics_config_key', fake_key), \
                        patch('pcs.instancing.physics_config_key', fake_key):
                    results[who] = execute_campaign_instancing(
                        SOURCE, TARGET, created_by=who)
            except Exception as e:                            # noqa: BLE001
                results[who] = e
            finally:
                connections.close_all()

        Campaign.objects.create(name=TARGET, created_by='owner')
        with patch('pcs.instancing.plan_campaign_instancing', slow_plan):
            threads = [threading.Thread(target=press, args=(who,))
                       for who in ('first', 'second')]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        for result in results.values():
            self.assertIsInstance(result, dict, result)
        self.assertEqual(sorted(len(r['minted']) for r in results.values()), [0, 2])
        self.assertEqual(self.target_editions().count(), 2)
        self.assertEqual(SimuTag.objects.filter(parameters__sim_version='26.12.0').count(), 1)
        self.assertEqual(RecoTag.objects.filter(parameters__reco_version='26.12.0').count(), 1)


class ReleaseNamingTests(TestCase):
    """The pure naming rules."""

    def test_first_release(self):
        from pcs.instancing import first_release
        self.assertEqual([first_release(n) for n in ('26.12', '27.03', '26.06.0', 'test', '')],
                         ['26.12.0', '27.03.0', '26.06.0', 'test', ''])

    def test_release_is_replaced_whole(self):
        from pcs.instancing import _swap_release
        self.assertEqual(_swap_release('26.07.10 from 26.07.1', '26.07.1', '26.12.0'),
                         '26.07.10 from 26.12.0')
        self.assertEqual(_swap_release({'a': ['x 26.07.1', 3], 'b': None}, '26.07.1', '26.12.0'),
                         {'a': ['x 26.12.0', 3], 'b': None})


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class PlanPagesTests(PlanFixture, TestCase):
    """The two pages a staged start is worked from, rendered for real."""

    def setUp(self):
        super().setUp()
        Campaign.objects.filter(pk=self.source.pk).update(lifecycle='current')

    def plan_page(self, **params):
        from django.urls import reverse
        response = self.client.get(reverse('pcs:pcs_campaign_plan'),
                                   {'campaign': TARGET, **params})
        self.assertEqual(response.status_code, 200)
        return response

    def test_plan_page_keeps_the_decision_view_while_rows_wait(self):
        self.apply(self.a, 'include', target=1000, priority=2)
        self.propose(self.b)
        # before any edition: the assembly view, as before this change
        before = self.plan_page()
        self.assertTrue(before.context['assembly'])
        self.assertEqual(before.context['assembly_pending'], 0)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        # editions exist, one row still waits: still the assembly view
        after = self.plan_page()
        self.assertTrue(after.context['assembly'])
        self.assertEqual(after.context['assembly_pending'], 1)
        self.assertContains(after, 'editions=1')
        # the switch shows the campaign's results, and what waits on the plan
        editions = self.plan_page(editions='1')
        self.assertFalse(editions.context['assembly'])
        self.assertContains(editions, 'editions=0')
        self.assertContains(editions, '1 row of the plan still to decide.')
        # every row decided and the kept one queued: the results, no notice
        self.apply(self.b, 'retire')
        Proposal.objects.filter(counterpart_key=TARGET).update(status='executed')
        ProdTask.objects.filter(campaign__name=TARGET).update(
            overrides={'queued': {'by': 'owner'}})
        done = self.plan_page()
        self.assertFalse(done.context['assembly'])
        self.assertEqual(done.context['assembly_pending'], 0)
        self.assertEqual(done.context['view_switch']['note'], '')

    def test_the_switch_says_why_a_view_is_missing(self):
        """A view the campaign does not have is off, with the reason."""
        def switch(page):
            return ({v['label']: (v['on'], bool(v['url']))
                     for v in page.context['view_switch']['views']},
                    page.context['view_switch']['note'])
        self.apply(self.a, 'include', target=1000, priority=2)
        self.assertEqual(switch(self.plan_page()), (
            {'Plan': (True, True), 'Results': (False, False)},
            'Nothing is made in this campaign yet.'))
        self.assertEqual(switch(self.plan_page(campaign=SOURCE)), (
            {'Plan': (False, False), 'Results': (True, True)},
            f'{SOURCE} was not planned row by row.'))
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(switch(self.plan_page(editions='0'))[0],
                         {'Plan': (True, True), 'Results': (False, True)})
        # the reader's view, the search and the shared ticks go along; an
        # axis of one view alone does not
        page = self.plan_page(user_view='1', q='pi+', f='process:DIS|stage:draft')
        for view in page.context['view_switch']['views']:
            self.assertIn('user_view=1&f=process%3ADIS&q=pi%2B', view['url'])

    def test_a_priority_shows_as_soon_as_it_is_set(self):
        """The row reads its requests, not the completion product."""
        from pcs.models import ProdRequest
        from pcs.services import prod_request_priority_set
        req = ProdRequest.objects.create(requestor='r', priority=2)
        with patch('pcs.services.pc_request_projection',
                   lambda heads: {self.a.composed_name: [ProdRequest.objects.get(pk=req.pk)]}):
            def priority():
                page = self.plan_page(campaign=SOURCE)
                return next(r['priority'] for r in page.context['rows']
                            if r['request_ids'] == [req.pk])
            self.assertEqual(priority(), 2)
            prod_request_priority_set(req.pk, 3, changed_by='pac')
            self.assertEqual(priority(), 3)

    def test_the_plan_rows_do_not_show_what_the_last_campaign_delivered(self):
        """That is the Results view's; the rows show what is planned."""
        self.apply(self.b, 'include', target=1000, priority=2)
        row = self.propose(self.a)
        row.payload = {**row.payload, 'evidence': (
            f'{SOURCE}: complete, delivered 9,999 of target 8,888; requested 5,000')}
        row.save()
        page = self.plan_page().content.decode()
        self.assertIn('requested 5,000', page)
        for gone in ('9,999', '8,888', f'Delivered in {SOURCE}', f'not in {SOURCE}</span>'):
            self.assertNotIn(gone, page)

    def test_the_results_offer_their_controls_to_a_pac_or_operations_alone(self):
        for roles, may, named in (
                (dict(pac=True), True, '<strong>PAC</strong>. You set'),
                (dict(ops=True), True, '<strong>operations</strong>. You set'),
                (dict(ops=True, convener=True), True,
                 '<strong>operations</strong> and <strong>PWG convener</strong>. You set'),
                (dict(convener=True), False, '<strong>PWG convener</strong>. Target events'),
                (dict(), False, '<strong>read only</strong>. Target events'),
                (dict(login=False), False, '<strong>Read only.</strong>')):
            with self.subTest(**roles):
                page = self.as_role(campaign=SOURCE, **roles)[1]
                self.assertIn(named, page)
                self.assertIn('id="plan-rows"', page)
                for control in ('id="plan-controls"', 'id="pl-all"', 'class="form-check-input pl-tick"',
                                'aria-label="Tick"', 'id="plan-page"'):
                    self.assertEqual(control in page, may, control)

    def as_role(self, *, pac=False, ops=False, convener=False, login=True, **params):
        """The plan page as a login with the given roles gets it, and what
        the page tells its script."""
        from django.contrib.auth import get_user_model
        self.client.logout()
        if login:
            user, _ = get_user_model().objects.get_or_create(username='someone')
            self.client.force_login(user)
        with patch('monitor_app.authority.may_set_priority', lambda username: pac or ops), \
                patch('monitor_app.authority.is_convener', lambda username: convener), \
                patch('pcs.submission_authority.may_queue', lambda username: ops):
            response = self.plan_page(**params)
        return response, response.content.decode()

    def test_the_page_offers_each_role_its_own_step(self):
        """A convener recommends, a PAC decides, operations also queues; a
        login with no role, and a visitor, read."""
        self.apply(self.a, 'include', target=1000, priority=2)
        self.propose(self.b)
        cases = [
            # roles, bar class, (decide, recommend, queue), convener bar, inputs
            (dict(ops=True), '', (True, False, True), False, True),
            (dict(pac=True), '', (True, False, False), False, True),
            (dict(convener=True), 'plan-nodecide', (False, True, False), True, False),
            (dict(pac=True, convener=True), '', (True, True, False), True, True),
            (dict(ops=True, convener=True), '', (True, True, True), True, True),
            (dict(), 'plan-anon', (False, False, False), False, False),
            (dict(login=False), 'plan-anon', (False, False, False), False, False),
        ]
        for roles, bar, may, convener_bar, inputs in cases:
            with self.subTest(**roles):
                response, page = self.as_role(**roles)
                self.assertIn(f'<div id="plan-controls" class="{bar}">', page)
                told = response.context['plan_page']
                self.assertEqual((told['decide'], told['recommend'], told['queue']), may)
                self.assertEqual('id="cnv-bar"' in page, convener_bar)
                # a tick column for those who act on rows, and none to read past
                self.assertEqual('aria-label="Tick"' in page, any(may))
                self.assertEqual('class="form-check-input pl-tick"' in page, any(may))
                self.assertEqual('data-as="recommend"' in page,
                                 convener_bar and may[0])
                self.assertEqual('asm-dispo" aria-label' in page, inputs)

    def test_rows_carry_their_stage_and_opening_choice(self):
        self.apply(self.a, 'include', target=1000, priority=2)
        self.propose(self.b)
        response, page = self.as_role(ops=True)
        rows = {r['pc']: r for r in response.context['assembly']['rows']}
        a, b = rows[self.label(self.a)], rows[self.label(self.b)]
        self.assertEqual((a['stage'], b['stage']), ('approved', 'decide'))
        # no convener, and no delivery on record, which the page shows as 0
        self.assertEqual((b['choice'], b['left_for']), ('', 'run'))
        self.assertIn('data-stage="approved"', page)
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        response, _ = self.as_role(ops=True)
        rows = {r['pc']: r for r in response.context['assembly']['rows']}
        self.assertEqual(rows[self.label(self.a)]['stage'], 'draft')
        self.assertEqual(rows[self.label(self.a)]['release'], '26.12.0')

    def test_a_coming_campaign_stays_on_its_rows_until_they_are_queued(self):
        self.apply(self.a, 'include', target=1000, priority=2)
        self.apply(self.b, 'retire')
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        Campaign.objects.filter(name=TARGET).update(lifecycle='future')
        self.assertTrue(self.plan_page().context['assembly'])
        # a current campaign opens on its editions and says what waits
        Campaign.objects.filter(pk=self.source.pk).update(lifecycle='last')
        Campaign.objects.filter(name=TARGET).update(lifecycle='current')
        page = self.plan_page()
        self.assertFalse(page.context['assembly'])
        self.assertContains(page, '1 row of the plan approved and not yet queued.')

    def test_a_link_in_the_earlier_spelling_selects_the_same_rows(self):
        self.apply(self.a, 'include', target=1000, priority=2)
        self.propose(self.b)
        for query, want in (('astate:proposed', self.b), ('dispo:include|stage:approved', self.a)):
            with self.subTest(query=query):
                page = self.plan_page(f=query)
                shown = [r['pc'] for r in page.context['assembly']['rows'] if not r['if_hidden']]
                self.assertEqual(shown, [self.label(want)])

    def test_catalog_box_lists_what_the_plan_decided(self):
        from django.urls import reverse
        self.apply(self.a, 'include', target=1000, priority=2)
        self.apply(self.b, 'retire')
        waiting = self.configuration()
        self.propose(waiting)
        Campaign.objects.get_or_create(name=TARGET, defaults={'created_by': 'owner'})
        response = self.client.get(reverse('pcs:pcs_catalog'),
                                   {'lifecycle': 'future', 'campaign': TARGET})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Awaiting a plan decision')
        self.assertContains(response, f'decided by the {TARGET} plan: target 1000, priority 2')
        self.assertContains(response, f'(decided by the {TARGET} plan)')


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class ConfigNarrowingTests(PlanFixture, TestCase):
    """A populate narrowed to named physics configurations creates and
    counts only those; the rest wait for a later, wider run."""

    def setUp(self):
        super().setUp()
        with patch('pcs.physics_config.physics_config_key', fake_key):
            self.c = self.configuration()

    def minted_sources(self, **kw):
        plan = plan_campaign_instancing(SOURCE, TARGET, **kw)
        return plan, {i['source_editions'][0] for i in plan['mint']}

    def test_only_the_named_configurations_are_planned_and_minted(self):
        a, b = self.label(self.a), self.label(self.b)
        for choice in ([a, b], [a.upper(), f' {b} '], [a[2:], b[2:]]):
            plan, minted = self.minted_sources(configs=choice)
            self.assertEqual(minted, {self.a.composed_name, self.b.composed_name},
                             choice)
            self.assertEqual(plan['summary']['mint'], 2)
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner',
                                             configs=[a, b])
        self.assertEqual(len(result['minted']), 2)
        self.assertEqual(result['summary']['configs'], ', '.join(sorted([a, b])))
        self.assertEqual({e.physics_tag_id for e in self.target_editions()},
                         {self.a.physics_tag_id, self.b.physics_tag_id})
        # a later run without the narrowing picks up the rest only
        result = execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        self.assertEqual(len(result['minted']), 1)

    def test_no_configs_means_all(self):
        for choice in (None, [], ['  ']):
            self.assertEqual(self.minted_sources(configs=choice)[0]['summary']['mint'], 3)

    def test_a_label_not_in_the_source_is_listed(self):
        plan, minted = self.minted_sources(configs=[self.label(self.a), 'pc999999'])
        self.assertEqual(plan['not_in_source'], ['pc999999'])
        self.assertEqual(minted, {self.a.composed_name})

    def test_the_plan_still_decides_a_named_configuration(self):
        self.apply(self.a, 'retire')
        self.apply(self.b, 'include', target=2000, priority=1)
        plan, minted = self.minted_sources(configs=[self.label(self.a),
                                                    self.label(self.b)])
        self.assertEqual(minted, {self.b.composed_name})
        self.assertEqual(plan['summary']['final'], 1)
        self.assertEqual(plan['summary']['undecided'], 0)  # c is not named

    def test_narrowed_run_at_a_named_release(self):
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner',
                                    release='26.12.1', configs=[self.label(self.a)])
        edition = self.target_editions().get()
        self.assertEqual((edition.detector_version, edition.physics_tag_id),
                         ('26.12.1', self.a.physics_tag_id))
