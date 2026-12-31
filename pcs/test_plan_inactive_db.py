"""PostgreSQL integration tests for configurations that are no longer
active in a campaign's plan (pcs.assembly.inactive_configurations): the
plan page lists no undecided row for one without an edition in the
campaign, keeps an applied row and one with an edition there, and the
generator proposes none."""

from unittest.mock import patch

from django.test import TestCase

from pcs import assembly
from pcs.models import Campaign, Dataset, PhysicsConfig
from pcs.permanence import set_lifecycle
from pcs.test_instancing_plan_db import SOURCE, TARGET, PlanFixture, fake_key
from pcs.views import _campaign_assembly_context


@patch('pcs.physics_config.physics_config_key', fake_key)
class InactiveConfigurationTests(PlanFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.target = Campaign.objects.create(name=TARGET, created_by='owner')

    def end(self, ds, lifecycle='superseded'):
        """The configuration of ``ds`` retired, invalid, or superseded by
        the configuration of ``b``."""
        config = PhysicsConfig.objects.get(label=self.label(ds))
        replacement = (PhysicsConfig.objects.get(label=self.label(self.b))
                       if lifecycle == 'superseded' else None)
        set_lifecycle(config, lifecycle, reason='test', changed_by='owner',
                      replacement=replacement)

    def edition_in_target(self, ds):
        Dataset(detector_version=TARGET, detector_config='epic_craterlake',
                campaign=self.target, physics_tag=ds.physics_tag,
                evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                created_by='owner').save()

    def plan(self):
        """The page's rows as {label: state}, and its context."""
        context = _campaign_assembly_context(self.target)
        return {r['pc']: r['state'] for r in (context or {}).get('rows', ())}, context

    def proposed(self, *datasets, target=TARGET):
        """What the generator proposes from a completion record of
        ``datasets``: the labels, and what it skipped."""
        block = {'available': True, 'configurations': [
            {'pc': self.label(ds), 'delivered_events': 1000, 'target': 1000,
             'status': 'complete', 'priority': 1} for ds in datasets]}
        with patch('pcs.assembly.campaign_completion', return_value=block):
            built = assembly.build_assembly_items(SOURCE, target)
        return {item['pc'] for item in built['items']}, built['skipped']

    def test_no_undecided_row_whatever_ended_it(self):
        for lifecycle in ('retired', 'invalid', 'superseded'):
            ended = self.configuration()
            self.propose(ended)
            self.end(ended, lifecycle)
        self.propose(self.b)
        rows, context = self.plan()
        self.assertEqual(rows, {self.label(self.b): 'proposed'})
        self.assertEqual((context['total'], context['proposed']), (1, 1))

    def test_no_denied_row(self):
        self.propose(self.a, status='denied')
        self.propose(self.b, status='denied')
        self.end(self.a)
        rows, context = self.plan()
        self.assertEqual(rows, {self.label(self.b): 'denied'})
        self.assertEqual(context['denied'], 1)

    def test_nothing_else_in_the_plan_is_no_plan(self):
        self.propose(self.a)
        self.end(self.a)
        self.assertIsNone(self.plan()[1])

    def test_an_applied_row_stays(self):
        self.apply(self.a, 'include', target=1000, priority=1)
        self.end(self.a)
        self.assertEqual(self.plan()[0], {self.label(self.a): 'approved'})
        # and stays when it is proposed again
        self.propose(self.a)
        self.assertEqual(self.plan()[0], {self.label(self.a): 'proposed'})

    def test_a_row_with_an_edition_in_the_campaign_stays(self):
        self.propose(self.a)
        self.edition_in_target(self.a)
        self.end(self.a)
        self.assertEqual(self.plan()[0], {self.label(self.a): 'proposed'})

    def test_active_rows_are_as_before(self):
        self.propose(self.a)
        self.propose(self.b, status='denied')
        self.assertEqual(self.plan()[0], {self.label(self.a): 'proposed',
                                          self.label(self.b): 'denied'})

    def test_none_is_proposed_from_the_source_campaign(self):
        self.end(self.a)
        labels, skipped = self.proposed(self.a, self.b, target=None)
        self.assertEqual(labels, {self.label(self.b)})
        self.assertEqual(skipped, {'no_basis': 0, 'not_active': 1, 'decided': 0})

    def test_none_is_proposed_as_added_in_pcs(self):
        """Neither a configuration newer than the campaign nor one with an
        edition in it."""
        newer, ended_newer = self.configuration(), self.configuration()
        self.edition_in_target(self.a)
        self.edition_in_target(self.b)
        self.end(self.a)
        self.end(ended_newer)
        self.assertEqual(self.proposed()[0],
                         {self.label(newer), self.label(self.b)})
