"""PostgreSQL integration tests for adding rows to a campaign's plan by
hand (pcs.assembly.propose_unlisted, POST /plan/add/): what the page
offers, who may add it, the numbers a row opens at, and what the nightly
generator does with a row somebody has added or decided."""

import json
import re
import threading
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

from ai.models import Proposal
from ai.services import proposal_decide
from pcs import assembly
from pcs.models import Campaign, Dataset, PhysicsConfig, ProdTask
from pcs.permanence import set_lifecycle
from pcs.services import campaign_plan_get, dataset_expected_events_set
from pcs.test_instancing_plan_db import (SOURCE, TARGET, CommittedRows,
                                         PlanFixture, fake_key)


class AddFixture(PlanFixture):
    """A campaign planned row by row, and self.b with an edition and a
    draft task in it but no row. self.b also has an edition in the source
    campaign."""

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

    def make(self, ds, target=400_000, priority=3, metadata=None, status='draft',
             source='included'):
        """An edition of ``ds``'s configuration in the campaign, with its
        task, as a person makes them in PCS."""
        edition = Dataset(detector_version='26.12.1', detector_config='epic_craterlake',
                          campaign=self.target, physics_tag=ds.physics_tag,
                          evgen_tag=self.e, simu_tag=self.s, reco_tag=self.r,
                          metadata=metadata or {}, created_by='owner')
        edition.save()
        ProdTask.objects.create(name=edition.composed_name, status=status,
                                dataset=edition, prod_config=self.config,
                                campaign=self.target, priority=priority,
                                created_by='owner')
        if target:
            self.set_target(edition, target, source)
        return edition

    def set_target(self, edition, target, source='included'):
        dataset_expected_events_set(
            [{'name': edition.composed_name, 'expected_events': target,
              'source': source}], 'test', changed_by='owner')

    def task(self, edition):
        return ProdTask.objects.filter(dataset=edition)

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

    def nightly(self, *also):
        """One run of the generator, with self.a and ``also`` in the source
        campaign's record; the labels it proposed."""
        block = {'available': True, 'configurations': [
            {'pc': self.label(ds), 'delivered_events': 1000, 'target': 1000,
             'status': 'complete', 'priority': 2} for ds in (self.a, *also)]}
        with patch('pcs.assembly.campaign_completion', return_value=block):
            return assembly.propose_campaign_assembly(
                SOURCE, TARGET, created_by='cron')['proposed']

    def decide(self, decision, **numbers):
        row = Proposal.objects.get(subject_key=self.new, status='proposed')
        proposal_decide([], decision, decided_by='pac', proposal_ids=[row.pk],
                        amendments={str(row.pk): numbers} if numbers else None)


