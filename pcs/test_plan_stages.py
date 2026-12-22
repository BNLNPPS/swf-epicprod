"""The plan page's steps (pcs.plan_stages) and its one-spelling filter
values (pcs.plan_options): the pure rules, then the two endpoints by role
on real tasks."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pcs import plan_options as po, plan_stages as ps
from pcs.models import Campaign, PandaTasks, ProdTask
from pcs.test_instancing_plan_db import SOURCE, TARGET, PlanFixture, fake_key


class Stages(SimpleTestCase):
    def test_task_state(self):
        for args, want in (
                (('draft', None, {}), ps.DRAFT), (('draft', None, None), ps.DRAFT),
                (('draft', None, {'queued': {'by': 'x'}}), ps.BUFFER),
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

    def test_bad_calls_say_what_is_wrong(self):
        for body, status in (({'pcs': []}, 400), ({'pcs': 'pc1'}, 400), ({'pcs': [1]}, 400),
                             ({'pcs': [f'pc{i}' for i in range(101)]}, 400),
                             ({'pcs': ['pc1'], 'campaign': 'nosuch'}, 404)):
            for step in ('plan_create_drafts', 'plan_queue_rows'):
                with self.subTest(step=step, body=str(body)[:40]):
                    self.assertEqual(self.post('operator', step, **body).status_code, status)
