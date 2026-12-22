"""The plan page's steps (pcs.plan_stages) and its one-spelling filter
values (pcs.plan_options): the pure rules, then the two endpoints by role
on real tasks."""

import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from pcs import plan_options as po, plan_stages as ps
from pcs.models import Campaign, Dataset, PandaTasks, ProdTask
from pcs.services import dataset_expected_events_set
from pcs.test_instancing_plan_db import SOURCE, TARGET, PlanFixture, fake_key


class Stages(SimpleTestCase):
    def test_task_state(self):
        for args, want in (
                (('draft', None, {}), ps.DRAFT), (('draft', None, None), ps.DRAFT),
                (('draft', None, {'queued': {'by': 'x'}}), ps.BUFFER),
                (('draft', None, {'queued': None}), ps.BUFFER),
                (('ready', None, {}), ps.BUFFER),
                (('ready', 42, {}), ps.PANDA), (('submitted', None, {}), ps.PANDA),
                (('draft', None, {'queued': {}}, True), ps.PANDA)):
            with self.subTest(args=args):
                self.assertEqual(ps.task_state(*args), want)

    def test_stage_of(self):
        draft = {'stage': ps.DRAFT}
        for args, want in (
                (('proposed', 'include', draft), ps.DECIDE),
                (('denied', 'include', draft), ps.ASIDE),
                (('approved', 'defer', draft), ps.ASIDE),
                (('approved', 'include', None), ps.APPROVED),
                (('approved', 'include', draft), ps.DRAFT),
                (('approved', 'include', {'stage': ps.PANDA}, True), ps.DELIVERED)):
            with self.subTest(args=args):
                self.assertEqual(ps.stage_of(*args), want)

    def test_opening_choice_never_speaks_for_a_convener(self):
        agree = {'state': 'agree', 'disposition': 'defer'}
        keep = {'state': 'agree', 'disposition': 'include'}
        for consensus, disposition, delivered, want in (
                (agree, 'include', 5, 'defer'), (keep, 'defer', 5, 'include'),
                (keep, 'include', 0, ''), (agree, 'include', 0, 'defer'),
                (keep, 'include', None, 'include'),
                ({'state': 'none'}, 'retire', 5, 'retire'),
                ({'state': 'none'}, 'include', 0, ''),
                ({'state': 'waiting'}, 'include', 5, ''),
                ({'state': 'partial'}, 'include', 5, ''),
                ({'state': 'differ'}, 'include', 5, ''), (None, 'include', 5, '')):
            with self.subTest(consensus=consensus, disposition=disposition,
                              delivered=delivered):
                self.assertEqual(ps.opening_choice(consensus, disposition, delivered), want)


class Options(SimpleTestCase):
    def test_one_spelling_for_one_thing(self):
        for function, value, want in (
                (po.generator, 'pythia6 6-eic.1.0.0', 'pythia6-eic 1.0.0'),
                (po.generator, 'pythia6-eic 1.0.0', 'pythia6-eic 1.0.0'),
                (po.generator, 'pythia6 6-eic', 'pythia6-eic (version not recorded)'),
                (po.generator, 'pythia6 6.428-1.0', 'pythia6 6.428-1.0'),
                (po.generator, 'djangoh 4.6.21 Rad', 'djangoh 4.6.21 Rad'),
                (po.generator, 'unrecorded unrecorded', 'unrecorded'),
                (po.q2, 'minQ2=10', 'above 10'), (po.q2, 'q2_10toINF', 'above 10'),
                (po.q2, 'q2_1to1000', '1 to 1000'), (po.q2, 'q2_1_1000', '1 to 1000'),
                (po.q2, 'q2_nocut', 'no cut'), (po.q2, 'q2_100', 'q2_100'),
                (po.sample, 'GoldCoat.5um', 'Gold coating 5um'),
                (po.sample, '3to50deg.gOP000021', '3to50deg, numbered samples'),
                (po.sample, 'dataprod_rel_1.0.0.10x275', 'dataprod_rel_1.0.0'),
                (po.sample, 'electron.brems.X.18x275.10000Ahr.MachineRuntime50s',
                 'electron.brems 50s'),
                (po.sample, 'proton.100GeV', 'proton.100GeV'), (po.sample, '', '')):
            with self.subTest(value=value):
                self.assertEqual(function(value), want)
                self.assertEqual(function(want), want)

    def test_a_beam_is_read_from_the_sample_where_none_is_recorded(self):
        for args, want in ((('10x100', 'x.18x275'), '10x100'), (('', 'x.18x275.10000Ahr'), '18x275'),
                           (('', 'a.18x137.5.b'), '18x137.5'), (('', 'eta0.5'), '')):
            self.assertEqual(po.beam(*args), want)


