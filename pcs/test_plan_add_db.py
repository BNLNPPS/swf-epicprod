"""PostgreSQL integration tests for adding rows to a campaign's plan by
hand (pcs.assembly.propose_unlisted, POST /plan/add/): what the page
offers, who may add it, the numbers a row opens at, and that the nightly
generator leaves a row somebody has added or decided as it is."""

import json
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from ai.models import Proposal
from ai.services import proposal_decide
from pcs import assembly
from pcs.models import Campaign, Dataset, PhysicsConfig, ProdTask
from pcs.permanence import set_lifecycle
from pcs.services import campaign_plan_get, dataset_expected_events_set
from pcs.test_instancing_plan_db import SOURCE, TARGET, PlanFixture, fake_key


class AddRows(PlanFixture, TestCase):
    def setUp(self):
        super().setUp()
        key = patch('pcs.physics_config.physics_config_key', fake_key)
        key.start()  # setUp makes editions too
        self.addCleanup(key.stop)
        Campaign.objects.filter(pk=self.source.pk).update(lifecycle='current')
        self.target = Campaign.objects.create(name=TARGET, lifecycle='future',
                                              created_by='owner')
        # The campaign is planned row by row, and self.b is made in it.
        self.apply(self.a, 'include', target=1000, priority=2)
        self.edition = self.make(self.b)
        self.new = self.label(self.b)
        for p in (patch('monitor_app.authority.may_set_priority',
                        lambda u: u in ('pac', 'operator')),
                  patch('pcs.submission_authority.may_queue', lambda u: u == 'operator')):
            p.start()
            self.addCleanup(p.stop)
        for name in ('operator', 'pac', 'reader'):
            get_user_model().objects.create_user(name)

    def make(self, ds, target=400_000, priority=3):
        """An edition of ``ds``'s configuration in the campaign, with its
        draft task, as a person makes them in PCS."""
        edition = Dataset(detector_version='26.12.1', detector_config='epic_craterlake',
                          campaign=self.target, physics_tag=ds.physics_tag,
                          evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                          created_by='owner')
        edition.save()
        ProdTask.objects.create(name=edition.composed_name, status='draft',
                                dataset=edition, prod_config=self.config,
                                campaign=self.target, priority=priority,
                                created_by='owner')
        if target:
            dataset_expected_events_set(
                [{'name': edition.composed_name, 'expected_events': target,
                  'source': 'included'}], 'test', changed_by='owner')
        return edition

    def add(self, *labels, who='pac', campaign=TARGET):
        self.client.force_login(get_user_model().objects.get(username=who))
        return self.client.post(
            reverse('pcs:plan_add_rows'),
            json.dumps({'campaign': campaign, 'pcs': list(labels)}),
            content_type='application/json')

    def page(self, who='pac', **query):
        self.client.force_login(get_user_model().objects.get(username=who))
        return self.client.get(reverse('pcs:pcs_campaign_plan'),
                               {'campaign': TARGET, **query}).content.decode()

    def pending(self):
        return {p.subject_key: (p.payload['target_events'], p.payload['priority'])
                for p in Proposal.objects.filter(action='campaign_plan', status='proposed',
                                                 counterpart_key=TARGET)}

    def nightly(self):
        block = {'available': True, 'configurations': [
            {'pc': self.label(self.a), 'delivered_events': 1000, 'target': 1000,
             'status': 'complete', 'priority': 2}]}
        with patch('pcs.assembly.campaign_completion', return_value=block):
            return assembly.propose_campaign_assembly(SOURCE, TARGET, created_by='cron')

    def test_the_page_offers_it_and_the_button_adds_it(self):
        for view in ('0', '1'):
            page = self.page(editions=view)
            self.assertEqual(re.search(r'data-pcs="([^"]*)"', page).group(1), self.new)
        result = self.add(self.new)
        self.assertEqual((result.status_code, result.json()),
                         (200, {'added': [self.new], 'left': []}))
        self.assertEqual(self.pending(), {self.new: (400_000, 3)})
        page = self.page(editions='0')
        self.assertNotIn('id="pl-add"', page)
        self.assertIn(f'id="pc-{self.new}"', page)

    def test_only_who_decides_rows(self):
        self.assertNotIn('id="pl-add"', self.page('reader'))
        refused = self.add(self.new, who='reader')
        self.assertEqual(refused.status_code, 403)
        self.assertIn('PAC', refused.json()['error'])
        self.assertEqual(self.pending(), {})
        self.assertEqual(self.add(self.new, who='operator').json()['added'], [self.new])

    def test_a_row_opens_blank_where_the_task_has_no_number(self):
        bare = self.configuration()
        self.make(bare, target=None, priority=None)
        self.add(self.label(bare))
        self.assertEqual(self.pending(), {self.label(bare): (None, None)})

    def test_what_is_left_says_why(self):
        ended, elsewhere = self.configuration(), self.configuration()
        self.make(ended)
        set_lifecycle(PhysicsConfig.objects.get(label=self.label(ended)), 'retired',
                      reason='test', changed_by='owner')
        self.add(self.new)
        result = self.add(self.new, self.label(ended), self.label(elsewhere), 'pc999999').json()
        self.assertEqual(result['added'], [])
        self.assertEqual({row['pc']: row['why'] for row in result['left']}, {
            self.new: 'it is on the plan already',
            self.label(ended): 'it is retired, invalid or superseded',
            self.label(elsewhere): f'it has no edition in {TARGET}',
            'pc999999': 'there is no such configuration'})

    def test_a_campaign_without_a_plan_gets_no_first_row(self):
        self.assertEqual(assembly.unlisted_configurations(self.source), [])
        refused = self.add(self.new, campaign=SOURCE)
        self.assertEqual(refused.status_code, 400)
        self.assertIn('no plan', refused.json()['detail'])
        Campaign.objects.filter(pk=self.target.pk).update(lifecycle='last')
        self.assertEqual(self.add(self.new).status_code, 400)

    def test_the_nightly_run_leaves_the_row_as_it_is(self):
        self.add(self.new)
        row = Proposal.objects.get(subject_key=self.new)
        self.assertEqual(self.nightly()['proposed'], [])
        self.assertEqual(Proposal.objects.get(subject_key=self.new).pk, row.pk)
        # decided, at other numbers than the task's: not proposed again
        proposal_decide([], 'approve', decided_by='pac', proposal_ids=[row.pk],
                        amendments={str(row.pk): {'target_events': 500_000, 'priority': 1}})
        self.assertEqual(campaign_plan_get(TARGET)[self.new]['target_events'], 500_000)
        self.assertEqual(self.nightly()['proposed'], [])
        self.assertEqual(self.pending(), {})

    def test_a_denied_row_stays_denied(self):
        self.add(self.new)
        row = Proposal.objects.get(subject_key=self.new)
        proposal_decide([], 'deny', decided_by='pac', proposal_ids=[row.pk])
        dataset_expected_events_set(
            [{'name': self.edition.composed_name, 'expected_events': 900_000,
              'source': 'included'}], 'test', changed_by='owner')
        self.assertEqual(self.nightly()['proposed'], [])
        self.assertEqual(self.add(self.new).json()['added'], [])
        self.assertEqual(self.pending(), {})

    def test_the_nightly_run_adds_what_nobody_added(self):
        self.assertEqual(self.nightly()['proposed'], [self.new])
        self.assertEqual(self.pending(), {self.new: (400_000, 3)})
