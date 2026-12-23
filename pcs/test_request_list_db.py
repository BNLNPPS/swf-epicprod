"""PostgreSQL tests of the production request list (``/pcs/requests/``): the
step each request is at, the samples operations link it to, and what each
reader may do there."""

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from monitor_app import authority

from pcs import request_steps as rs, services
from pcs.models import (Campaign, Dataset, EvgenTag, PandaTasks, PhysicsCategory, PhysicsTag,
                        ProdConfig, ProdRequest, ProdTask, RecoTag, SimuTag)

NOW = timezone.now()


class Steps(SimpleTestCase):
    """The rules, with no database."""

    def step(self, **given):
        return rs.standing(**given)

    def test_a_request_goes_through_the_steps(self):
        self.assertEqual(self.step(asked=True), (rs.REVIEW, 'review'))
        self.assertEqual(self.step(asked=True, reviewed=True), (rs.PRIORITY, 'priority'))
        self.assertEqual(self.step(asked=False), (rs.PRIORITY, 'priority'))
        self.assertEqual(self.step(asked=True, reviewed=True, priority=1), (rs.SUBMIT, 'submit'))
        self.assertEqual(self.step(priority=1, samples=2, queued=1), (rs.SUBMIT, 'submit'))
        self.assertEqual(self.step(priority=1, samples=2, queued=2), (rs.SUBMITTED, 'submitted'))

    def test_a_priority_moves_a_request_on_without_a_review(self):
        self.assertEqual(self.step(asked=True, priority=2), (rs.SUBMIT, 'submit'))

    def test_what_the_requester_owes_comes_first(self):
        self.assertEqual(self.step(missing=['x'], priority=1), (rs.REQUEST, 'missing'))
        self.assertEqual(self.step(missing=['x'], issue_at=NOW, priority=1), (rs.REQUEST, 'issue'))
        self.assertEqual(self.step(returned_at=NOW, reviewed=True, asked=True), (rs.REQUEST, 'returned'))
        self.assertEqual(self.step(missing=['x'], issue_at=NOW, queued=1), (rs.SUBMITTED, 'submitted'))

    def test_a_revision_hands_it_back_to_who_asked(self):
        later = NOW + timedelta(hours=1)
        self.assertEqual(self.step(issue_at=NOW, priority=1, revised_at=later), (rs.PRIORITY, 'check'))
        self.assertEqual(self.step(issue_at=later, priority=1, revised_at=NOW), (rs.REQUEST, 'issue'))
        returned = dict(returned_at=NOW, reviewed=True, asked=True, revised_at=later)
        self.assertEqual(self.step(**returned), (rs.REVIEW, 'review'))
        self.assertEqual(self.step(**returned, priority=2), (rs.SUBMIT, 'submit'))

    def test_the_track_shows_what_is_done_and_whose_turn_it_is(self):
        def drawn(*args, **kw):
            return [(t['label'], t['state']) for t in rs.track(*args, **kw)]
        self.assertEqual(drawn(rs.REVIEW, asked=True), [
            ('Request', 'done'), ('Review', 'now'), ('Priority', ''), ('Submit', '')])
        self.assertEqual(drawn(rs.SUBMIT, asked=True, priority=2), [
            ('Request', 'done'), ('No review', ''), ('Priority', 'done'), ('Submit', 'now')])
        self.assertEqual(drawn(rs.REQUEST, asked=False), [
            ('Request', 'back'), ('No review', ''), ('Priority', ''), ('Submit', '')])
        self.assertEqual(drawn(rs.SUBMITTED, asked=True, reviewed=True, approved=True, priority=1), [
            ('Request', 'done'), ('Review', 'done'), ('Priority', 'done'), ('Submitted', 'done')])

    def test_a_sample_counts_when_it_was_sent_after_the_request(self):
        def task(stage, hours):
            return {'stage': stage, 'started': NOW + timedelta(hours=hours)}
        self.assertEqual(rs.sample_state([], NOW), rs.NO_TASK)
        self.assertEqual(rs.sample_state([task('panda', -1)], NOW), rs.EARLIER)
        self.assertEqual(rs.sample_state([task('panda', -1)]), rs.QUEUED)
        self.assertEqual(rs.sample_state([task('panda', -1), task('draft', 1)], NOW), rs.DRAFT)
        self.assertEqual(rs.sample_state([task('panda', -1), task('panda', 1)], NOW), rs.QUEUED)
        self.assertEqual(rs.sample_state([task('buffer', -1)], NOW), rs.QUEUED)


