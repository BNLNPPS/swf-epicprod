"""Who may queue (pcs.submission_authority): the rule by itself, then every
entrance a person has to the ready buffer, observing and enforcing, and the
machinery it leaves alone."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pcs import submission_authority as sa
from pcs.models import Campaign, ProdTask
from pcs.test_instancing_plan_db import TARGET, PlanFixture, fake_key


class Rule(SimpleTestCase):
    def test_the_table(self):
        ok, no, ask = (True, False), (False, False), (False, True)
        cases = [
            # kind, ops, trial events, approved, reason -> allowed, needs a reason
            ('submit', True, None, True, '', ok),
            ('submit', True, None, False, '', ask),
            ('submit', True, None, False, '  ', ask),
            ('submit', True, None, False, 'urgent check', ok),
            ('submit', False, None, True, '', no),
            ('submit', False, None, False, 'please', no),
            ('lock', True, None, False, '', ask),
            ('lock', False, None, True, '', no),
            ('rerun', True, None, False, '', ok),
            ('rerun', False, None, True, '', no),
            ('submit', False, 10, False, '', ok),
            ('submit', False, 11, False, '', no),
            ('submit', True, 11, False, '', ok),
            ('submit', False, float('inf'), False, '', no),
        ]
        for kind, ops, events, approved, reason, want in cases:
            with self.subTest(kind=kind, ops=ops, events=events, approved=approved,
                              reason=reason):
                allowed, text, needs = sa.decide(
                    kind=kind, ops=ops, trial_events=events, trial_limit=10,
                    approved=approved, why='Not on the plan.', reason=reason)
                self.assertEqual((allowed, needs), want)
                self.assertEqual(bool(text), not allowed)

    def test_an_unknown_kind_is_an_error(self):
        with self.assertRaises(ValueError):
            sa.decide(kind='x', ops=True)


@patch('pcs.instancing.physics_config_key', fake_key)
@patch('pcs.physics_config.physics_config_key', fake_key)
class Entrances(PlanFixture, TestCase):
    """The fixture's source campaign has no plan in the making, so its tasks
    need the role only; a plan is written where approval is the question."""

    def setUp(self):
        super().setUp()
        self.member = get_user_model().objects.create_user('member')
        self.operator = get_user_model().objects.create_user('operator')
        for target, value in (
                ('monitor_app.authority.is_ops', lambda r: r == 'operator'),
                ('monitor_app.authority.may_act', lambda r: True),
                ('monitor_app.authority.get_authority', lambda u: u)):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.task = ProdTask.objects.filter(dataset=self.a).first() or self.make_task(self.a)
        self.task.status = 'draft'
        self.task.overrides = {}
        self.task.save()
        self.log = []
        p = patch('monitor_app.epicprod_logging.log_epicprod_action',
                  lambda *a, **k: self.log.append((a[1], k)))
        p.start()
        self.addCleanup(p.stop)

    def make_task(self, dataset):
        config = ProdTask.objects.exclude(prod_config=None).first()
        return ProdTask.objects.create(
            name=f'task-{dataset.pk}', dataset=dataset, campaign=self.source,
            prod_config=config.prod_config if config else None, created_by='owner')

    def enforce(self, on=True):
        p = patch('pcs.submission_authority.enforcing', lambda: on)
        p.start()
        self.addCleanup(p.stop)

    def call(self, user, action, body=None, method='post'):
        self.client.force_login(user)
        name = {'': 'prod-task-detail'}.get(action, f'prod-task-{action}')
        url = reverse(f'pcs:{name}', kwargs={'name': self.task.name})
        return getattr(self.client, method)(url, json.dumps(body or {}),
                                            content_type='application/json')

    def exclude(self, disposition='defer'):
        self.source.data = {**(self.source.data or {}), 'plan': {
            self.label(self.a): {'disposition': disposition, 'target_events': 5}}}
        self.source.save()

    def events(self):
        return [name for name, _k in self.log if name.startswith('submission_')]

    ENTRANCES = (('submit', {}, 'post'), ('lock', {}, 'post'),
                 ('set-status', {'status': 'ready'}, 'post'),
                 ('rerun-residual', {}, 'post'), ('rerun-entire-task', {}, 'post'),
                 ('', {'status': 'ready'}, 'patch'),
                 ('', {'overrides': {'queued': {'by': 'me'}}}, 'patch'),
                 ('', {'overrides': {'unplaced': True}}, 'patch'))

    def test_every_entrance_refuses_a_member_once_enforced(self):
        self.enforce()
        for action, body, method in self.ENTRANCES:
            with self.subTest(action=action, body=body):
                self.log.clear()
                response = self.call(self.member, action, body, method)
                self.assertEqual(response.status_code, 403, response.content[:200])
                self.assertIn('Operations queues', response.json()['detail'])
                self.assertEqual(self.events(), ['submission_refused'])
                self.task.refresh_from_db()
                self.assertEqual((self.task.status, self.task.overrides), ('draft', {}))

    def test_observing_refuses_nobody_and_records_who_it_would(self):
        self.enforce(False)
        for action, body, method in self.ENTRANCES:
            with self.subTest(action=action, body=body):
                self.log.clear()
                ProdTask.objects.filter(pk=self.task.pk).update(status='draft', overrides={})
                response = self.call(self.member, action, body, method)
                self.assertNotEqual(response.status_code, 403, response.content[:200])
                self.assertEqual(self.events(), ['submission_would_refuse'])

    def test_operations_queues_what_is_approved(self):
        self.enforce()
        self.exclude('include')
        response = self.call(self.operator, 'submit')
        self.assertNotEqual(response.status_code, 403, response.content[:200])
        self.assertEqual(self.events(), [])

    def test_operations_gives_a_reason_for_what_is_not(self):
        self.enforce()
        self.exclude()
        response = self.call(self.operator, 'submit')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(response.json()['needs_reason'])
        self.assertIn('defers', response.json()['detail'])
        self.log.clear()
        response = self.call(self.operator, 'submit', {'reason': 'site test'})
        self.assertNotEqual(response.status_code, 403, response.content[:200])
        self.assertEqual(self.events(), ['submission_unapproved'])

    def test_an_ordinary_edit_is_nobody_elses_business(self):
        self.enforce()
        response = self.call(self.member, '', {'description': 'a note'}, 'patch')
        self.assertNotEqual(response.status_code, 403, response.content[:200])
        # a mark already there is not set again by an edit that carries it
        ProdTask.objects.filter(pk=self.task.pk).update(overrides={'queued': {'by': 'x'}})
        response = self.call(self.member, '', {'overrides': {'queued': {'by': 'x'}, 'n': 1}},
                             'patch')
        self.assertNotEqual(response.status_code, 403, response.content[:200])
        self.assertEqual(self.events(), [])

    def test_a_small_trial_is_open_and_a_large_one_is_not(self):
        self.enforce()
        for size, refused in ((100, False), (sa.DEFAULT_TRIAL_LIMIT, False),
                              (sa.DEFAULT_TRIAL_LIMIT + 1, True), (0, True), (None, True)):
            with self.subTest(size=size):
                self.a.metadata = {'trial': True, 'trial_events': size}
                self.a.save()
                got = sa.refusal(ProdTask.objects.get(pk=self.task.pk), 'member', 'submit')
                self.assertEqual(got is not None, refused)
                self.assertIsNone(sa.refusal(ProdTask.objects.get(pk=self.task.pk),
                                             'operator', 'submit'))

    def test_the_services_machinery_calls_ask_no_one(self):
        from pcs.services import prodtask_queue_submission
        self.enforce()
        prodtask_queue_submission(task=self.task, kind='submit', changed_by='front')
        self.task.refresh_from_db()
        self.assertTrue(self.task.overrides.get('queued'))
        self.assertEqual(self.events(), [])

    def test_mcp_lock_is_held_to_the_rule(self):
        from swf_epicprod.mcp_tools.pcs import _prodtask_set_status_sync
        self.enforce()
        refused = _prodtask_set_status_sync(self.task.name, 'ready', by='member')
        self.assertIn('Operations queues', str(refused))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'draft')


class NoPlan(TestCase):
    def test_a_campaign_with_no_plan_approves_by_default(self):
        class Stub:
            campaign = Campaign(name='99.01')
            dataset_id = None
            composed_name = 'x'
        self.assertEqual(sa.plan_standing(Stub()), (True, ''))
