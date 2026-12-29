"""PostgreSQL tests of the production request list (``/pcs/requests/``): the
step each request is at, the samples operations link it to, and what each
reader may do there."""

import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from monitor_app import authority
from rest_framework.authtoken.models import Token

from pcs import request_steps as rs, services
from pcs.models import (BackgroundTag, Campaign, Dataset, EvgenTag, PandaTasks, PhysicsCategory,
                        PhysicsTag, ProdConfig, ProdRequest, ProdTask, RecoTag, SimuTag)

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
        self.assertEqual(self.step(done=True), (rs.SUBMITTED, 'submitted'))

    def test_a_priority_moves_a_request_on_whatever_the_review(self):
        self.assertEqual(self.step(asked=True, priority=2), (rs.SUBMIT, 'submit'))
        self.assertEqual(self.step(asked=True, reviewed=True, returned_at=NOW, priority=2), (rs.SUBMIT, 'submit'))

    def test_what_the_requester_owes_comes_first(self):
        self.assertEqual(self.step(missing=['x'], priority=1), (rs.REQUEST, 'missing'))
        self.assertEqual(self.step(missing=['x'], issue_at=NOW, priority=1), (rs.REQUEST, 'issue'))
        self.assertEqual(self.step(returned_at=NOW, reviewed=True, asked=True), (rs.REQUEST, 'returned'))
        self.assertEqual(self.step(missing=['x'], issue_at=NOW, done=True), (rs.SUBMITTED, 'submitted'))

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
        undated = [{'stage': 'panda', 'started': None}]
        self.assertEqual((rs.sample_state(undated, NOW), rs.sample_state(undated)), (rs.EARLIER, rs.QUEUED))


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
            tag_number=1901 + i, category=category, created_by='t', status='locked',
            parameters={'process': 'DIS', 'beam_energy_electron': '10', 'beam_energy_hadron': str(100 + i)})
            for i in range(3)]
        common = dict(created_by='t', status='locked')
        self.evgen = EvgenTag.objects.create(
            tag_number=901, parameters={'generator': 'pythia8', 'generator_version': '8.316'}, **common)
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

    # Reading it from a program

    def read(self, who='other', header=None, **query):
        """GET /pcs/api/requests/ with ``who``'s API token and no session."""
        self.client.logout()
        if who:
            header = f'Token {Token.objects.get_or_create(user=self.users[who])[0].key}'
        return self.client.get(reverse('pcs:prod_requests'), query,
                               **({'HTTP_AUTHORIZATION': header} if header else {}))

    def test_a_token_reads_the_list_as_the_page_shows_it(self):
        waiting = self.ask(priority=1, description='Exclusive pions')
        edition = self.sample()
        done = self.ask(priority=2, physics_config_anchor=edition.composed_name)
        self.task(edition, sent=timezone.now())
        self.ask(contact_name='B. Other', pwgs=[])
        for query in ({'show': 'all'}, {'f': 'step:open'}, {'f': 'step:submitted'}, {'f': 'priority:1|step:open'},
                      {'f': 'priority:1|priority:2'}, {'f': 'step:nothing'}, {'unreviewed': '1'}):
            shown = [r['pk'] for r in self.page('other', **query).context['requests'] if not r['if_hidden']]
            answer = self.read(**query).json()
            self.assertEqual([r['id'] for r in answer['requests']], shown, query)
            self.assertEqual((answer['count'], answer['total']), (len(shown), 3), query)
        items = {r['id']: r for r in self.read().json()['requests']}
        self.assertEqual(len(items), 3)
        row, item = self.row(waiting), items[waiting.pk]
        for ours, theirs in (('physics', 'physics'), ('groups', 'groups'), ('contact', 'contact'),
                             ('events_total', 'events_total'), ('priority', 'priority'), ('step', 'step'),
                             ('generator', 'generator'), ('input_files', 'simu_path')):
            self.assertEqual(item[ours], row[theirs], ours)
        self.assertEqual((item['next'], item['contact']), ('Ops to submit', 'A. Tester'))
        self.assertTrue(item['url'].endswith(f'/pcs/requests/#req-{waiting.pk}'))
        sample, = items[done.pk]['samples']
        self.assertEqual((sample['pc'], sample['state'], sample['campaigns']),
                         (edition.physics_config.label, 'queued', ['26.07']))

    def test_the_search_finds_a_text_in_a_request(self):
        first, second = self.ask(intended_use='Meson form factors'), self.ask(contact_name='B. Other')

        def found(q, **query):
            return [r['id'] for r in self.read(q=q, **query).json()['requests']]
        self.assertEqual(found('  meson   FORM '), [first.pk])
        self.assertEqual(found('b. other'), [second.pk])
        self.assertEqual(found(f'req#{first.pk}'), [first.pk])
        self.assertEqual(found('b. other', f='step:submitted'), [])
        self.assertEqual(found('/pcs/requests/'), [])
        # A group by each of its names, and where a request came from.
        self.assertEqual(found('request form'), [second.pk, first.pk])
        third = self.ask(pwgs=['Beyond Standard Model and Electroweak (BSM & EW)'])
        row = self.row(third)
        for name in row['groups'] + row['group_shorts'] + row['group_names']:
            self.assertEqual(found(name), [third.pk], name)

    def test_the_search_finds_numbers_and_dates_as_the_page_writes_them(self):
        def found(q):
            return [r['id'] for r in self.read(q=q).json()['requests']]
        request = self.ask(samples=3)
        at = datetime(2026, 7, 2, 16, 45, 54, 680100, tzinfo=dt_timezone.utc)
        ProdRequest.objects.filter(pk=request.pk).update(nevents=500000, created_at=at)
        for q in ('500000', '500,000', '1500000', '1,500,000', '2026-07-02', '2 Jul 2026', 'jul 2026'):
            self.assertEqual(found(q), [request.pk], q)
        # The time of day, which nobody sees, is no match.
        for q in ('16:45', '12:45', '6801', '04:00'):
            self.assertEqual(found(q), [], q)

    def test_the_answer_says_which_query_was_understood(self):
        request = self.ask(priority=1)
        for query, understood in (({}, {}), ({'step': 'submitted'}, {}), ({'f': 'open'}, {}),
                                  ({'f': 'step:open|submitted'}, {'f': 'step:open'}),
                                  ({'f': 'step:open', 'n': 'priority:1', 'q': 'dis'},
                                   {'f': 'step:open', 'n': 'priority:1', 'q': 'dis'})):
            answer = self.read(**query).json()
            self.assertEqual((answer['query'], [r['id'] for r in answer['requests']]),
                             (understood, [request.pk]), query)

    def test_mine_is_the_token_owners(self):
        request = self.ask()
        self.assertEqual([r['id'] for r in self.read('asker', f='step:mine').json()['requests']], [request.pk])
        self.assertEqual(self.read('other', f='step:mine').json()['requests'], [])

    def test_every_field_of_a_request(self):
        """The whole answer for a request that was sent, revised for a new
        production, reviewed and flagged."""
        self.maxDiff = None
        edition = self.sample()
        label = edition.physics_config.label
        request = self.ask(priority=2, physics_config_anchor=edition.composed_name)
        self.task(edition, sent=timezone.now() - timedelta(days=5))
        trial = self.sample(release='26.07.4')
        Dataset.objects.filter(pk=trial.pk).update(metadata={'trial': True})
        trial = self.task(trial)
        self.revise(request, nevents=5000, description='Exclusive pions', intended_use='Form factors', again=True)
        request.refresh_from_db()
        ProdRequest.objects.filter(pk=request.pk).update(
            gen_config='https://example.org/release/1', data={**request.data, 'samples': 2})
        self.send(request, 'convener-review', 'convener', verdict='approved', comment='Good')
        self.send(request, 'issue', 'pac', issue='Wrong beam')
        twin = self.ask(samples=2)
        row = self.row(request)
        item = next(r for r in self.read().json()['requests'] if r['id'] == request.pk)

        def at(value):
            return value.isoformat()
        ran = {'pc': label, 'edition': row['past'][0]['edition'], 'state': 'before',
               'words': 'was submitted before the revision', 'campaigns': ['26.07'], 'sent_in': []}
        self.assertEqual(item, {
            'id': request.pk, 'url': f'{reverse("pcs:pcs_requests_list")}#req-{request.pk}',
            'created': at(row['created']), 'source': 'form', 'physics': row['physics'], 'groups': ['Inclusive'],
            'contact': 'A. Tester', 'events_total': 10000, 'events_per_sample': 5000, 'samples_asked': 2,
            'priority': None, 'step': 'request', 'why': 'issue', 'next': 'Requester to fix', 'missing': [],
            'unconfirmed': False,
            'problem': {'text': 'Wrong beam', 'by': 'pac', 'at': at(row['issue']['at'])},
            'review': {'verdict': 'approved', 'who': row['review']['who'], 'at': at(row['review']['at']),
                       'comment': 'Good', 'before': False},
            'revised': {'at': at(row['revised']['at']), 'by': 'asker', 'count': 1},
            'asked_again': at(row['again']), 'description': 'Exclusive pions', 'intended_use': 'Form factors',
            'generator': 'pythia8 8.316', 'generator_note': 'https://example.org/release/1',
            'input_files': 'epic:/EVGEN/DIS/x', 'configuration': 'https://example.org/c', 'configuration_ref': 'v1',
            'samples': [], 'earlier_samples': [ran],
            'trials': [{'name': trial.composed_name, 'state': row['trials'][0]['state']}],
            'same_physics_as': [twin.pk]})

    def test_a_campaign_with_only_a_draft_is_not_one_it_was_sent_in(self):
        edition = self.sample()
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        self.task(edition, sent=timezone.now())
        self.task(self.sample(release='26.12.1'))
        item, = self.read().json()['requests']
        self.assertEqual(item['id'], request.pk)
        sample, = item['samples']
        self.assertEqual((sample['state'], sample['words'], sample['campaigns'], sample['sent_in']),
                         ('queued', 'submitted', ['26.12', '26.07'], ['26.07']))
        self.assertEqual((item['step'], item['next']), ('submitted', None))

    def test_a_revision_that_answers_a_problem_is_for_the_pac_to_check(self):
        request = self.ask(priority=1)
        self.send(request, 'issue', 'pac', issue='Wrong beam')
        self.revise(request, description='Beam corrected')
        item, = self.read().json()['requests']
        self.assertEqual((item['step'], item['why'], item['next'], item['priority']),
                         ('priority', 'check', 'PAC to check the revision', 1))

    def test_what_was_not_given_is_empty(self):
        request = self.ask(filters={}, generator_version='', composer=False)
        ProdRequest.objects.filter(pk=request.pk).update(gen_config='')
        self.assertContains(self.page(show='all'), 'Physics not given')
        item, = self.read().json()['requests']
        self.assertEqual((item['physics'], item['generator'], item['source']), (None, None, 'sheet'))
        single = self.ask(simulation='single', filters={'particle': 'pi+'})
        self.assertEqual(self.read(q=f'req#{single.pk}').json()['requests'][0]['generator'], '')

    def test_a_request_not_confirmed_says_so(self):
        self.ask()
        unconfirmed = self.ask(requested_or_tested=False)
        self.assertEqual({r['id']: r['unconfirmed'] for r in self.read().json()['requests']},
                         {unconfirmed.pk: True, unconfirmed.pk - 1: False})

    def test_a_problem_and_a_review_are_told(self):
        request = self.ask()
        self.send(request, 'convener-review', 'convener', verdict='returned', comment='Which beam?')
        self.send(request, 'issue', 'pac', issue='No input files')
        item, = self.read().json()['requests']
        self.assertEqual((item['step'], item['next']), ('request', 'Requester to fix'))
        self.assertEqual((item['problem']['text'], item['problem']['by']), ('No input files', 'pac'))
        self.assertEqual((item['review']['verdict'], item['review']['comment']), ('returned', 'Which beam?'))

    def test_the_list_is_refused_without_a_sign_in_or_a_token(self):
        self.ask()
        for header in (None, 'Token wrong', 'Basic b3RoZXI6'):
            answer = self.read(who=None, header=header)
            self.assertIn(answer.status_code, (401, 403), header)
            self.assertNotIn('A. Tester', answer.content.decode())
        self.client.force_login(self.users['other'])
        self.assertEqual(self.client.get(reverse('pcs:prod_requests')).status_code, 200)

    def test_the_list_only_reads(self):
        request = self.ask()
        token = Token.objects.create(user=self.users['pac'])
        before = ProdRequest.objects.filter(pk=request.pk).values().get()
        for method in ('post', 'put', 'patch', 'delete'):
            answer = getattr(self.client, method)(reverse('pcs:prod_requests'), '{}', content_type='application/json',
                                                  HTTP_AUTHORIZATION=f'Token {token.key}')
            self.assertEqual(answer.status_code, 405, method)
        answer = self.read('pac')
        self.assertNotIn('tester@example.org', answer.content.decode())
        self.assertEqual(ProdRequest.objects.filter(pk=request.pk).values().get(), before)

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
        self.assertContains(self.page(), 'to check whether the revision of')
        # The same problem again is still a problem: back to the requester.
        self.assertTrue(self.send(request, 'issue', 'pac', issue='The files are not in Rucio.').json()['changed'])
        self.assertEqual(self.row(request)['why'], 'issue')
        self.assertFalse(self.send(request, 'issue', 'pac', issue='The files are not in Rucio.').json()['changed'])
        self.send(request, 'issue', 'pac', issue='')
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)

    def test_a_problem_shows_on_a_submitted_request(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now())
        request = self.ask(physics_config_anchor=edition.composed_name)
        self.assertTrue(self.row(request)['may_flag'])
        self.send(request, 'issue', 'pac', issue='Wrong beam.')
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        page = self.page('asker', issue='1')
        self.assertEqual(self.shown(page), {request.pk})
        self.assertContains(page, 'Open problem:</span> Wrong beam.')

    def test_an_adopted_sample_that_ran_before_is_not_the_requests_run(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now() - timedelta(days=30))
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        self.assertEqual((self.row(request)['step'], self.row(request)['samples'][0]['state']), (rs.SUBMIT, rs.EARLIER))
        self.assertContains(self.page(), 'was last submitted before this was asked for')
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
        label = past.physics_config.label
        self.assertEqual(Dataset.objects.filter(physics_config__label=label).count(), 2)
        request = self.ask(priority=1, physics_config_anchor=past.composed_name)
        self.assertEqual(self.row(request)['samples'][0]['state'], rs.EARLIER)
        # Operations may still say that the past output is what was asked for.
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label]).status_code, 409)
        self.send(request, 'samples', 'operator', pcs=[label], earlier=[label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_a_trial_alone_is_no_sample(self):
        trial = self.sample()
        Dataset.objects.filter(pk=trial.pk).update(metadata={'trial': True})
        answer = self.send(self.ask(priority=1), 'samples', 'operator', pcs=[trial.physics_config.label])
        self.assertEqual(answer.status_code, 404)

    def attempt(self, task, days, number, **given):
        row = PandaTasks.objects.create(prod_task=task, try_number=number, task_name=task.name, **given)
        PandaTasks.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(days=days))
        return row

    def test_reruns_and_submissions_on_their_way(self):
        edition = self.sample()
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        state = lambda: self.row(request)['samples'][0]['state']
        task = self.task(edition)
        failed = self.attempt(task, 1, 1, status_snapshot='submit_failed')
        self.assertEqual(state(), rs.DRAFT)
        # On its way, with no PanDA number yet.
        PandaTasks.objects.filter(pk=failed.pk).update(status_snapshot='submitting')
        self.assertEqual(state(), rs.QUEUED)
        # It ran before the request; completing that run does not make it this request's.
        PandaTasks.objects.filter(pk=failed.pk).update(
            jedi_task_id=50001, status_snapshot='done', created_at=timezone.now() - timedelta(days=30))
        ProdTask.objects.filter(pk=task.pk).update(panda_task_id=50001, status='submitted')
        self.assertEqual(state(), rs.EARLIER)
        self.attempt(task, 2, 2, jedi_task_id=50002, metadata={'residual_of': 50001})
        self.assertEqual(state(), rs.EARLIER)
        # A rerun of all of it does, waiting or sent.
        ProdTask.objects.filter(pk=task.pk).update(overrides={'queued': {'kind': 'rerun_entire'}})
        self.assertEqual(state(), rs.QUEUED)
        ProdTask.objects.filter(pk=task.pk).update(overrides={})
        self.attempt(task, 1, 3, jedi_task_id=50003)
        self.assertEqual(state(), rs.QUEUED)
        # A later rerun that fails to submit leaves the runs there were.
        self.attempt(task, 0, 4, status_snapshot='submit_failed')
        ProdTask.objects.filter(pk=task.pk).update(panda_task_id=None, status='draft')
        self.assertEqual(state(), rs.QUEUED)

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
                self.assertEqual(self.send(request, 'anchor', who, pc=label).status_code, 403)
                self.assertFalse(self.row(request, who)['may_submit'])
        request.refresh_from_db()
        self.assertFalse({'sample_links', 'physics_config_anchor'} & set(request.data))
        self.assertTrue(self.row(request, 'operator')['may_submit'])

    def test_a_task_may_be_submitted_whatever_the_step(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now())
        for given in ({'repository_ref': ''}, {'issue': {'text': 'x', 'by': 'pac', 'at': timezone.now().isoformat()}}, {}):
            with self.subTest(**given):
                request = self.ask(**given)
                self.assertTrue(self.row(request, 'operator')['may_submit'])
                self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
                self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_the_pages_of_a_linked_sample_open(self):
        """A request that adopted nothing, on the pages that list requests by configuration."""
        request, edition = self.ask(priority=1), self.sample()
        self.task(edition)
        label = edition.physics_config.label
        self.send(request, 'samples', 'operator', pcs=[label])
        for name, kwargs in (('pcs_physics_configs', {}), ('pcs_config_detail', {'label': label}),
                             ('pcs_edition_data', {'name': edition.composed_name}), ('pcs_requests_list', {})):
            with self.subTest(page=name):
                page = self.client.get(reverse(f'pcs:{name}', kwargs=kwargs), {'refresh': '1'})
                self.assertContains(page, f'req#{request.pk}')

    def test_the_record_says_what_was_linked(self):
        request, edition = self.ask(priority=1), self.sample()
        with mock.patch('monitor_app.epicprod_logging.log_epicprod_action') as log:
            self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        said = log.call_args.kwargs
        self.assertIn('has no task yet', said['message'])
        self.assertNotIn('submitted', said['message'])
        self.assertEqual(said['states'], {edition.physics_config.label: rs.NO_TASK})

    def test_a_link_that_cannot_be_right_is_refused_in_words(self):
        request, label = self.ask(priority=1), self.sample().physics_config.label
        for pcs, words in (([label, 'pc99999'], 'one sample'), (['pc99999'], 'not a sample in PCS'),
                           (['6801'], 'such as pc6801'), ('pc1', 'such as pc6801'), (None, 'such as pc6801'),
                           ([1], 'such as pc6801')):
            with self.subTest(pcs=pcs):
                answer = self.send(request, 'samples', 'operator', pcs=pcs)
                self.assertIn(answer.status_code, (400, 404))
                self.assertIn(words, answer.json()['detail'])
        for body in ('[]', 'null', '"pc1"'):
            with self.subTest(body=body):
                answer = self.client.post(f'/pcs/api/requests/{request.pk}/samples/', body, content_type='application/json')
                self.assertEqual(answer.status_code, 400)

    def test_an_earlier_run_is_taken_only_when_confirmed(self):
        edition = self.sample()
        label = edition.physics_config.label
        self.task(edition, sent=timezone.now() - timedelta(days=30))
        request = self.ask(priority=1)
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, answer.json()['needs_confirmation']), (409, [label]))
        # A yes to one sample is not a yes to another.
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label], earlier=['pc99999']).status_code, 409)
        request.refresh_from_db()
        self.assertNotIn('sample_links', request.data)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label], earlier=[label]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)

    def test_an_earlier_run_can_be_meant_although_a_new_draft_exists(self):
        edition = self.sample()
        label = edition.physics_config.label
        self.task(edition, sent=timezone.now() - timedelta(days=30))
        self.task(self.sample(release='26.12.1'))
        request = self.ask(priority=1)
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, answer.json()['samples'][0]['state']), (200, rs.DRAFT))
        self.assertContains(self.page('operator'), 'Its earlier run was meant')
        self.send(request, 'samples', 'operator', pcs=[label], earlier=[label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_links_can_be_taken_away_after_a_revision_to_fewer(self):
        editions = [self.sample(i) for i in range(3)]
        labels = [e.physics_config.label for e in editions]
        request = self.ask(priority=1, samples=3)
        self.send(request, 'samples', 'operator', pcs=labels)
        self.task(editions[1], sent=timezone.now())
        request.refresh_from_db()
        request.data['samples'] = 1
        request.save(update_fields=['data'])
        # The one that is queued need not be the one still asked for.
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)
        self.assertContains(self.page(), '(3 samples linked, 1 asked for)')
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=labels[1:]).status_code, 200)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=labels[1:2]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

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
        # With the link's sample gone, the one adopted stands again.
        Dataset.objects.filter(pk=sent.pk).delete()
        self.assertEqual(set(services.pc_anchored_requests()), {adopted.composed_name})

    def test_a_linked_request_is_still_found_as_a_duplicate(self):
        first, second = self.ask(priority=1), self.ask(by='other')
        self.assertEqual(self.row(first)['duplicates'], [second.pk])
        self.send(first, 'samples', 'operator', pcs=[self.sample().physics_config.label])
        self.assertEqual(self.row(first)['duplicates'], [second.pk])
        self.assertEqual(self.row(second)['duplicates'], [first.pk])

    def test_a_revision_after_submitting_is_said(self):
        edition = self.sample()
        self.task(edition, sent=timezone.now() - timedelta(days=2))
        for days, said in ((3, False), (1, True)):
            with self.subTest(days=days):
                request = self.ask(physics_config_anchor=edition.composed_name, revisions=[
                    {'at': (timezone.now() - timedelta(days=days)).isoformat(), 'by': 'asker', 'before': {}}])
                self.assertEqual((self.row(request)['step'], self.row(request)['revised_after']), (rs.SUBMITTED, said))

    def test_ingest_makes_a_task_for_each_linked_sample(self):
        from pcs import ingest
        editions = [self.sample(i) for i in range(2)]
        Campaign.objects.update(lifecycle='current')
        request = self.ask(priority=1, samples=2)
        self.send(request, 'samples', 'operator', pcs=[e.physics_config.label for e in editions])
        for i, edition in enumerate(editions):
            line = {'state': 'identified', 'edition': edition.composed_name, 'campaign_name': '26.07',
                    'csv_path': f'x{i}.csv', 'evgen_path': f'EVGEN/x{i}', 'target_hours': 2, 'extra_args': '',
                    'job': {}, 'definition': {}, 'evgen': {}, 'sample': ''}
            with mock.patch('pcs.ingest.resolve_line', return_value=line), \
                    mock.patch('pcs.ingest.parse_line', return_value={'env': {}}):
                made = ingest.create_request_line('raw', created_by='operator')
            self.assertEqual((made['requested'], made['request_id']), (True, request.pk), made.get('refusal'))

    # Asking again

    def revise(self, request, who='asker', **changed):
        self.client.force_login(self.users[who])
        return self.client.post(f'/pcs/api/requests/{request.pk}/revise/', json.dumps({
            'simulation': 'generator', 'pwgs': ['Inclusive'], 'process': 'DIS', 'beam': '10x100', 'generator': 'pythia8',
            'generator_version': '8.316', 'simu_path': 'epic:/EVGEN/DIS/x', 'repository': 'https://example.org/c',
            'repository_ref': 'v1', 'requested_or_tested': True, 'contact_name': 'A. Tester',
            'contact_email': 'tester@example.org', 'background_mode': 'none', 'nevents': 1000, **changed}),
            content_type='application/json')

    def submitted_request(self, i=0, **given):
        """A reviewed request with priority 1, submitted as one sample."""
        edition = self.sample(i)
        request = self.ask(**given)
        self.task(edition, sent=timezone.now() - timedelta(days=2))
        self.send(request, 'convener-review', 'convener', verdict='approved')
        self.send(request, 'priority', 'pac', priority=1)
        self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        return request, edition

    def test_a_submitted_request_revised_for_a_new_production_starts_again(self):
        request, edition = self.submitted_request()
        label = edition.physics_config.label
        answer = self.revise(request, nevents=5000, again=True).json()
        self.assertTrue(answer['again'])
        self.assertIn('nevents', answer['changed'])
        row = self.row(request)
        self.assertEqual((row['step'], row['priority'], row['samples'], [s['state'] for s in row['past']]),
                         (rs.REVIEW, None, [], [rs.BEFORE]))
        page = self.page()
        for text in (f'{label} was submitted before the revision', 'was 1,000<', 'was 1<',
                     'Before it was asked for again: approved by convener'):
            self.assertContains(page, text)
        request.refresh_from_db()
        self.assertIn('awaiting review', services.request_review_warning(request))
        self.send(request, 'convener-review', 'convener', verdict='approved')
        self.assertEqual(self.row(request)['step'], rs.PRIORITY)
        self.assertNotContains(self.page(), 'Before it was asked for again')
        # The same priority as before is a choice all the same.
        self.assertTrue(self.send(request, 'priority', 'pac', priority=1).json()['changed'])
        self.assertEqual((self.row(request)['step'], self.row(request)['priority']), (rs.SUBMIT, 1))
        # A repair of the old sample is not the new production.
        self.attempt(ProdTask.objects.get(), 0, 2)
        self.assertEqual(self.row(request)['step'], rs.SUBMIT)
        newer = self.sample(1, release='26.12.1')
        self.task(newer, sent=timezone.now())
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[newer.physics_config.label]).status_code, 200)
        row = self.row(request)
        self.assertEqual((row['step'], [s['pc'] for s in row['samples']], [s['pc'] for s in row['past']]),
                         (rs.SUBMITTED, [newer.physics_config.label], [label]))
        self.assertIsNone(row['events_before'])

    def test_the_same_sample_can_serve_it_again(self):
        request, edition = self.submitted_request()
        label = edition.physics_config.label
        self.revise(request, again=False)  # as the form writes it
        answer = self.revise(request, again=True).json()
        self.assertEqual((answer['again'], answer['changed']), (True, []))
        self.send(request, 'priority', 'pac', priority=2)
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, answer.json()['needs_confirmation']), (409, [label]))
        self.task(self.sample(0, release='26.12.1'), sent=timezone.now())
        answer = self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual((answer.status_code, len(answer.json()['samples'])), (200, 1))
        row = self.row(request)
        self.assertEqual((row['step'], row['samples'][0]['plan'], len(row['past'])), (rs.SUBMITTED, '26.12', 1))
        self.send(request, 'samples', 'operator', pcs=[])
        row = self.row(request)
        self.assertEqual((row['step'], len(row['samples']), len(row['past'])), (rs.SUBMIT, 0, 1))

    def test_what_waited_in_the_buffer_was_sent_for_the_earlier_round(self):
        request, edition = self.ask(priority=1), self.sample()
        self.task(edition, overrides={'queued': {'by': 'operator', 'at': (timezone.now() - timedelta(hours=5)).isoformat()}})
        label = edition.physics_config.label
        self.send(request, 'samples', 'operator', pcs=[label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.revise(request, nevents=5000, again=True)
        self.send(request, 'priority', 'pac', priority=1)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label]).status_code, 409)
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label], earlier=[label]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_a_correction_leaves_it_submitted(self):
        request, _edition = self.submitted_request()
        self.assertFalse(self.revise(request, nevents=2000, again=False).json()['again'])
        row = self.row(request)
        self.assertEqual((row['step'], row['priority'], row['revised_after']), (rs.SUBMITTED, 1, True))
        self.assertContains(self.page(), 'after it was submitted')

    def adopted(self, i=1):
        """A request submitted as the sample it was made for, linked by nobody."""
        edition = self.sample(i)
        self.task(edition, sent=timezone.now())
        request = self.ask(priority=1, physics_config_anchor=edition.composed_name)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        return request, edition

    def test_a_correction_of_the_physics_keeps_the_sample_it_ran_as(self):
        request, edition = self.adopted()
        self.revise(request, beam='10x101', again=False)
        row = self.row(request)
        self.assertEqual((row['step'], [s['pc'] for s in row['samples']]), (rs.SUBMITTED, [edition.physics_config.label]))
        self.assertEqual([r.pk for r in services.pc_request_projection([edition])[edition.composed_name]], [request.pk])

    def test_asking_again_by_mistake_is_taken_back(self):
        for make in (self.submitted_request, self.adopted):
            with self.subTest(make=make.__name__):
                request, edition = make()
                self.revise(request, description='A typo', again=True)
                self.assertNotEqual(self.row(request)['step'], rs.SUBMITTED)
                self.client.force_login(self.users['asker'])
                form = self.client.get(reverse('pcs:pcs_request_composer'), {'revise': request.pk})
                self.assertContains(form, 'If that was a mistake, choose A correction.')
                self.assertTrue(self.revise(request, description='A typo', again=False).json()['taken_back'])
                row = self.row(request)
                self.assertEqual((row['step'], row['priority'], row['past']), (rs.SUBMITTED, 1, []))
        # Not once operations have submitted it anew, nor on a round that ended.
        self.revise(request, again=True)
        self.send(request, 'samples', 'operator', pcs=[self.sample(2).physics_config.label])
        self.assertFalse(self.revise(request, again=False).json()['taken_back'])

    def test_a_revision_nobody_asked_about_restarts_nothing(self):
        request, _edition = self.submitted_request()
        answer = self.revise(request, description='The form was open before it was submitted')
        self.assertFalse(answer.json()['again'])
        self.assertEqual((self.row(request)['step'], self.row(request)['priority']), (rs.SUBMITTED, 1))

    def test_a_revision_before_submission_keeps_what_was_done(self):
        request, edition = self.ask(priority=1), self.sample()
        self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        for again in (True, None, False):
            answer = self.revise(request, nevents=3000 + len(str(again)), again=again)
            self.assertEqual((answer.status_code, answer.json()['again']), (200, False), answer.content)
        row = self.row(request)
        self.assertEqual((row['step'], row['priority'], len(row['samples'])), (rs.SUBMIT, 1, 1))
        self.assertEqual(self.revise(request, again='yes').status_code, 400)

    def carried(self, edition, **given):
        """The requests an edition's plan row carries: number, events, priority."""
        return [(r.pk, r.nevents, r.priority) for r in
                services.pc_request_projection([edition], **given).get(edition.composed_name, [])]

    def test_each_campaign_carries_the_request_as_it_was_asked_there(self):
        for make in (self.submitted_request, self.adopted):
            with self.subTest(make=make.__name__):
                request, edition = make()
                i = 0 if make == self.submitted_request else 1
                newer = self.sample(i, release='26.12.1')
                self.revise(request, nevents=5000, again=True)
                self.assertEqual(self.carried(edition), [(request.pk, 1000, 1)])
                self.assertEqual(self.carried(newer), [(request.pk, 5000, None)])
                self.assertEqual(self.carried(edition, now=True), [(request.pk, 5000, None)])
                self.send(request, 'priority', 'pac', priority=3)
                self.assertEqual(services._sample_event_target(newer), (5000, 'requested'))
                self.assertEqual(services._sample_event_target(edition), (1000, 'requested'))
                # Marked again as the same sample, each is still one entry.
                self.task(newer, sent=timezone.now())
                self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
                self.assertEqual((self.carried(edition), self.carried(newer)),
                                 ([(request.pk, 1000, 1)], [(request.pk, 5000, 3)]))

    def test_a_request_for_other_physics_leaves_the_earlier_sample_as_it_was(self):
        request, edition = self.submitted_request()
        later = self.sample(0, release='26.12.1')
        self.revise(request, nevents=5000, beam='18x275', again=True)
        self.revise(request, nevents=7000, beam='18x275')
        for at in (edition, later):
            self.assertEqual(self.carried(at, now=True), [(request.pk, 1000, 1)])
        newer = self.sample(2, release='26.12.1')
        self.task(newer, sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=[newer.physics_config.label])
        self.assertEqual((self.carried(edition), self.carried(newer)),
                         ([(request.pk, 1000, 1)], [(request.pk, 7000, None)]))

    def test_the_next_campaign_is_proposed_as_the_request_asks_now(self):
        from pcs import assembly
        request, edition = self.submitted_request()
        label = edition.physics_config.label
        self.revise(request, nevents=5000, again=True)
        self.send(request, 'priority', 'pac', priority=2)
        block = {'available': True, 'configurations': [
            {'pc': label, 'delivered_events': 1000, 'target': 1000, 'status': 'complete', 'priority': 1}]}
        with mock.patch('pcs.assembly.campaign_completion', return_value=block):
            item, = assembly.build_assembly_items('26.07')['items']
        self.assertEqual((item['target_events'], item['priority']), (5000, 2))

    def test_the_plan_of_the_earlier_campaign_does_not_prioritize_the_new_round(self):
        from pcs import views
        request, edition = self.submitted_request()
        newer = self.sample(0, release='26.12.1')
        self.revise(request, nevents=5000, again=True)
        rows = {}
        for name in ('26.07', '26.12'):
            found = views._campaign_plan_state(Campaign.objects.get(name=name), {}, True)['rows_all']
            rows[name] = next(r for r in found if r['pc_label'] == edition.physics_config.label)
        self.assertEqual([(r['request_ids'], r['priority']) for r in rows.values()], [([], 1), ([request.pk], None)])

    def test_a_sample_adopted_in_the_new_round_is_the_requests_own(self):
        request, edition = self.adopted()
        other = self.sample(2, release='26.12.1')
        with mock.patch('pcs.services._request_form', wraps=services._request_form) as form:
            self.revise(request, beam='10x102', pc_anchor=other.composed_name, again=True)
            self.assertTrue(form.called)
        row, label = self.row(request), other.physics_config.label
        self.assertEqual(([s['pc'] for s in row['samples']], [s['pc'] for s in row['past']], [s['pc'] for s in row['shown']]),
                         ([label], [edition.physics_config.label], [label]))
        self.assertEqual((self.carried(edition), self.carried(other)), ([(request.pk, 1000, 1)], [(request.pk, 1000, None)]))
        self.send(request, 'priority', 'pac', priority=2)
        self.task(other, sent=timezone.now())
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        # A correction then is one of this round.
        self.assertFalse(self.revise(request, beam='10x102', pc_anchor=other.composed_name, again=False).json()['taken_back'])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def test_a_third_round_names_the_last_sample(self):
        request, first = self.submitted_request()
        last = self.sample(1, release='26.12.1')
        self.revise(request, nevents=5000, again=True)
        self.task(last, sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=[last.physics_config.label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.revise(request, nevents=6000, again=False)
        self.revise(request, nevents=9000, again=True)
        row, labels = self.row(request), [e.physics_config.label for e in (last, first)]
        self.assertEqual((row['step'], row['events_before'], [s['pc'] for s in row['past']], [s['pc'] for s in row['shown']]),
                         (rs.REVIEW, 6000, labels, labels[:1]))
        self.assertEqual([self.carried(e)[0][1] for e in (first, last)], [1000, 6000])

    def test_each_of_several_samples_is_asked_for_until_all_are_marked(self):
        editions = [self.sample(i) for i in (0, 1)]
        request = self.ask(priority=1, samples=2)
        for edition in editions:
            self.task(edition, sent=timezone.now() - timedelta(days=2))
        labels = [e.physics_config.label for e in editions]
        self.send(request, 'samples', 'operator', pcs=labels)
        ProdRequest.objects.filter(pk=request.pk).update(nevents=5000)
        request.refresh_from_db()
        request.data['revisions'] = [{'at': timezone.now().isoformat(), 'by': 'asker', 'again': True, 'priority': 1,
                                      'before': {'nevents': 1000}}]
        request.save(update_fields=['data'])
        newer = [self.sample(i, release='26.12.1') for i in (0, 1)]
        asked = [(request.pk, 5000, 1)]
        self.assertEqual([self.carried(e) for e in newer], [asked, asked])
        self.task(newer[0], sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=labels[:1])
        self.assertEqual([self.carried(e) for e in newer], [asked, asked])
        self.assertEqual([self.carried(e)[0][1] for e in editions], [1000, 1000])

    def test_a_sample_replaced_in_one_round_is_not_asked_for_in_the_next(self):
        request, first = self.submitted_request()
        self.revise(request, nevents=5000, again=True)
        second = self.sample(1, release='26.12.1')
        self.task(second, sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=[second.physics_config.label])
        self.revise(request, nevents=9000, again=True)
        self.assertEqual([self.carried(self.sample(i, release='27.02.1'))[0][1] for i in (0, 1)], [1000, 9000])

    def test_a_sample_marked_again_in_the_same_campaign_keeps_the_earlier_ones(self):
        older = self.sample(0, release='26.05.1')
        request, edition = self.submitted_request()
        self.revise(request, nevents=5000, again=True)
        self.task(edition, sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        self.assertEqual([self.carried(e) for e in (older, edition)], [[(request.pk, 1000, 1)], [(request.pk, 5000, None)]])

    def test_a_link_whose_sample_was_relabelled_ends_where_it_ran(self):
        request, edition = self.submitted_request()
        evgen = EvgenTag.objects.create(tag_number=903, created_by='t', status='locked',
                                        parameters={'generator': 'pythia8', 'generator_version': '8.317'})
        planned = self.sample(0, release='26.12.1')
        for moved in (edition, planned):
            moved.evgen_tag = evgen
            moved.save()
        self.assertNotEqual(self.fresh(request).data['sample_links'][0]['pc'], edition.physics_config.label)
        # The link names the newest edition, which never ran.
        data = self.fresh(request).data
        data['sample_links'][0]['edition'] = planned.pk
        ProdRequest.objects.filter(pk=request.pk).update(data=data)
        self.revise(request, nevents=5000, again=True)
        self.assertEqual(self.fresh(request).data['sample_links'][0]['ran_in'], '26.07')
        self.assertEqual([self.carried(e)[0][1] for e in (edition, planned)], [1000, 5000])

    def test_a_task_goes_out_at_the_priority_of_its_campaign(self):
        from pcs.commands import prodtask_priority_level
        request, edition = self.submitted_request()
        newer = self.sample(0, release='26.12.1')
        tasks = [self.task(e, campaign=e.campaign) for e in (edition, newer)]

        def levels():
            services._ANCHORED_PRIORITIES.update(at=0.0, value={})
            self.addCleanup(services._ANCHORED_PRIORITIES.update, at=0.0, value={})
            return [prodtask_priority_level(t, plan={}) for t in tasks]
        self.assertEqual(levels(), [(1, 'request')] * 2)
        self.revise(request, nevents=5000, again=True)
        self.assertEqual(levels(), [(1, 'request'), (None, 'none')])
        self.send(request, 'priority', 'pac', priority=3)
        self.assertEqual(levels(), [(1, 'request'), (3, 'request')])
        self.task(newer, sent=timezone.now())
        self.send(request, 'samples', 'operator', pcs=[newer.physics_config.label])
        self.assertEqual(levels(), [(1, 'request'), (3, 'request')])

    def test_the_pages_of_a_sample_show_what_is_asked_now(self):
        request, edition = self.submitted_request()
        self.sample(0, release='26.12.1')
        self.revise(request, nevents=5000, again=True)
        self.client.force_login(self.users['pac'])
        for page in (reverse('pcs:pcs_config_detail', args=[edition.physics_config.label]),
                     reverse('pcs:pcs_edition_data', args=[edition.composed_name])):
            answer = self.client.get(page)
            asked = answer.context.get('requests') or answer.context.get('prod_requests')
            self.assertEqual([(r.pk, r.nevents) for r in asked], [(request.pk, 5000)], page)

    def test_two_requests_for_the_same_are_still_marked_when_one_asks_again(self):
        request, edition = self.adopted()
        second = self.ask(by='other', physics_config_anchor=edition.composed_name)
        self.revise(request, again=True, pc_anchor=edition.composed_name, nevents=5000)
        self.assertEqual((self.row(request)['duplicates'], self.row(second)['duplicates']), ([second.pk], [request.pk]))

    def test_a_damaged_revision_record_opens_every_page(self):
        request, edition = self.submitted_request()
        request.refresh_from_db()
        whole = request.data
        for revisions in (5, None, [None, 3, 'x'], [{'at': 5, 'again': True}], [{'at': '2026-13-45T99:00', 'again': True}],
                          [{'at': '2026-12-20T10:00:00', 'again': True, 'before': 7}], [{'again': True}]):
            with self.subTest(revisions=revisions):
                ProdRequest.objects.filter(pk=request.pk).update(data=dict(whole, revisions=revisions))
                self.assertEqual(self.page().status_code, 200)
                self.assertEqual(len(self.carried(edition)), 1)

    def test_the_form_asks_what_a_revision_of_a_submitted_request_is_for(self):
        request, _edition = self.submitted_request()
        for asks, row in ((True, request), (False, self.ask())):
            self.client.force_login(self.users['asker'])
            page = self.client.get(reverse('pcs:pcs_request_composer'), {'revise': row.pk})
            self.assertEqual('What is this revision for?' in page.content.decode(), asks)

    def generator(self, request):
        """The title of a request, and what its opened row says of the generator."""
        row = self.row(request)
        self.assertNotIn('pythia', row['physics'])
        return row['generator'], row['generator_note']

    def test_the_generator_is_in_the_details_and_not_in_the_title(self):
        self.assertEqual(self.generator(self.ask()), ('pythia8 8.316', ''))
        page = self.page()
        self.assertContains(page, '<dt>Generator</dt><dd>pythia8 8.316</dd>')
        self.assertNotContains(page, 'Generator version')
        edition = self.sample()
        self.assertEqual(self.generator(self.ask(physics_config_anchor=edition.composed_name)), ('pythia8 8.316', ''))
        link = 'https://github.com/eic/samples/releases/tag/pythia8.316-1.0'
        request, _edition = self.sheet(1)
        self.assertEqual(self.generator(request), ('pythia8 8.316', link))
        self.assertContains(self.page(), f'<a href="{link}"')
        # What the sheet said when it names no sample, or nothing at all.
        ProdRequest.objects.filter(pk=request.pk).update(data={}, gen_config='eSTARlight')
        self.assertEqual(self.generator(request), ('eSTARlight', ''))
        ProdRequest.objects.filter(pk=request.pk).update(gen_config='')
        self.assertEqual(self.generator(request), ('not recorded', ''))
        ProdRequest.objects.filter(pk=request.pk).update(simu_path='/volatile/eic/EPIC/EVGEN/SINGLE/pi+/1GeV/3to50deg')
        self.assertEqual(self.generator(request), ('', ''))

    def test_the_radiation_setting_stays_in_the_title(self):
        from pcs.physics_config import generator_of
        for text, split in (('djangoh 4.6.21-1.0 noRad', ('djangoh 4.6.21-1.0', 'noRad')), ('pythia8 8.316', ('pythia8 8.316', '')),
                            ('beagle 1.03 Rad ip6', ('beagle 1.03', 'Rad ip6')), ('estarlight unrecorded', ('estarlight', '')),
                            ('unresolved', ('', '')), ('', ('', ''))):
            self.assertEqual(generator_of(mock.Mock(evgen_display=text)), split)
        self.evgen = EvgenTag.objects.create(tag_number=902, created_by='t', status='locked', parameters={
            'generator': 'djangoh', 'generator_version': '4.6.21-1.0', 'radiative': 'off'})
        request, _edition = self.sheet()
        row = self.row(request)
        self.assertIn('noRad', row['physics'])
        self.assertNotIn('djangoh', row['physics'])
        self.assertEqual(row['generator'], 'djangoh 4.6.21-1.0')

    # Requests that were not made on the form

    def sheet(self, i=0, release='26.07.3', sent=True, **given):
        """A request of the campaign sheet, as its import recorded one."""
        edition = self.sample(i, release=release)
        self.task(edition, sent=timezone.now() if sent else None)
        given.setdefault('gen_config', 'https://github.com/eic/samples/releases/tag/pythia8.316-1.0')
        return ProdRequest.objects.create(
            requestor='INCLUSIVE', source_row='a1b2c3', created_by='csv_import', nevents=1000, priority=1, background='No',
            simu_path='/volatile/eic/EPIC/EVGEN/DIS/pythia8.316-1.0/NC/10x100', description='ep NC DIS',
            data={'filters': {'beam': '10x100', 'physics': 'NC', 'q2': '', 'species': 'ep', 'energy': '', 'detector': 'epic'},
                  'physics_config_anchor': edition.composed_name, 'angular_range': '', 'other_use_text': ''}, **given), edition

    def form(self, request, who='operator'):
        """What the form holds for ``request``, and the page."""
        from monitor_app import cached_product
        from pcs import views
        self.client.logout()
        if who:
            self.client.force_login(self.users[who])
        with mock.patch.object(cached_product, 'get_product', return_value={
                'value': views._build_composer_configs(), 'built_at': None, 'refreshing': False}):
            page = self.client.get(reverse('pcs:pcs_request_composer'), {'revise': request.pk})
        return page.context['revise'], page

    def save(self, request, who='operator', **given):
        """The form saved as it opens, but for the fields ``given``."""
        held, _page = self.form(request, who)
        fields = dict(held['filters'], **{key: held[key] for key in (
            'pwgs', 'dscs', 'contact_name', 'contact_email', 'simulation', 'generator_version', 'simu_path', 'repository',
            'repository_ref', 'nevents', 'intended_use', 'description', 'requested_or_tested', 'background_mode',
            'background_tag', 'background_other')}, pc_anchor=held['anchor'])
        fields['contact_name'] = fields['contact_name'] or 'A. Tester'
        fields['contact_email'] = fields['contact_email'] or 'tester@example.org'
        fields.update(given)
        answer = self.send(request, 'revise', who, **{k: v for k, v in fields.items() if v is not None})
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()

    def test_operations_and_coordinators_revise_a_request_wherever_it_came_from(self):
        request, _edition = self.sheet()
        for who, may in (('operator', True), ('pac', True), ('convener', False), ('asker', False), (None, False)):
            self.assertEqual(self.row(request, who)['may_revise'], may, who)
        users = get_user_model().objects
        self.users['csv_import'] = users.create_user('csv_import')
        self.assertFalse(self.row(request, 'csv_import')['may_revise'])
        self.assertEqual(self.send(request, 'revise', 'asker', again=True).status_code, 403)
        held, page = self.form(request)
        self.assertContains(page, 'It came from the campaign sheet')
        self.assertContains(page, 'What is this revision for?')
        self.assertNotContains(page, 'id="rc-delete"')
        self.assertEqual(self.send(request, 'delete', 'operator').status_code, 400)
        self.assertTrue(ProdRequest.objects.filter(pk=request.pk).exists())
        self.assertFalse(self.form(request, 'asker')[0]['may_revise'])

    def test_the_form_is_filled_in_from_the_sheet_and_the_sample(self):
        request, edition = self.sheet(early_science_use=True)
        self.sample(0, release='26.12.1')  # the catalog lists the sample by its newest edition
        held, page = self.form(request)
        self.assertEqual(
            [held['filters'][k] for k in ('process', 'beam', 'generator')]
            + [held[k] for k in ('generator_version', 'repository', 'repository_ref', 'pwgs', 'intended_use', 'anchor')],
            ['DIS', '10x100', 'pythia8', '8.316', 'https://github.com/eic/samples', 'pythia8.316-1.0', ['Inclusive'],
             'early science', edition.composed_name])
        self.assertEqual((held['background_mode'], held['sheet_background']), ('none', ''))
        self.assertIn(edition.composed_name, [c['anchor'] for c in json.loads(page.context['configs_json'])])
        ProdRequest.objects.filter(pk=request.pk).update(background='Yes', requestor='jdoe@example.org', gen_config='own 1.0')
        request.refresh_from_db()
        held, page = self.form(request)
        self.assertContains(page, 'says &ldquo;Yes&rdquo; for background')
        self.assertEqual((held['contact_email'], held['pwgs'], held['repository']), ('jdoe@example.org', [], ''))
        ProdRequest.objects.filter(pk=request.pk).update(requestor='TRACKING', simu_path='/x/EVGEN/SINGLE/pi+/1GeV/3to50deg')
        request.refresh_from_db()
        self.assertEqual([self.form(request)[0][k] for k in ('dscs', 'simulation')], [['Tracking'], 'single'])
        # A gun the form cannot ask for, an eta scan, is not in its catalog.
        request.data.update(physics_config_anchor='', filters={'physics': 'SINGLE', 'species': 'pi+', 'energy': '1GeV', 'beam': ''})
        request.save(update_fields=['data'])
        filters = self.form(request)[0]['filters']
        self.assertEqual([filters[k] for k in ('particle', 'gun_energy', 'sample')], ['pi+', '1GeV', ''])

    def test_a_correction_leaves_a_sheet_request_where_it_stands(self):
        for sent in (True, False):
            with self.subTest(sent=sent):
                request, edition = self.sheet(sent=sent, i=int(sent))
                step = self.row(request)['step']
                self.assertEqual(step, rs.SUBMITTED if sent else rs.SUBMIT)
                # Nothing it lacks and no review holds it up.
                self.save(request, nevents='2M', repository='', again=False)
                row = self.row(request)
                self.assertEqual(
                    (row['step'], row['priority'], row['missing'], row['review_asked'], row['source'], row['nevents']),
                    (step, 1, [], False, 'sheet', 2000000))
                request.refresh_from_db()
                self.assertNotIn('composer', request.data)
                self.assertEqual(request.data['angular_range'], '')
                self.assertEqual(self.carried(edition), [(request.pk, 2000000, 1)])

    def test_a_sheet_request_asked_for_again_is_like_any_other(self):
        request, edition = self.sheet()
        label = edition.physics_config.label
        self.assertTrue(self.save(request, nevents='5M', again=True)['again'])
        row = self.row(request)
        self.assertEqual((row['step'], row['missing'], row['source'], row['events_before'], row['priority_before']),
                         (rs.REVIEW, [], 'sheet', 1000, 1))
        self.assertIn('DIS', row['physics'])
        self.assertContains(self.page(), f'{label} was submitted before the revision')
        self.assertIn('awaiting review', services.request_review_warning(self.fresh(request)))
        # The next campaign asks for more; the one it ran in is left alone.
        newer = self.sample(0, release='26.12.1')
        self.assertEqual((self.carried(edition), self.carried(newer)),
                         ([(request.pk, 1000, 1)], [(request.pk, 5000000, None)]))
        self.send(request, 'convener-review', 'convener', verdict='approved')
        self.send(request, 'priority', 'pac', priority=2)
        self.task(newer, sent=timezone.now())
        self.assertEqual(self.send(request, 'samples', 'operator', pcs=[label]).status_code, 200)
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)

    def fresh(self, request):
        return ProdRequest.objects.get(pk=request.pk)

    def test_what_a_sheet_request_lacks_is_said_once_it_is_asked_for_again(self):
        request, _edition = self.sheet(gen_config='pythia8')
        self.assertEqual(self.row(request)['missing'], [])
        self.save(request, again=True)
        row = self.row(request)
        self.assertEqual((row['step'], row['missing']), (rs.REQUEST, [
            'the configuration repository', 'the tag or commit of the configuration repository']))
        # It waits on who asked for it again, not on the account that imported it.
        self.assertTrue(self.row(request, 'operator')['revise_now'])
        self.assertFalse(self.row(request, 'pac')['revise_now'])
        self.assertTrue(self.save(request, again=False)['taken_back'])
        row = self.row(request)
        self.assertEqual((row['step'], row['priority'], row['missing']), (rs.SUBMITTED, 1, []))

    def test_every_campaign_a_sheet_request_ran_in_keeps_what_was_asked(self):
        """The sheet names a request's sample by its first edition; it ran in
        the campaigns since."""
        request, first = self.sheet(release='26.05.1')
        last, planned = self.sample(0, release='26.07.3'), self.sample(0, release='26.12.1')
        self.task(last, sent=timezone.now())
        self.task(planned)  # a draft, not sent
        self.save(request, nevents='5M', again=True)
        self.assertEqual([self.carried(e)[0][1] for e in (first, last, planned)], [1000, 1000, 5000000])
        # The next round ran in 26.12, and the one after asks for more still.
        ProdTask.objects.filter(dataset=planned).update(overrides={'queued': {'by': 'o', 'at': timezone.now().isoformat()}})
        self.send(request, 'samples', 'operator', pcs=[planned.physics_config.label])
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.assertEqual([self.carried(e)[0][1] for e in (first, last, planned)], [1000, 1000, 5000000])
        self.save(request, nevents='9M', again=True)
        after = self.sample(0, release='27.02.1')
        self.assertEqual([self.carried(e)[0][1] for e in (first, last, planned, after)], [1000, 1000, 5000000, 9000000])

    def test_filling_in_what_was_not_recorded_asks_for_the_same_sample(self):
        self.evgen = EvgenTag.objects.create(tag_number=904, created_by='t', status='locked',
                                             parameters={'generator': 'pythia8'})
        request, _edition = self.sheet(gen_config='')
        planned = self.sample(0, release='26.12.1')
        self.save(request, nevents='2M', again=False)
        self.save(request, nevents='5M', again=True)
        self.assertIn('the generator version', self.row(request)['missing'])
        self.save(request, generator_version='8.316')
        self.assertEqual(self.carried(planned), [(request.pk, 5000000, None)])
        # So does a request on the form, which names no sample.
        self.evgen = EvgenTag.objects.get(tag_number=901)
        form, _edition = self.submitted_request(1, generator_version='')
        ProdRequest.objects.filter(pk=form.pk).update(gen_config='pythia8')
        self.revise(form, nevents=5000, beam='10x100', again=True)
        self.assertEqual(self.carried(self.sample(1, release='26.12.1')), [(form.pk, 5000, None)])
        # Named by another of its editions it is that sample still.
        self.save(request, pc_anchor=planned.composed_name)
        self.assertEqual(self.carried(planned), [(request.pk, 5000000, None)])

    def test_a_sheet_request_with_no_dated_run_can_be_asked_for_again(self):
        request, edition = self.sheet(sent=False)
        ProdTask.objects.filter(dataset=edition).update(status='past_output')
        self.assertEqual(self.row(request)['step'], rs.SUBMITTED)
        self.save(request, again=True)
        row = self.row(request)
        self.assertEqual((row['step'], [s['state'] for s in row['past']]), (rs.REVIEW, [rs.BEFORE]))

    def test_a_correction_after_a_run_with_no_date_is_said(self):
        request, edition = self.sheet(sent=False)
        ProdTask.objects.filter(dataset=edition).update(status='past_output')
        self.assertNotContains(self.page(), 'Corrected on')
        self.save(request, nevents='2M', again=False)
        self.assertContains(self.page(), 'Corrected on')

    def test_a_group_the_form_does_not_know_stays_on_the_request(self):
        request, _edition = self.sheet()
        ProdRequest.objects.filter(pk=request.pk).update(requestor='SOFTWARE')
        self.save(request, again=False)
        self.assertEqual(self.fresh(request).requestor, 'SOFTWARE')

    def test_a_group_taken_off_gives_way_to_who_asked(self):
        request, _edition = self.sheet()
        ProdRequest.objects.filter(pk=request.pk).update(requestor='jdoe@example.org')
        self.save(request, pwgs=['Inclusive'], again=False)
        self.assertEqual(self.fresh(request).requestor, 'Inclusive')
        self.save(request, pwgs=[], again=False)
        self.assertEqual(self.fresh(request).requestor, 'jdoe@example.org')
        self.assertEqual(self.row(request)['groups'], [])
        other, _edition = self.sheet(1)
        self.save(other, pwgs=[], again=True)
        row = self.row(other)
        self.assertEqual((self.fresh(other).requestor, row['groups']), ('', []))
        self.assertIn('nopwg', row['more'])

    def test_a_correction_changes_only_what_was_corrected(self):
        gun = PhysicsTag.objects.create(tag_number=1950, category=PhysicsCategory.objects.get(name='DIS'), created_by='t',
                                        status='locked', parameters={'process': 'SINGLE', 'particle': 'e-', 'gun_energy': '10GeV'})
        self.physics[1] = gun
        path = '/volatile/eic/EPIC/EVGEN/SINGLE/e-/10GeV/etaScan'
        request, edition = self.sheet(1)
        ProdRequest.objects.filter(pk=request.pk).update(simu_path=path, gen_config='', background='Yes')
        Dataset.objects.filter(pk=edition.pk).update(sample_name='etaScan')
        # The form cannot ask for the angle of an eta scan: it opens without.
        held, _page = self.form(request)
        self.assertEqual([held['filters'][k] for k in ('particle', 'gun_energy', 'sample')], ['e-', '10GeV', ''])
        self.save(request, description='in words', contact_name='', contact_email='', again=False)
        fresh = self.fresh(request)
        self.assertEqual((fresh.simu_path, fresh.description, fresh.data['physics_config_anchor']),
                         (path, 'in words', edition.composed_name))
        self.assertNotIn('contact_name', fresh.data)
        # What the sheet said of the background stays a question.
        held, page = self.form(request)
        self.assertEqual((held['sheet_background'], held['filled_in']), ('Yes', False))
        self.assertNotContains(page, 'filled in from what was')
        # Other physics is not in those files.
        self.save(request, gun_energy='5GeV', pc_anchor='', again=False)
        self.assertEqual(self.fresh(request).simu_path, '')

    def test_the_contact_is_one_person(self):
        request, _edition = self.sheet()
        self.assertNotIn('contact_name', self.save(request, nevents='2M', contact_name='', contact_email='', again=False)['changed'])
        self.assertEqual(self.row(request)['contact'], '')
        self.assertEqual(self.send(request, 'revise', 'pac', description='x', background_mode='none', again=True).status_code, 400)
        self.assertEqual(self.send(request, 'revise', 'pac', description='x', background_mode='none', contact_name='P').status_code, 400)
        self.save(request, 'pac', contact_name='P. A. Coordinator', contact_email='pac@example.org', again=True)
        self.assertEqual(self.row(request)['contact'], 'P. A. Coordinator')
        self.assertEqual(self.send(request, 'revise', 'pac', description='x', background_mode='none').status_code, 400)

    def test_a_registered_sample_is_revised_as_its_registrants(self):
        tag = BackgroundTag.objects.create(tag_number=901, created_by='t', status='locked', parameters={'background_type': 'BEAMGAS'})
        request, edition = self.sheet()
        edition.background_tag = tag
        edition.save()
        ProdRequest.objects.filter(pk=request.pk).update(
            requestor='jdoe@example.org', source_row='rucio:epic:/EVGEN/x', background='',
            data={'physics_config_anchor': edition.composed_name, 'registered_sample': True})
        self.assertEqual([self.row(request, who)['contact'] for who in ('pac', None)], ['jdoe@example.org', ''])
        # A sample the catalog does not have yet is read from its edition.
        from monitor_app import cached_product
        self.client.force_login(self.users['pac'])
        with mock.patch.object(cached_product, 'get_product', return_value={
                'value': {'configs': []}, 'built_at': None, 'refreshing': True}):
            stale = self.client.get(reverse('pcs:pcs_request_composer'), {'revise': request.pk}).context['revise']
        held, page = self.form(request, 'pac')
        for found in (stale, held):
            self.assertEqual([found['filters'][k] for k in ('process', 'beam', 'generator')]
                             + [found[k] for k in ('generator_version', 'background_tag', 'contact_name', 'contact_email')],
                             ['DIS', '10x100', 'pythia8', '8.316', tag.tag_label, 'jdoe@example.org', 'jdoe@example.org'])
        self.assertContains(page, 'It came from the sample registration')
        visitor, _page = self.form(request, None)
        self.assertEqual((visitor['contact_name'], visitor['contact_email']), ('', ''))
        self.save(request, 'pac', pwgs=['Inclusive'], again=False)
        self.assertEqual(self.row(request)['contact'], 'jdoe@example.org')

    def test_who_may_not_revise_is_told_who_may(self):
        sheet, form = self.sheet()[0], self.ask()
        self.assertNotIn('submitter', self.send(sheet, 'revise', 'other').json()['error'])
        self.assertIn('submitter', self.send(form, 'revise', 'other').json()['error'])
        self.assertContains(self.form(sheet, 'other')[1], 'title="This request is revised by the physics analysis')
        self.assertContains(self.form(form, 'other')[1], 'title="A request is revised by its submitter')
        self.assertContains(self.form(form, 'asker')[1], 'id="rc-delete"')

    def test_samples_that_differ_only_in_name_are_told_apart(self):
        found = []
        for name in ('edecay', 'mudecay'):
            request, edition = self.sheet()
            edition.sample_name, edition.dataset_name, edition.did = name, name, name
            edition.save()
            data = dict(request.data, physics_config_anchor=edition.composed_name)
            ProdRequest.objects.filter(pk=request.pk).update(data=data, source_row=name)
            found.append((self.fresh(request), edition, name))

        def told_apart():
            for request, _edition, name in found:
                row = self.row(request)
                self.assertIn(name, row['physics'])
                self.assertEqual(row['duplicates'], [])
        told_apart()
        for request, edition, _name in found:
            self.save(request, again=True, sample='')
        told_apart()
        for request, edition, _name in found:
            self.task(edition, sent=timezone.now())
            self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        told_apart()

    def test_a_new_import_takes_the_requests_along_with_a_renamed_sample(self):
        import csv
        import tempfile
        Campaign.objects.create(name='26.07', lifecycle='current')
        PhysicsCategory.objects.create(digit=2, name='DIS_NC', created_by='t')
        base = '/volatile/eic/EPIC/EVGEN/DIS/NC/10x100/minQ2=%d'
        rows = [{'Dataset Path': base % q2, 'Generator/Dataset Version': '', 'DSC or PWG': 'inclusive', 'Priority': '1',
                 'Number of Events': '1M', 'Background': 'No'} for q2 in (1, 10)]
        with tempfile.NamedTemporaryFile('w', suffix='.csv', newline='') as sheet:
            writer = csv.DictWriter(sheet, rows[0])
            writer.writeheader()
            writer.writerows(rows)
            sheet.flush()
            services.import_default_datasets_csv(sheet.name)
            requests = list(ProdRequest.objects.order_by('pk'))
            for request in requests:
                edition = Dataset.objects.get(composed_name=request.data['physics_config_anchor'])
                edition.evgen_tag = self.evgen
                edition.save()
                request.data['physics_config_anchor'] = edition.composed_name
                request.save(update_fields=['data'])
            based = self.ask(physics_config_anchor=edition.composed_name)
            self.save(requests[0], nevents='3M', again=False)
            services.import_default_datasets_csv(sheet.name)
        names = [self.fresh(r).data['physics_config_anchor'] for r in requests + [based]]
        self.assertEqual([Dataset.objects.filter(composed_name=name).count() for name in names], [1, 1, 1])
        self.assertEqual((names[1], len(set(names))), (names[2], 2))
        self.assertEqual([self.fresh(r).nevents for r in requests], [3000000, 1000000])

    def test_a_new_import_of_the_sheet_leaves_a_revised_request_alone(self):
        import csv
        import tempfile
        Campaign.objects.create(name='26.07', lifecycle='current')
        columns = {'Dataset Path': '/volatile/eic/EPIC/EVGEN/SINGLE/pi+/1GeV/3to50deg', 'Generator/Dataset Version': '',
                   'DSC or PWG': 'tracking', 'Priority': '1', 'Number of Events': '1M', 'Background': 'No'}
        with tempfile.NamedTemporaryFile('w', suffix='.csv', newline='') as sheet:
            writer = csv.DictWriter(sheet, columns)
            writer.writeheader()
            writer.writerow(columns)
            sheet.flush()
            services.import_default_datasets_csv(sheet.name)
            request = ProdRequest.objects.get()
            self.assertEqual(request.nevents, 1000000)
            self.save(request, nevents='3M', again=False)
            answer = services.import_default_datasets_csv(sheet.name)
        self.assertEqual((answer['errors'], self.fresh(request).nevents), ([], 3000000))

    def test_linked_sheet_requests_are_not_taken_for_one_another(self):
        """What the sheet recorded of the physics is too little to compare."""
        found = [self.sheet(i) for i in (0, 1)]
        for request, edition in found:
            self.send(request, 'samples', 'operator', pcs=[edition.physics_config.label])
        self.assertEqual([self.row(r)['duplicates'] for r, _e in found], [[], []])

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
        # Somebody else's own requests are not this reader's.
        self.assertEqual(self.shown(self.page('pac', f='step:mine')), {waiting.pk, prioritized.pk})
        # An empty box is no place to start.
        self.assertEqual(self.shown(self.page('operator')), {waiting.pk, prioritized.pk})
        ProdRequest.objects.filter(pk=waiting.pk).update(priority=3)
        self.assertEqual(self.shown(self.page('convener')), {waiting.pk, prioritized.pk})

    def test_each_reader_gets_their_own_buttons(self):
        request = self.ask()
        wanted = {'pac': {'may_flag', 'may_revise'}, 'convener': {'may_review'}, 'asker': {'may_revise'},
                  'other': set(), None: set(), 'operator': {'may_flag', 'may_revise', 'may_submit'}}
        for who, may in wanted.items():
            with self.subTest(who=who):
                row = self.row(request, who)
                self.assertEqual({k for k in ('may_flag', 'may_revise', 'may_review', 'may_submit') if row[k]}, may)
                page = self.page(who).content.decode()
                self.assertEqual('class="form-select form-select-sm rq-prio"' in page, who in ('pac', 'operator'))
                self.assertEqual('A. Tester' in page, who is not None)

    def test_a_convener_kept_from_acting_is_offered_no_review(self):
        request = self.ask()
        authority.set_rights('convener', 'read')
        self.assertFalse(self.row(request, 'convener')['may_review'])
        self.assertNotContains(self.page('convener'), 'You review requests')

    def test_a_request_naming_no_working_group_is_not_reviewed(self):
        request = self.ask(pwgs=[], dscs=['Calorimetry'])
        ProdRequest.objects.filter(pk=request.pk).update(requestor='Calorimetry')
        self.assertEqual(self.row(request)['step'], rs.PRIORITY)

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