class Opening(SimpleTestCase):
    def test_what_a_row_opens_on(self):
        from pcs.views import _assembly_opening
        agree = {'state': 'agree', 'disposition': 'include', 'target_events': 7000}
        for given, want in (
                # the conveners' size, also where the row still needs a choice
                ({'consensus': agree, 'source_delivered': 5}, ('include', '', 7000)),
                ({'consensus': agree, 'source_delivered': 0}, ('', 'run', 7000)),
                # in the source with no delivery on record: a person looks
                ({'consensus': {'state': 'none'}, 'source_delivered': None}, ('', 'run', 1000)),
                ({'consensus': {'state': 'none'}, 'in_source': False}, ('include', '', 1000)),
                ({'consensus': {'state': 'differ'}, 'source_delivered': 5}, ('', 'differ', 1000)),
                ({'consensus': {'state': 'partial'}, 'source_delivered': 5}, ('', 'conveners', 1000))):
            r = {'state': 'proposed', 'disposition': 'include', 'target_events': 1000,
                 'in_source': True, **given}
            with self.subTest(given=given):
                _assembly_opening([r], object())
                self.assertEqual((r['choice'], r['left_for'], r['open_target']), want)


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class Steps(PlanFixture, TestCase):
    def setUp(self):
        super().setUp()
        Campaign.objects.filter(pk=self.source.pk).update(lifecycle='current')
        Campaign.objects.create(name=TARGET, lifecycle='future', created_by='owner')
        self.apply(self.a, 'include', target=1000, priority=2)
        self.apply(self.b, 'defer')
        for p in (patch('pcs.submission_authority.may_queue', lambda u: u == 'operator'),
                  patch('pcs.services.prodtask_readiness_problems', lambda *a, **k: [])):
            p.start()
            self.addCleanup(p.stop)
        for name in ('operator', 'pac'):
            get_user_model().objects.create_user(name)

    def post(self, who, step, **body):
        self.client.force_login(get_user_model().objects.get(username=who))
        return self.client.post(reverse(f'pcs:{step}'), json.dumps({'campaign': TARGET, **body}),
                                content_type='application/json')

    def create(self, **body):
        both = [self.label(self.a), self.label(self.b)]
        return self.post('operator', 'plan_create_drafts', **{'pcs': both, **body})

    def test_only_operations_and_whatever_the_knob_says(self):
        for step in ('plan_create_drafts', 'plan_queue_rows'):
            response = self.post('pac', step, pcs=[self.label(self.a)])
            self.assertEqual(response.status_code, 403)
            self.assertIn('Operations queues', response.json()['detail'])
        self.assertFalse(self.target_editions().exists())

    def test_from_approved_to_the_buffer_and_back(self):
        a, b = self.label(self.a), self.label(self.b)
        made = self.create(release='26.12.1')
        self.assertEqual(made.status_code, 200, made.content)
        self.assertEqual((len(made.json()['created']), made.json()['release']), (1, '26.12.1'))
        self.assertEqual(self.create().json()['created'], [])  # nothing left to make
        result = self.post('operator', 'plan_queue_rows', pcs=[a, b]).json()
        self.assertEqual(result['queued'], [a])
        self.assertEqual([row['pc'] for row in result['left']], [b])
        task = ProdTask.objects.get(campaign__name=TARGET)
        self.assertTrue(task.overrides['queued'])
        again = self.post('operator', 'plan_queue_rows', pcs=[a]).json()
        self.assertEqual(again['queued'], [])
        self.assertIn('already in the ready buffer', again['left'][0]['why'])
        back = self.post('operator', 'plan_queue_rows', pcs=[a, b], take_back=True).json()
        self.assertEqual(back['taken'], [a])
        task.refresh_from_db()
        self.assertFalse((task.overrides or {}).get('queued'))

    def test_a_draft_the_plan_no_longer_includes_needs_a_reason(self):
        a = self.label(self.a)
        self.create()
        self.apply(self.a, 'retire')
        left = self.post('operator', 'plan_queue_rows', pcs=[a]).json()
        self.assertEqual(left['queued'], [])
        self.assertTrue(left['left'][0]['needs_reason'])
        self.assertEqual(self.post('operator', 'plan_queue_rows', pcs=[a],
                                   reason='asked for').json()['queued'], [a])

    def test_a_task_on_its_way_or_not_ready_is_left(self):
        a = self.label(self.a)
        self.create()
        task = ProdTask.objects.get(campaign__name=TARGET)
        with patch('pcs.services.prodtask_readiness_problems', lambda *x, **k: ['No input.']):
            left = self.post('operator', 'plan_queue_rows', pcs=[a]).json()
        self.assertEqual((left['queued'], left['left'][0]['why']), ([], 'No input.'))
        PandaTasks.objects.create(prod_task=task, task_name='x', status_snapshot='')
        left = self.post('operator', 'plan_queue_rows', pcs=[a]).json()
        self.assertEqual((left['queued'], left['left'][0]['why']), ([], 'already in PanDA'))

    def queue(self, *labels, **body):
        return self.post('operator', 'plan_queue_rows',
                         pcs=list(labels) or [self.label(self.a)], **body).json()

    def decided(self, days, **numbers):
        """The row's entry as decided ``days`` from now, at these numbers."""
        campaign = Campaign.objects.get(name=TARGET)
        campaign.data['plan'][self.label(self.a)].update(
            updated_at=(timezone.now() + timedelta(days=days)).isoformat(), **numbers)
        campaign.save()

    def made(self):
        task = ProdTask.objects.select_related('dataset').get(campaign__name=TARGET)
        return task.dataset.expected_events, task.dataset.expected_events_source, task.priority

    def test_a_draft_takes_the_numbers_approved_after_it_was_made(self):
        self.create()
        self.assertEqual(self.made(), (1000, 'included', 2))
        self.decided(1, target_events=5000, priority=1)
        self.assertEqual(self.queue()['queued'], [self.label(self.a)])
        self.assertEqual(self.made(), (5000, 'included', 1))

    def test_a_requested_size_gives_way_to_the_plans(self):
        self.create()
        Dataset.objects.filter(campaign__name=TARGET).update(
            expected_events=9000, expected_events_source='requested')
        self.assertEqual(self.queue()['queued'], [self.label(self.a)])
        self.assertEqual(self.made()[:2], (1000, 'included'))

    def test_a_target_set_on_the_task_since_is_not_overwritten(self):
        self.create()
        edition = Dataset.objects.get(campaign__name=TARGET)
        dataset_expected_events_set([{'name': edition.composed_name, 'expected_events': 7000,
                                      'source': 'included'}], '', changed_by='pac')
        left = self.queue()
        self.assertEqual(left['queued'], [])
        self.assertIn('7,000', left['left'][0]['why'])
        self.assertIn('1,000', left['left'][0]['why'])
        self.assertEqual(self.made()[0], 7000)

    def test_the_later_of_approval_and_edit_decides_the_target(self):
        self.create()
        ProdTask.objects.filter(campaign__name=TARGET).update(
            created_at=timezone.now() - timedelta(days=3))
        edition = Dataset.objects.get(campaign__name=TARGET)
        dataset_expected_events_set([{'name': edition.composed_name, 'expected_events': 7000,
                                      'source': 'included'}], '', changed_by='pac')
        self.decided(-1, target_events=5000)     # approved again, then edited by hand
        self.assertIn('7,000', self.queue()['left'][0]['why'])
        self.decided(1, target_events=5000)      # edited by hand, then approved again
        self.assertEqual(self.queue()['queued'], [self.label(self.a)])
        self.assertEqual(self.made()[0], 5000)

    def test_a_second_draft_beside_a_running_task_is_not_sent(self):
        self.create()
        first = ProdTask.objects.get(campaign__name=TARGET)
        ProdTask.objects.filter(pk=first.pk).update(status='submitted', panda_task_id=42)
        ProdTask.objects.create(name='again', dataset=first.dataset, campaign=first.campaign,
                                prod_config=first.prod_config, created_by='x')
        state = ps.campaign_task_states(first.campaign)[self.label(self.a)]
        self.assertEqual((state['stage'], state['pk']), (ps.PANDA, first.pk))
        self.assertEqual(self.queue()['left'][0]['why'], 'already in PanDA')
        ProdTask.objects.filter(pk=first.pk).update(status='failed')
        self.assertEqual(self.queue()['queued'], [self.label(self.a)])

    def test_a_withdrawn_release_is_neither_queued_nor_made(self):
        self.create()
        campaign = Campaign.objects.get(name=TARGET)
        campaign.data['withdrawn_editions'] = {'26.12.0': {'note': 'bad'}}
        campaign.save()
        self.assertIn('withdrawn', self.queue()['left'][0]['why'])
        for body in ({}, {'release': '26.12.0'}):
            refused = self.create(**body)
            self.assertEqual(refused.status_code, 400)
            self.assertIn('26.12.0 is withdrawn', refused.json()['detail'])

    def test_a_row_that_gets_no_draft_says_why(self):
        self.propose(third := self.configuration())
        a, b, c = (self.label(x) for x in (self.a, self.b, third))
        made = self.post('operator', 'plan_create_drafts', pcs=[a, b, c, 'pc999999']).json()
        why = {row['pc']: row['why'] for row in made['left']}
        self.assertEqual(set(why), {b, c, 'pc999999'})
        self.assertIn('deferred', why[b])
        self.assertIn('not approved', why[c])
        self.assertIn(f'not in {SOURCE}', why['pc999999'])
        ProdTask.objects.filter(campaign__name=TARGET).delete()
        left = self.create(pcs=[a]).json()['left']
        self.assertIn('without a task', left[0]['why'])

    def test_one_bad_row_does_not_stop_the_rest(self):
        self.apply(self.b, 'include', target=1000, priority=2)
        self.create()
        a, b = self.label(self.a), self.label(self.b)

        def readiness(task, plan=None):
            if task.dataset.physics_config.label == a:
                raise TypeError('ram_count')
            return []
        with patch('pcs.services.prodtask_readiness_problems', readiness):
            result = self.queue(a, b)
        self.assertEqual(result['queued'], [b])
        self.assertIn('TypeError', result['left'][0]['why'])

    def test_a_locked_task_is_not_said_to_be_taken_back(self):
        self.create()
        ProdTask.objects.filter(campaign__name=TARGET).update(
            status='ready', overrides={'queued': {'by': 'operator'}})
        back = self.queue(take_back=True)
        self.assertEqual(back['taken'], [])
        self.assertIn('locked', back['left'][0]['why'])

    def test_a_task_sent_meanwhile_is_not_marked_again(self):
        self.create()
        task = ProdTask.objects.get(campaign__name=TARGET)
        states = ps.campaign_task_states(task.campaign)
        ProdTask.objects.filter(pk=task.pk).update(status='submitted', panda_task_id=42)
        with patch('pcs.plan_stages.campaign_task_states', lambda c: states):
            left = self.queue()
        self.assertIn('meanwhile', left['left'][0]['why'])
        task.refresh_from_db()
        self.assertNotIn('queued', task.overrides or {})

    def test_bad_calls_say_what_is_wrong(self):
        for body, status in (({'pcs': []}, 400), ({'pcs': 'pc1'}, 400), ({'pcs': [1]}, 400),
                             ({'pcs': [f'pc{i}' for i in range(101)]}, 400),
                             ({'pcs': ['pc1'], 'campaign': 'nosuch'}, 404)):
            for step in ('plan_create_drafts', 'plan_queue_rows'):
                with self.subTest(step=step, body=str(body)[:40]):
                    self.assertEqual(self.post('operator', step, **body).status_code, status)
