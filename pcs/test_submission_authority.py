"""Who may queue (pcs.submission_authority): the rule by itself, then every
entrance a person has to the ready buffer, observing and enforcing, and the
machinery it leaves alone."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pcs import submission_authority as sa
from pcs.models import Campaign, Dataset, ProdTask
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
                 ('', {'overrides': {'unplaced': True}}, 'patch'),
                 # the front reads a mark by its key, whatever its value
                 ('', {'overrides': {'queued': None}}, 'patch'),
                 ('', {'overrides': {'unplaced': False}}, 'patch'))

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

    QUEUED = {'queued': {'by': 'operator', 'kind': 'submit'}}

    def hold(self, **fields):
        ProdTask.objects.filter(pk=self.task.pk).update(**{
            'status': 'draft', 'overrides': {}, 'panda_task_id': None,
            'dataset': self.a, **fields})
        self.log.clear()

    def test_what_was_let_through_is_not_swapped(self):
        self.enforce()
        for before, body, want in (
                ({'overrides': self.QUEUED}, {'dataset': self.b.pk}, 403),
                ({'overrides': self.QUEUED}, {'dataset': self.a.pk, 'description': 'x'}, 200),
                ({'overrides': self.QUEUED}, {'overrides': {}}, 200),
                ({}, {'dataset': self.b.pk}, 200),
                ({'status': 'ready', 'panda_task_id': 9}, {'panda_task_id': None}, 403),
                ({}, {'overrides': ['x']}, 400)):
            with self.subTest(before=before, body=body):
                self.hold(**before)
                response = self.call(self.member, '', body, 'patch')
                self.assertEqual(response.status_code, want, response.content[:200])

    def test_an_edit_is_asked_of_the_task_as_it_leaves_it(self):
        self.enforce()
        self.a.metadata = {'trial': 1, 'trial_events': 100}
        self.a.save()
        self.hold()
        response = self.call(self.member, '', {'status': 'ready', 'dataset': self.b.pk}, 'patch')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.call(self.member, '', {'status': 'ready'}, 'patch').status_code, 200)

    def test_an_edit_takes_a_reason_and_answers_as_submit_does(self):
        self.enforce()
        self.exclude()
        refused = self.call(self.operator, '', {'status': 'ready'}, 'patch')
        self.assertEqual(refused.status_code, 403)
        self.assertEqual((refused.json()['authority'], refused.json()['needs_reason']),
                         ('refused', True))
        response = self.call(self.operator, '', {'status': 'ready', 'reason': 'site test'}, 'patch')
        self.assertEqual(response.status_code, 200, response.content[:200])

    def edit_dataset(self, user, body):
        self.client.force_login(user)
        return self.client.patch(reverse('pcs:dataset-detail', kwargs={'pk': self.a.pk}),
                                 json.dumps(body), content_type='application/json')

    def test_an_edition_in_the_buffer_keeps_its_tags(self):
        self.enforce()
        body = {'physics_tag': self.b.physics_tag_id, 'sample_name': 'other'}
        name = self.a.composed_name
        self.hold(overrides=self.QUEUED)
        response = self.edit_dataset(self.member, body)
        self.assertEqual(response.status_code, 403, response.content[:200])
        self.assertEqual(Dataset.objects.get(pk=self.a.pk).composed_name, name)
        self.hold()
        self.assertEqual(self.edit_dataset(self.member, body).status_code, 200)

    def test_trial_marks_are_not_edited(self):
        for held, given, want in (
                ({}, {'trial': 1, 'trial_events': 100}, 400), ({}, {'trial_awaits': 'x'}, 400),
                ({'trial': 1, 'trial_events': 100}, {'trial': 1, 'trial_events': 10**8}, 400),
                ({'trial': 1, 'trial_events': 100}, {}, 400), ({}, {'note': 'x'}, 200),
                ({'trial': 1, 'trial_events': 100},
                 {'trial': 1, 'trial_events': 100, 'note': 'x'}, 200)):
            with self.subTest(held=held, given=given):
                Dataset.objects.filter(pk=self.a.pk).update(metadata=held)
                response = self.edit_dataset(self.member, {'metadata': given})
                self.assertEqual(response.status_code, want, response.content[:200])

    def test_a_trial_of_a_queued_task_is_not_queued(self):
        from pcs.trials import TRIAL_DROPPED_OVERRIDES
        self.assertLessEqual(set(sa.FEED_MARKS), set(TRIAL_DROPPED_OVERRIDES))

    def test_a_recorded_submission_does_not_lock_a_task(self):
        self.client.force_login(self.member)
        url = reverse('pcs:prod-task-record-submission') + f'?name={self.task.name}'
        response = self.client.post(url, json.dumps({'jedi_task_id': 9, 'status': 'ready'}),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.panda_task_id), ('draft', None))

    def test_a_fault_stops_nobody_while_it_only_observes(self):
        def broken(*a, **k):
            raise RuntimeError('no plan')
        for name in ('plan_standing', 'may_queue', 'enforcing'):
            with self.subTest(fault=name), patch(f'pcs.submission_authority.{name}', broken):
                self.assertIsNone(sa.refusal(self.task, 'member', 'submit'))
        with patch('pcs.submission_authority.plan_standing', broken):
            with self.assertRaises(RuntimeError):
                sa.refusal(self.task, 'member', 'submit', strict=True)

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
        self.exclude()
        refused = _prodtask_set_status_sync(self.task.name, 'ready', by='operator')
        self.assertIn('give a reason', str(refused))
        with patch('pcs.services.prodtask_readiness_problems', lambda *a, **k: []):
            done = _prodtask_set_status_sync(self.task.name, 'ready', by='operator', reason='test')
        self.assertNotIn('error', done)


class NoPlan(TestCase):
    def test_a_campaign_with_no_plan_approves_by_default(self):
        class Stub:
            campaign = Campaign(name='99.01')
            dataset_id = None
            composed_name = 'x'
        self.assertEqual(sa.plan_standing(Stub()), (True, ''))