class AddRows(AddFixture, TestCase):
    def test_the_page_offers_it_and_the_button_adds_it(self):
        other = self.configuration()
        self.make(other)
        both = [self.new, self.label(other)]
        for view in ('0', '1'):
            tag = re.search(r'<button[^>]*id="pl-add"[^>]*>', self.page(editions=view)).group(0)
            for want in (f'data-pcs="{" ".join(both)}"', f'data-campaign="{TARGET}"',
                         f'data-url="{reverse("pcs:plan_add_rows")}"', 'data-batch="100"'):
                self.assertIn(want, tag)
        self.assertNotIn('id="pl-add"', self.page(user_view='1'))
        result = self.add(*both)
        self.assertEqual((result.status_code, result.json()),
                         (200, {'added': both, 'left': []}))
        self.assertEqual(self.pending(), dict.fromkeys(both, (400_000, 3)))
        page = self.page(editions='0')
        self.assertNotIn('id="pl-add"', page)
        self.assertIn(f'id="pc-{self.new}"', page)

    def test_a_row_is_an_include_that_names_who_added_it(self):
        self.add(self.new.upper(), f' {self.new} ')
        row = Proposal.objects.get(subject_key=self.new)
        self.assertEqual((row.payload['disposition'], row.created_by, row.proposer),
                         ('include', 'pac', assembly.PROPOSER))
        self.assertRegex(row.batch_id, r'^added-26\.12-pac-\d{4}-\d\d-\d\d$')

    def test_only_who_decides_rows(self):
        self.assertNotIn('id="pl-add"', self.page('reader'))
        refused = self.add(self.new, who='reader')
        self.assertEqual(refused.status_code, 403)
        self.assertIn('Rows are added', refused.json()['detail'])
        self.client.logout()

        def with_token(who):
            token = Token.objects.create(user=get_user_model().objects.get(username=who))
            return self.client.post(
                reverse('pcs:plan_add_rows'), json.dumps({'campaign': TARGET, 'pcs': [self.new]}),
                content_type='application/json', HTTP_AUTHORIZATION=f'Token {token.key}')
        self.assertEqual(with_token('reader').status_code, 403)
        self.assertEqual(self.pending(), {})
        self.assertEqual(with_token('operator').json()['added'], [self.new])

    def test_a_row_opens_at_what_its_task_would_run_at(self):
        """The rules the submission reads: a target of any source on any
        edition of the campaign, and a priority the request keeps."""
        requested, blank, odd = (self.configuration() for _ in range(3))
        edition = self.make(requested, target=5_000_000, priority=None, source='requested')
        self.make(blank, target=None, priority=None)
        self.make(odd, priority=0)
        level = {self.label(requested): 1}
        with patch('pcs.services.pc_anchored_request_priority',
                   lambda pc, campaign: level.get(PhysicsConfig.objects.get(pk=pc).label)):
            self.add(*(self.label(ds) for ds in (requested, blank, odd)))
        self.assertEqual(self.pending(), {
            self.label(requested): (5_000_000, 1), self.label(blank): (None, None),
            self.label(odd): (400_000, None)})
        self.assertEqual(edition.physics_config.label, self.label(requested))

    def test_what_is_made_leaves_out_trials_and_past_output(self):
        trial, past = self.configuration(), self.configuration()
        self.make(trial, metadata={'trial': 1})
        self.make(past, status='past_output')
        self.assertEqual(list(assembly.unlisted_configurations(self.target)), [self.new])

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

    def test_which_campaigns_take_rows(self):
        refused = self.add(self.new, campaign=SOURCE)
        self.assertEqual(refused.status_code, 400)
        self.assertIn('not planned row by row', refused.json()['detail'])
        Campaign.objects.filter(pk=self.source.pk).update(lifecycle='past')
        state = Campaign.objects.filter(pk=self.target.pk)
        for lifecycle, plan, offered in (
                ('current', True, True), ('last', True, False), ('future', True, True),
                # proposals alone are a plan only before the campaign runs
                ('future', False, True), ('current', False, False)):
            state.update(lifecycle=lifecycle)
            if not plan:
                state.update(data={})
                Proposal.objects.all().delete()
                self.propose(self.a)
            with self.subTest(lifecycle=lifecycle, plan=plan):
                self.assertEqual(
                    list(assembly.unlisted_configurations(state.get())),
                    [self.new] if offered else [])
        state.update(lifecycle='last')
        self.assertIn('is over', self.add(self.new).json()['detail'])

    def test_a_denial_in_another_campaign_does_not_count(self):
        Proposal.objects.create(
            action='campaign_plan', subject_type='physics_config', subject_key=self.new,
            counterpart_key=SOURCE, payload={}, comment='x', proposer='t',
            input_hash='h', status='denied', created_by='t')
        self.assertEqual(self.add(self.new).json()['added'], [self.new])

    def test_what_is_not_a_name_is_refused_not_an_error(self):
        self.client.force_login(get_user_model().objects.get(username='pac'))
        for body, status in (([], 400), ('x', 400), (None, 400),
                             ({'campaign': TARGET}, 400), ({'campaign': TARGET, 'pcs': []}, 400),
                             ({'campaign': TARGET, 'pcs': 'pc1'}, 400),
                             ({'campaign': TARGET, 'pcs': ['pc1\x00']}, 400),
                             ({'campaign': TARGET, 'pcs': ['\ud800']}, 400),
                             ({'campaign': TARGET, 'pcs': [f'pc{n}' for n in range(101)]}, 400),
                             ({'campaign': '26\x00', 'pcs': ['pc1']}, 404),
                             ({'campaign': 'none', 'pcs': ['pc1']}, 404)):
            with self.subTest(body=str(body)[:60]):
                response = self.client.post(reverse('pcs:plan_add_rows'), json.dumps(body),
                                            content_type='application/json')
                self.assertEqual(response.status_code, status)
                self.assertTrue(response.json()['detail'])


