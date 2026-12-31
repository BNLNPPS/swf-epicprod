"""PostgreSQL integration tests for adding rows to a campaign's plan by
hand (pcs.assembly.propose_unlisted, POST /plan/add/): what the page
offers, who may add it, the numbers a row opens at, and what the nightly
generator does with a row somebody has added or decided."""

import io
import json
import re
import runpy
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from ai.models import Proposal
from ai.services import proposal_decide, proposal_undo
from pcs import assembly
from pcs.models import Campaign, Dataset, PhysicsConfig, ProdTask
from pcs.permanence import set_lifecycle
from pcs.services import (ServiceError, campaign_plan_get,
                          dataset_expected_events_set)
from pcs.test_instancing_plan_db import (SOURCE, TARGET, CommittedRows,
                                         PlanFixture, fake_key)
from pcs.views import _campaign_assembly_context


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

    def nightly(self, *also, priority=2):
        """One run of the generator, with self.a and ``also`` in the source
        campaign's record; the labels it proposed."""
        with self.record(self.a, *also, priority=priority):
            return assembly.propose_campaign_assembly(
                SOURCE, TARGET, created_by='cron')['proposed']

    def record(self, *datasets, priority=2):
        """The source campaign's completion record, of ``datasets``."""
        return patch('pcs.assembly.campaign_completion', return_value={
            'available': True, 'configurations': [
                {'pc': self.label(ds), 'delivered_events': 1000, 'target': 1000,
                 'status': 'complete', 'priority': priority} for ds in datasets]})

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

    def carried(self, disposition='include', **numbers):
        """A row carried over from the source campaign without a priority,
        decided by a person: its source edition and label."""
        ds = self.configuration()
        label = self.label(ds)
        self.assertIn(label, self.nightly(ds, priority=None))
        row = Proposal.objects.get(subject_key=label, status='proposed')
        self.assertEqual((row.payload['target_events'], row.payload['priority']), (1000, None))
        done = proposal_decide([], 'approve', decided_by='pac', proposal_ids=[row.pk],
                               amendments={str(row.pk): {'disposition': disposition, **numbers}})
        self.assertEqual(done['approved'], [row.ref])
        return ds, label

    def reopen(self, label, **fields):
        """An open proposal on a decided row, as the generator made them."""
        return Proposal.objects.create(**{
            'action': 'campaign_plan', 'subject_type': 'physics_config',
            'subject_key': label, 'counterpart_key': TARGET, 'comment': 'x',
            'payload': {'campaign': TARGET, 'disposition': 'include',
                        'target_events': 1000, 'priority': None},
            'precondition': {'prev_entry': None}, 'proposer': assembly.PROPOSER,
            'input_hash': 'h', 'status': 'proposed', 'created_by': 'cron', **fields})

    def states(self):
        rows = _campaign_assembly_context(self.target)['rows']
        return {r['pc']: (r['state'], r['disposition'], r['target_events'], r['priority'])
                for r in rows}

    def test_a_carried_over_row_stays_as_decided(self):
        """Its decision differs from what the generator would propose in
        the priority alone, in the size, or in what is done."""
        for disposition, numbers, entry in (
                ('include', {'priority': 1}, ('include', 1000, 1)),
                ('include', {'target_events': 50_000, 'priority': 1}, ('include', 50_000, 1)),
                ('defer', {}, ('defer', 1000, None)), ('retire', {}, ('retire', 1000, None))):
            with self.subTest(disposition=disposition, **numbers):
                ds, label = self.carried(disposition, **numbers)
                self.assertNotIn(label, self.nightly(ds, priority=None))
                self.assertNotIn(label, self.pending())
                self.assertEqual(self.states()[label], ('approved', *entry))

    def test_what_was_proposed_on_decided_rows_is_withdrawn(self):
        """The decision under it shows again, for a carried-over row and
        for one the source campaign does not have; a second run finds
        nothing to do."""
        ds, label = self.carried(priority=1)
        self.apply(self.b, 'retire')
        rows = [self.reopen(label),
                Proposal.objects.get(subject_key=self.new, status='proposed')]
        self.assertEqual({self.states()[pc][0] for pc in (label, self.new)}, {'proposed'})
        with patch('monitor_app.epicprod_logging.log_epicprod_action') as log:
            self.assertEqual(assembly.withdraw_from_decided(TARGET, created_by='cron'),
                             sorted([label, self.new]))
            self.assertEqual(assembly.withdraw_from_decided(TARGET, created_by='cron'), [])
        (call,) = log.call_args_list
        self.assertEqual(call.args, ('web', 'proposal_expired'))
        self.assertEqual(
            {k: call.kwargs[k] for k in ('username', 'subject_type', 'subject_key',
                                         'kind', 'withdrawn', 'pcs')},
            {'username': 'cron', 'subject_type': 'campaign', 'subject_key': TARGET,
             'kind': 'campaign_plan', 'withdrawn': 2, 'pcs': sorted([label, self.new])})
        for row in rows:
            row.refresh_from_db()
            self.assertEqual((row.status, bool(row.decided_at)), ('withdrawn', True))
        self.assertEqual((self.states()[label], self.states()[self.new]),
                         (('approved', 'include', 1000, 1), ('approved', 'retire', None, None)))

    def test_the_nightly_run_withdraws_them(self):
        ds, label = self.carried(priority=1)
        self.reopen(label)
        with patch('monitor_app.epicprod_logging.log_epicprod_action') as log:
            self.assertNotIn(label, self.nightly(ds, priority=None))
        self.assertEqual(self.states()[label], ('approved', 'include', 1000, 1))
        self.assertIn(('proposal_expired', 'cron'),
                      [(c.args[1], c.kwargs['username']) for c in log.call_args_list])

    def test_a_row_decided_during_the_run_stays_decided(self):
        """Somebody keeps it at another size after the run has read the
        plan and before it proposes."""
        ds = self.configuration()
        label = self.label(ds)
        build = assembly.build_assembly_items

        def then_decide(*args):
            built = build(*args)
            self.apply(ds, 'include', target=50_000, priority=1)
            return built
        with patch('pcs.assembly.build_assembly_items', then_decide):
            self.assertIn(label, self.nightly(ds))
        self.assertEqual(self.states()[label], ('approved', 'include', 50_000, 1))

    def test_what_a_person_asks_of_a_decided_row_stays(self):
        """A proposal somebody else made, a row put back to decide, a row
        nobody has decided, one of another campaign and another kind of
        proposal."""
        _, label = self.carried(priority=1)
        stay = [self.reopen(label, proposer='someone'),
                self.reopen(label, undone_by='pac', undone_at=timezone.now()),
                self.reopen(self.new), self.reopen(label, counterpart_key=SOURCE),
                self.reopen(label, action='ping')]
        self.assertEqual(assembly.withdraw_from_decided(TARGET), [])
        for row in stay:
            row.refresh_from_db()
            self.assertEqual(row.status, 'proposed')

    def test_a_row_put_back_to_decide_follows_the_record_again(self):
        ds, label = self.carried(priority=1)
        done = Proposal.objects.get(subject_key=label, status='executed')
        proposal_undo([], undone_by='pac', proposal_ids=[done.pk])
        self.assertEqual(self.pending()[label], (1000, None))
        self.assertIn(label, self.nightly(ds, priority=3))
        self.assertEqual(self.states()[label], ('proposed', 'include', 1000, 3))

    def test_a_row_decided_twice_and_put_back_stays_open(self):
        """The first decision is back under it, so it neither follows the
        record nor reads as decided."""
        ds, label = self.carried(priority=1)
        again = self.reopen(label, precondition={'prev_entry': {
            'disposition': 'include', 'target_events': 1000, 'priority': 1}})
        done = proposal_decide([], 'approve', decided_by='pac', proposal_ids=[again.pk],
                               amendments={str(again.pk): {'target_events': 50_000, 'priority': 1}})
        self.assertEqual(done['approved'], [again.ref])
        self.assertEqual(self.states()[label], ('approved', 'include', 50_000, 1))
        proposal_undo([], undone_by='pac', proposal_ids=[again.pk])
        self.assertNotIn(label, self.nightly(ds, priority=3))
        self.assertEqual(self.states()[label], ('proposed', 'include', 1000, None))

    def test_a_denied_carried_over_row_stays_while_its_numbers_stand(self):
        ds = self.configuration()
        label = self.label(ds)
        self.nightly(ds, priority=None)
        row = Proposal.objects.get(subject_key=label, status='proposed')
        proposal_decide([], 'deny', decided_by='pac', proposal_ids=[row.pk])
        self.assertNotIn(label, self.nightly(ds, priority=None))
        self.assertIn(label, self.nightly(ds, priority=3))

    def test_a_plan_with_every_row_decided(self):
        self.apply(self.b, 'include', target=9, priority=9)
        self.reopen(self.new)
        self.assertEqual((self.nightly(self.b), self.pending()), ([], {}))

    def test_an_empty_record_is_still_an_error(self):
        """Nothing to propose and nothing decided is a wrong record, not a
        finished plan."""
        with self.record(), self.assertRaisesRegex(ServiceError, 'no plan items'):
            assembly.propose_campaign_assembly(SOURCE, '27.02')

    def script(self, *datasets, apply=True):
        """What scripts/propose-campaign-plan.py prints."""
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'propose-campaign-plan.py'
        argv = [str(path), '--source', SOURCE, '--target', TARGET] + ['--apply'] * apply
        out = io.StringIO()
        with self.record(*datasets), patch('sys.argv', argv), redirect_stdout(out):
            runpy.run_path(str(path), run_name='__main__')
        return out.getvalue()

    def test_the_script_says_what_it_did(self):
        _, label = self.carried(priority=1)
        self.reopen(label)
        for apply, line in ((False, 'to withdraw from decided rows: 1'),
                            (True, 'withdrawn from decided rows: 1'),
                            (False, 'to withdraw from decided rows: 0')):
            with self.subTest(line=line):
                self.assertIn(line, self.script(self.a, apply=apply))
        self.apply(self.b, 'retire')  # now every row is decided
        text = self.script(self.a)
        self.assertIn(f"left as decided, of {SOURCE}'s configurations: 1", text)
        self.assertIn('proposed 0, noop 0', text)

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