class RequestList(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.users = {name: users.create_user(name) for name in ('asker', 'other', 'pac', 'convener', 'operator')}
        authority.set_pac('pac', True)
        authority.set_convener('convener', True)
        authority.set_ops('operator', True)
        for name in ('pac', 'convener'):
            authority.set_eic(name, True)
        category = PhysicsCategory.objects.create(digit=1, name='DIS', created_by='t')
        self.physics = [PhysicsTag.objects.create(
            tag_number=1001 + i, category=category, created_by='t', status='locked',
            parameters={'process': 'DIS', 'beam_energy_electron': '10', 'beam_energy_hadron': str(100 + i)})
            for i in range(3)]
        common = dict(created_by='t', status='locked')
        self.evgen = EvgenTag.objects.create(
            tag_number=1, parameters={'generator': 'pythia8', 'generator_version': '8.316'}, **common)
        self.simu = SimuTag.objects.create(tag_number=1, parameters={'detector_sim': 'npsim', 'sim_version': '1'}, **common)
        self.reco = RecoTag.objects.create(tag_number=1, parameters={'reco_version': '1', 'reco_config': 'd'}, **common)
        self.config = ProdConfig.objects.create(name='c', created_by='t')

    # What the tests make

    def sample(self, i=0, release='26.07.3'):
        campaign = Campaign.objects.get_or_create(name='.'.join(release.split('.')[:2]))[0]
        return Dataset.objects.create(
            dataset_name=f'd{i}{release}', scope='group.EIC', detector_version=release, detector_config='epic',
            physics_tag=self.physics[i], evgen_tag=self.evgen, simu_tag=self.simu, reco_tag=self.reco,
            campaign=campaign, created_by='t')

    def task(self, edition, *, sent=None, status='draft', made=None, **given):
        task = ProdTask.objects.create(name=f't{ProdTask.objects.count()}', dataset=edition, prod_config=self.config,
                                       created_by='t', **given)
        ProdTask.objects.filter(pk=task.pk).update(status=status, created_at=made or sent or timezone.now())
        if sent:
            row = PandaTasks.objects.create(prod_task=task, jedi_task_id=40000 + task.pk, task_name=task.name)
            PandaTasks.objects.filter(pk=row.pk).update(created_at=sent)
            ProdTask.objects.filter(pk=task.pk).update(panda_task_id=40000 + task.pk, status='submitted')
        return task

    def ask(self, by='asker', days=10, priority=None, samples=1, **data):
        """A complete working group's request on the form, made ``days`` ago."""
        row = ProdRequest.objects.create(
            requestor='Inclusive', created_by=by, source_row=f'composer:{ProdRequest.objects.count()}', nevents=1000,
            gen_config='pythia8 8.316', simu_path='epic:/EVGEN/DIS/x', priority=priority, data={
                'composer': True, 'simulation': 'generator', 'pwgs': ['Inclusive'],
                'filters': {'process': 'DIS', 'beam': '10x100', 'generator': 'pythia8'}, 'generator_version': '8.316',
                'contact_name': 'A. Tester', 'contact_email': 'tester@example.org', 'repository': 'https://example.org/c',
                'repository_ref': 'v1', 'samples': samples, 'requested_or_tested': True, **data})
        ProdRequest.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(days=days))
        row.refresh_from_db()
        return row

    def page(self, who='pac', **query):
        self.client.logout()
        if who:
            self.client.force_login(self.users[who])
        return self.client.get(reverse('pcs:pcs_requests_list'), query)

    def row(self, request, who='pac'):
        return next(r for r in self.page(who).context['requests'] if r['pk'] == request.pk)

    def send(self, request, act, who, **body):
        self.client.logout()
        self.client.force_login(self.users[who])
        return self.client.post(f'/pcs/api/requests/{request.pk}/{act}/', json.dumps(body),
                                content_type='application/json')

    def shown(self, page):
        return {r['pk'] for r in page.context['requests'] if not r['if_hidden']}

    # The steps, on the page

    def test_a_request_moves_as_each_person_acts(self):
        request, label = self.ask(), self.sample().physics_config.label
        self.assertEqual(self.row(request)['step'], rs.REVIEW)
        self.assertEqual(self.send(request, 'convener-review', 'convener', verdict='approved').status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.PRIORITY)
        self.assertEqual(self.send(request, 'priority', 'pac', priority=2).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, answer.json()['samples'][0]['state']), (200, rs.NO_TASK))
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)
        task = self.task(Dataset.objects.get())
        self.assertEqual(self.row(request)['samples'][0]['state'], rs.DRAFT)
        ProdTask.objects.filter(pk=task.pk).update(overrides={'queued': {'by': 'operator'}})
        row = self.row(request)
        self.assertEqual((row['step'], row['samples'][0]['plan']), (rs.SUBMITTED, '26.07'))

    def test_a_flagged_problem_goes_back_and_forth(self):
        request = self.ask(priority=1)
        self.send(request, 'issue', 'pac', issue='The files are not in Rucio.')
        self.assertContains(self.page(), 'Requester to settle:')
        request.refresh_from_db()
        request.data['revisions'] = [{'at': timezone.now().isoformat(), 'by': 'asker', 'before': {}}]
        request.save(update_fields=['data'])
        self.assertEqual(self.row(request)['why'], 'check')
        self.assertContains(self.page(), 'to check the revision of')
        self.send(request, 'issue', 'pac', issue='')
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)

    def test_an_adopted_sample_that_ran_before_is_not_the_requests_run(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now() - timedelta(days=30))
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        self.assertEqual((self.row(request)['step'], self.row(request)['samples'][0]['state']), (rs.SUBMIT, rs.EARLIER))
        self.assertContains(self.page(), 'last ran before this request')
        self.task(self.sample(release='26.12.1'), sent=timezone.now())
        row = self.row(request)
        self.assertEqual((row['step'], row['samples'][0]['campaigns']), (rs.SUBMITTED, ['26.12', '26.07']))

    def test_a_draft_made_before_the_request_and_sent_after_it_counts(self):
        edition = self.sample()
        task = self.task(edition, sent=timezone.now())
        ProdTask.objects.filter(pk=task.pk).update(created_at=timezone.now() - timedelta(days=90))
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_trials_and_past_output_are_not_the_requests_run(self):
        trial = self.sample()
        Dataset.objects.filter(pk=trial.pk).update(metadata={'trial': True})
        self.task(trial, sent=timezone.now())
        past = self.sample(release='26.06.1')
        self.task(past, status='past_output')
        request = self.ask(priority=1, physics_config_anchor=past.composed_name)
        self.assertEqual(self.row(request)['samples'][0]['state'], rs.NO_TASK)

    def test_a_sheets_request_counts_every_run(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now() - timedelta(days=300))
        sheet = ProdRequest.objects.create(requestor='INCLUSIVE', source_row='26.07:1', created_by='import', nevents=5,
                                           data={'physics_config_anchor': edition.composed_name})
        self.assertEqual(self.row(sheet)['step'], rs.SUBMITTED)

    # The link operations make

    def test_only_operations_link_a_request_to_its_samples(self):
        request, label = self.ask(priority=1), self.sample().physics_config.label
        for who in ('asker', 'pac', 'convener'):
            with self.subTest(who=who):
                self.assertEqual(self.send(request, 'samples', who, pcs=[label]).status_code, 403)
                self.assertFalse(self.row(request, who)['may_submit'])
        request.refresh_from_db()
        self.assertNotIn('sample_links', request.data)
        self.assertTrue(self.row(request, 'operator')['may_submit'])

    def test_a_link_that_cannot_be_right_is_refused_in_words(self):
        request, label = self.ask(priority=1), self.sample().physics_config.label
        for pcs, words in (([label, 'pc99999'], 'one sample'), (['pc99999'], 'not a sample in PCS'),
                           (['6801'], 'such as pc6801'), ('pc1', 'such as pc6801'), (None, 'such as pc6801')):
            with self.subTest(pcs=pcs):
                answer = self.send(request, 'samples', 'operator', pcs=pcs)
                self.assertIn(answer.status_code, (400, 404))
                self.assertIn(words, answer.json()['detail'])

    def test_an_earlier_run_is_taken_only_when_confirmed(self):
        edition = self.sample()
        label = edition.physics_config.label
        self.task(edition, sent=timezone.now() - timedelta(days=30))
        request = self.ask(priority=1)
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, answer.json()['needs_confirmation']), (409, True))
        request.refresh_from_db()
        self.assertNotIn('sample_links', request.data)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label], earlier=True).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)

    def test_a_request_for_several_samples_counts_each(self):
        editions = [self.sample(i) for i in range(2)]
        self.task(editions[0], sent=timezone.now())
        request = self.ask(priority=1, samples=2)
        labels = [e.physics_config.label for e in editions]
        self.send(request, 'samples', 'operator', pcs=labels[:1])
        self.assertEqual((self.row(request)['step'], self.row(request)['queued']), (rs.SUBMIT, 1))
        self.assertContains(self.page(), '(1 of 2 submitted)')
        self.send(request, 'samples', 'operator', pcs=labels)
        self.assertFalse(self.row(request, 'operator')['may_submit'])
        self.task(editions[1], sent=timezone.now())
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_linked_samples_carry_the_request_on_the_plan(self):
        adopted, sent = self.sample(0), self.sample(1)
        request = self.ask(priority=1, physics_config_anchor=adopted.composed_name)
        self.assertEqual(set(services.pc_anchored_requests()), {adopted.composed_name})
        self.send(request, 'samples', 'operator', pcs=[sent.physics_config.label.upper()])
        self.assertEqual(set(services.pc_anchored_requests()), {sent.composed_name})
        self.assertEqual(services.pc_request_projection([adopted, sent]), {sent.composed_name: [request]})
        # The link follows the edition, not the name it had.
        Dataset.objects.filter(pk=sent.pk).update(composed_name='renamed')
        self.assertEqual(set(services.pc_anchored_requests()), {'renamed'})

    def test_a_revision_keeps_the_links(self):
        request, edition = self.ask(priority=1), self.sample()
        self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        self.client.force_login(self.users['asker'])
        answer = self.client.post(f'/pcs/api/requests/{request.pk}/revise/', json.dumps({
            'simulation': 'generator', 'pwgs': ['Inclusive'], 'process': 'DIS', 'generator': 'pythia8',
            'generator_version': '8.317', 'contact_name': 'A', 'contact_email': 'a@example.org', 'background_mode': 'none',
            'nevents': 1000}), content_type='application/json')
        self.assertEqual(answer.status_code, 200, answer.content)
        request.refresh_from_db()
        self.assertEqual([link['pc'] for link in services.request_sample_links(request)], [edition.physics_config.label])

    # Who sees what

    def test_the_list_opens_on_what_waits_for_the_reader(self):
        waiting, prioritized = self.ask(), self.ask(by='other', priority=1)
        edition = self.sample()
        self.task(edition, sent=timezone.now())
        done = self.ask(by='other', physics_config_anchor=edition.composed_name)
        everything = {waiting.pk, prioritized.pk, done.pk}
        self.assertEqual(self.shown(self.page('pac')), {waiting.pk, prioritized.pk})
        self.assertEqual(self.shown(self.page('convener')), {waiting.pk})
        self.assertEqual(self.shown(self.page('asker')), {waiting.pk})
        self.assertEqual(self.shown(self.page(None)), {waiting.pk, prioritized.pk})
        self.assertEqual(self.shown(self.page('pac', show='all')), everything)
        self.assertEqual(self.shown(self.page('pac', f='step:submitted')), {done.pk})
        # An empty box is no place to start.
        self.assertEqual(self.shown(self.page('operator')), {waiting.pk, prioritized.pk})
        ProdRequest.objects.filter(pk=waiting.pk).update(priority=3)
        self.assertEqual(self.shown(self.page('convener')), {waiting.pk, prioritized.pk})

    def test_each_reader_gets_their_own_buttons(self):
        request = self.ask()
        wanted = {'pac': {'may_flag', 'may_revise'}, 'convener': {'may_review'}, 'asker': {'may_revise'},
                  'other': set(), None: set(), 'operator': {'may_flag', 'may_revise'}}
        for who, may in wanted.items():
            with self.subTest(who=who):
                row = self.row(request, who)
                self.assertEqual({k for k in ('may_flag', 'may_revise', 'may_review', 'may_submit') if row[k]}, may)
                page = self.page(who).content.decode()
                self.assertEqual('class="form-select form-select-sm rq-prio"' in page, who in ('pac', 'operator'))
                self.assertEqual('A. Tester' in page, who is not None)

    def test_older_links_still_open_what_they_named(self):
        plain, urgent = self.ask(by='other'), self.ask(by='other', priority=1)
        flagged = self.ask(by='other', issue={'text': 'x', 'by': 'pac', 'at': timezone.now().isoformat()})
        sheet = ProdRequest.objects.create(requestor='EDT', source_row='26.07:1', created_by='import', nevents=5)
        for query, rows in (({'prio': '1'}, {urgent.pk}), ({'noprio': '1'}, {plain.pk, flagged.pk, sheet.pk}),
                            ({'issue': '1'}, {flagged.pk}), ({'unreviewed': '1'}, {plain.pk}),
                            ({'source': 'old'}, {sheet.pk}), ({'form': '1'}, {plain.pk, urgent.pk, flagged.pk}),
                            ({'group': 'Inclusive', 'prio': '1'}, {urgent.pk})):
            with self.subTest(**query):
                self.assertEqual(self.shown(self.page('pac', **query)), rows)

    def test_what_people_wrote_is_shown_as_text(self):
        self.ask(issue={'text': '<img src=x onerror=1>"\'', 'by': 'pac', 'at': timezone.now().isoformat()},
                 intended_use='<b>x</b>')
        page = self.page('pac').content.decode()
        self.assertNotIn('<img src=x', page)
        self.assertNotIn('<b>x</b>', page)
