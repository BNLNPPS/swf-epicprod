"""PostgreSQL integration tests for instancing against the target
campaign's plan (pcs.instancing, pcs.plan_dispositions): an applied
retire or defer creates nothing, an applied include creates the edition
with the row's target and priority, a row awaiting a decision is held
back and picked up by a later run, and a campaign with no plan mints as
before. The derivation is patched so each physics tag is one
configuration; everything else (Dataset.save, ensure_physics_config, the
plan and expected-events services, the action stream) runs for real."""

import itertools
from unittest.mock import patch

from django.test import TestCase

from ai.models import Proposal
from pcs.instancing import (execute_campaign_instancing,
                            plan_campaign_instancing)
from pcs.models import (Campaign, Dataset, EvgenTag, PhysicsCategory,
                        PhysicsTag, ProdConfig, ProdTask, RecoTag, SimuTag)
from pcs.services import campaign_plan_entries_set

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
        self.assertEqual((edition.simu_tag_id, edition.reco_tag_id),
                         (self.s.pk, self.r.pk))
        # the request context is the produced edition's task, not the record's
        self.assertEqual(ProdTask.objects.get(dataset=edition).priority, 3)

    def produced(self, base, version, simu):
        ds = Dataset(detector_version=version, detector_config='epic_craterlake',
                     campaign=self.source, physics_tag=base.physics_tag,
                     evgen_tag=self.e, simu_tag=simu, reco_tag=self.r,
                     created_by='owner')
        ds.save()
        ProdTask.objects.create(name=ds.composed_name, status='submitted',
                                dataset=ds, prod_config=self.config,
                                campaign=self.source, created_by='owner')
        return ds

    def test_newest_produced_edition_is_the_source(self):
        older_s = SimuTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
        newer_s = SimuTag.objects.create(tag_number=next(NUMBERS), created_by='owner')
        older = self.produced(self.a, '26.07.10', older_s)
        newer = self.produced(self.a, '26.07.11', newer_s)
        self.assertLess(older.composed_name, newer.composed_name)  # older sorts first
        execute_campaign_instancing(SOURCE, TARGET, created_by='owner')
        edition = self.target_editions().get(physics_tag=self.a.physics_tag)
        self.assertEqual(edition.simu_tag_id, newer_s.pk)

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
        self.assertContains(after, 'still awaits a decision and has none')
        self.assertContains(after, 'editions=1')
        # the switch shows the campaign's editions, with the way back
        editions = self.plan_page(editions='1')
        self.assertFalse(editions.context['assembly'])
        self.assertContains(editions, 'Decide them')
        # every row decided: the edition view, no notice
        self.apply(self.b, 'retire')
        Proposal.objects.filter(counterpart_key=TARGET).update(status='executed')
        done = self.plan_page()
        self.assertFalse(done.context['assembly'])
        self.assertEqual(done.context['assembly_pending'], 0)
        self.assertNotContains(done, 'Decide them')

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