class NightlyRun(AddFixture, TestCase):
    """What the generator does the night after, with self.b in the source
    campaign's record (at 1,000 events and priority 2) and without."""

    def both_ways(self):
        for also in ((), (self.b,)):
            with self.subTest(in_source=bool(also)):
                yield also

    def test_a_row_to_decide_follows_its_task(self):
        self.task(self.edition).update(priority=None)
        self.add(self.new)
        self.assertEqual(self.pending(), {self.new: (400_000, None)})
        for also, target in zip(self.both_ways(), (700_000, 900_000)):
            self.set_target(self.edition, target)
            self.task(self.edition).update(priority=1)
            self.assertEqual(self.nightly(*also), [self.new])
            self.assertEqual(self.pending(), {self.new: (target, 1)})
            row = Proposal.objects.get(subject_key=self.new, status='proposed')
            self.assertEqual(self.nightly(*also), [])  # nothing changed: the same row
            self.assertEqual(Proposal.objects.get(
                subject_key=self.new, status='proposed').pk, row.pk)

    def test_a_decided_row_is_not_proposed_again(self):
        self.add(self.new)
        self.decide('approve', target_events=500_000, priority=1)
        self.assertEqual(campaign_plan_get(TARGET)[self.new]['target_events'], 500_000)
        for also in self.both_ways():
            self.assertEqual((self.nightly(*also), self.pending()), ([], {}))

    def test_a_retired_or_deferred_row_is_not_proposed_again(self):
        for disposition in ('retire', 'defer'):
            self.apply(self.b, disposition)
            self.assertEqual((self.nightly(), self.pending()), ([], {}))

    def test_a_denied_row_stays_denied(self):
        self.add(self.new)
        self.decide('deny')
        self.set_target(self.edition, 900_000)
        for also in self.both_ways():
            self.assertEqual((self.nightly(*also), self.pending()), ([], {}))
        self.assertEqual(self.add(self.new).json()['added'], [])

    def test_it_adds_what_nobody_added(self):
        self.assertEqual(self.nightly(), [self.new])
        self.assertEqual(self.pending(), {self.new: (400_000, 3)})
        # carried over from the source campaign, and once only
        Proposal.objects.all().delete()
        self.assertEqual(self.nightly(self.b), [self.new])
        self.assertEqual(self.pending(), {self.new: (1000, 2)})

    def test_a_campaign_that_does_not_exist_yet(self):
        with patch('pcs.assembly.campaign_completion',
                   return_value={'available': True, 'configurations': []}):
            self.assertEqual(assembly.build_assembly_items(SOURCE, '27.02')['items'], [])


class TwoAdds(AddFixture, CommittedRows, TransactionTestCase):
    def tearDown(self):
        Proposal.objects.filter(counterpart_key=TARGET).delete()
        get_user_model().objects.filter(username__in=('operator', 'pac', 'reader')).delete()
        super().tearDown()

    def test_two_people_adding_at_once_make_one_row(self):
        real, answers = assembly.unlisted_configurations, {}

        def slow(campaign):
            found = real(campaign)
            time.sleep(1.0)  # hold what was read while the other one starts
            return found

        def press(who):
            try:
                answers[who] = assembly.propose_unlisted(self.target, [self.new], created_by=who)
            finally:
                connections.close_all()
        with patch('pcs.assembly.unlisted_configurations', slow):
            presses = [threading.Thread(target=press, args=(who,)) for who in ('pac', 'operator')]
            for press_ in presses:
                press_.start()
            for press_ in presses:
                press_.join(timeout=30)
        self.assertEqual(sorted(len(a['added']) for a in answers.values()), [0, 1])
        self.assertEqual(Proposal.objects.filter(subject_key=self.new, status='proposed').count(), 1)
