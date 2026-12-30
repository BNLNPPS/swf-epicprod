"""PostgreSQL integration tests for reading a campaign's plan from a program
(GET /pcs/api/plan/): the same rows as the plan page in both of its views,
what a row says, and who may read it."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

from ai.models import Proposal
from monitor_app import cached_product
from pcs.models import Campaign, PhysicsConfig, PhysicsTag
from pcs.services import (campaign_edition_set_withdrawn, campaign_plan_convener_set,
                          campaign_plan_entries_set, campaign_plan_get)
from pcs.test_instancing_plan_db import NUMBERS, SOURCE, TARGET
from pcs.test_plan_add_db import AddFixture

DIS = {'process': 'DIS_NC', 'beam_energy_electron': '10', 'beam_energy_hadron': '100',
       'q2_range': 'q2_1to10', 'decay_mode': 'ee'}
DEMP = {'process': 'DEMP', 'beam_energy_electron': '18', 'beam_energy_hadron': '275'}


class PlanApi(AddFixture, TestCase):
    """A campaign with a plan and results: self.a approved for it and not
    made, self.b made in it and proposed, two more only proposed."""

    def setUp(self):
        super().setUp()
        self.c, self.d = self.configuration(), self.configuration()
        for ds, parameters in ((self.a, DIS), (self.b, DEMP), (self.c, DIS), (self.d, DEMP)):
            PhysicsTag.objects.filter(pk=ds.physics_tag_id).update(parameters=parameters)
        for ds, groups in ((self.a, ['TRACKING']), (self.b, ['INCLUSIVE']),
                           (self.c, ['INCLUSIVE', 'EDT']), (self.d, [])):
            PhysicsConfig.objects.filter(label=self.label(ds)).update(requestors=groups)
        for ds, target in ((self.b, 5_000_000), (self.c, 2_000_000), (self.d, None)):
            row = self.propose(ds)
            row.payload = {'disposition': 'include', 'target_events': target, 'priority': 1,
                           'evidence': '26.07: complete, delivered 1,000 of target 1,000; asked for'}
            row.save()
        self.delivery = {}
        real = cached_product.get_product

        def product(name, *args, **kwargs):
            if name == 'prod_hub_campaign_completion':
                return {'value': [{'campaign': name, 'pcs': pcs} for name, pcs in self.delivery.items()]}
            return real(name, *args, **kwargs)
        held = patch.object(cached_product, 'get_product', product)
        held.start()
        self.addCleanup(held.stop)

    def delivered(self, ds, editions, target, status, withdrawn=(), campaign=TARGET):
        """``ds``'s entry in the campaign's completion record."""
        counted = sum(n for edition, n in editions.items() if edition not in withdrawn)
        self.delivery.setdefault(campaign, []).append({
            'pc': self.label(ds), 'delivered_events': counted, 'target': target, 'status': status,
            'completion': min(counted / target, 1.0) if target else None,
            'delivered_editions': [{'edition': edition, 'events': n, 'files': 1, 'withdrawn': edition in withdrawn}
                                   for edition, n in editions.items()]})

    def recommend(self, ds, group, choice, size=None, comment='', by='convener'):
        campaign_plan_convener_set(TARGET, group, [
            {'pc': self.label(ds), 'choice': choice, 'target_events': size, 'comment': comment}], convener=by)

    def read(self, who='reader', header=None, **query):
        """GET /pcs/api/plan/ with ``who``'s API token and no session."""
        self.client.logout()
        if who:
            user = get_user_model().objects.get(username=who)
            header = f'Token {Token.objects.get_or_create(user=user)[0].key}'
        return self.client.get(reverse('pcs:campaign_plan'), query,
                               **({'HTTP_AUTHORIZATION': header} if header else {}))

    def rows(self, **query):
        return {row['pc']: row for row in self.read(**{'campaign': TARGET, **query}).json()['rows']}

    def found(self, **query):
        return list(self.rows(**query))

    # The page's rows

    def test_a_token_reads_the_rows_the_page_shows(self):
        self.delivered(self.b, {'26.12.1': 100_000}, 400_000, 'below target')
        self.recommend(self.c, 'INCLUSIVE', 'include', 3_000_000)
        seen = set()
        for query in ({}, {'editions': '0'}, {'editions': '1'}, {'f': 'process:DEMP'}, {'f': 'process:DEMP|beam:10x100'},
                      {'f': 'process:DEMP|process:DIS_NC'}, {'n': 'process:DIS_NC|priority:1'}, {'priority': '2'},
                      {'f': 'stage:approved'}, {'f': 'stage:decide|decision:open'}, {'f': 'decision:include'},
                      {'f': 'convener:partial'}, {'f': 'requestor:Unassigned'}, {'f': 'nosuch:x'}, {'astate': 'denied'},
                      {'editions': '1', 'f': 'status:below-target'}, {'editions': '1', 'status': 'complete'},
                      {'editions': '1', 'f': 'process:DEMP'}, {'editions': '1', 'f': 'process:DIS_NC'},
                      {'editions': '1', 'user_view': '1'}, {'campaign': SOURCE}, {'campaign': SOURCE, 'editions': '0'},
                      {'campaign': SOURCE, 'f': 'process:DEMP'}):
            with self.subTest(query):
                query = {'campaign': TARGET, **query}
                answer = self.read(**query).json()
                self.client.force_login(get_user_model().objects.get(username='reader'))
                page = self.client.get(reverse('pcs:pcs_campaign_plan'), query).context
                self.assertEqual([r['pc'] for r in answer['rows']],
                                 [r['pc_label'] for r in page['rows'] if not r['if_hidden']])
                self.assertEqual((answer['count'], answer['total']), (page['shown'], page['total']))
                self.assertEqual(answer['view'], 'plan' if page['assembly'] else 'results')
                self.assertEqual(answer['source'] or '', page['plan_source'])
                self.assertEqual([v['label'].lower() for v in page['view_switch']['views'] if v['url']], answer['views'])
                seen.add((answer['campaign'], answer['view'], answer['count']))
        # Not all of them empty, nor all of them whole.
        self.assertLessEqual({(TARGET, 'plan', 4), (TARGET, 'plan', 2), (TARGET, 'plan', 0), (TARGET, 'results', 1),
                              (TARGET, 'results', 0), (SOURCE, 'results', 4), (SOURCE, 'results', 2)}, seen)

    def test_without_a_campaign_it_is_the_current_one(self):
        self.assertEqual(self.read().json()['campaign'], SOURCE)
        Campaign.objects.filter(name=SOURCE).update(lifecycle='last')
        self.assertEqual(self.read().json()['campaign'], TARGET)

    def test_a_name_that_is_no_campaign_shows_no_plan(self):
        answer = self.read(campaign='26.13')
        self.assertEqual((answer.status_code, answer.json()),
                         (404, {'detail': 'There is no campaign 26.13.', 'campaigns': [SOURCE, TARGET]}))
        Campaign.objects.update(lifecycle='closed')
        answer = self.read()
        self.assertEqual((answer.status_code, answer.json()),
                         (404, {'detail': 'There is no current or future campaign.', 'campaigns': []}))

    def test_a_campaign_with_nothing_in_it_has_no_rows(self):
        Campaign.objects.create(name='27.03', lifecycle='future', created_by='owner')
        self.assertEqual(self.read(campaign='27.03').json(), {
            'campaign': '27.03', 'view': 'results', 'views': [], 'source': None, 'total': 0, 'count': 0,
            'query': {}, 'rows': []})

    # What a row says

    def test_every_field_of_a_row_to_decide(self):
        self.maxDiff = None
        self.delivered(self.c, {SOURCE: 1000}, 1000, 'complete', campaign=SOURCE)
        self.recommend(self.c, 'INCLUSIVE', 'include', 3_000_000, 'Needed for F2')
        self.recommend(self.c, 'EDT', 'include', 1_000_000, by='other')
        row, label = self.rows()[self.label(self.c)], self.label(self.c)
        proposal = self.proposal(self.c)
        given = Campaign.objects.get(name=TARGET).data['convener_recommendations'][label]

        def at(group):
            return given[group]['at'].replace('+00:00', 'Z')
        for rec in row['conveners']['recommendations']:
            self.assertEqual(rec.pop('at')[:19], at(rec['group'])[:19])
        self.assertEqual(row, {
            'pc': label, 'url': f'{reverse("pcs:pcs_campaign_plan")}?campaign={TARGET}&editions=0#pc-{label}',
            'physics': self.c.physics_tag.tag_label, 'process': 'DIS_NC', 'beam': '10x100', 'q2': 'q2_1to10',
            'settings': 'decay_mode: ee', 'generator': '', 'sample': '', 'requestors': ['INCLUSIVE', 'EDT'],
            'priority': 1, 'task': None, 'withdrawn': False, 'target': 3_000_000, 'task_target': None, 'release': None,
            'stage': 'decide', 'decision': 'include', 'decided_at': None, 'proposal': proposal.ref,
            'proposed': {'decision': 'include', 'target': 2_000_000}, 'evidence': 'asked for',
            'conveners': {'state': 'agree', 'groups': ['INCLUSIVE', 'EDT'], 'change_asked_by': [], 'recommendations': [
                {'group': 'EDT', 'decision': 'include', 'target': 1_000_000, 'comment': '', 'by': 'other'},
                {'group': 'INCLUSIVE', 'decision': 'include', 'target': 3_000_000, 'comment': 'Needed for F2',
                 'by': 'convener'}]}})

    def proposal(self, ds):
        return Proposal.objects.get(action='campaign_plan', subject_key=self.label(ds), status='proposed')

    def test_a_decided_row_and_one_without_an_answer(self):
        rows = self.rows()
        decided, made, open_ = (rows[self.label(ds)] for ds in (self.a, self.b, self.d))
        self.assertEqual((decided['stage'], decided['decision'], decided['target'], decided['priority'], decided['proposed']),
                         ('approved', 'include', 1000, 2, None))
        self.assertEqual(decided['decided_at'][:19], campaign_plan_get(TARGET)[self.label(self.a)]['updated_at'][:19])
        # Its conveners have not answered, so someone has to choose.
        self.assertEqual((made['stage'], made['decision'], made['conveners']['state'], made['release']),
                         ('decide', 'open', 'waiting', '26.12.1'))
        self.assertEqual(made['task'], self.task(self.edition).get().composed_name)
        self.assertEqual((open_['target'], open_['requestors'], open_['conveners']['state']), (None, [], 'none'))
        self.recommend(self.a_group('EDT'), 'EDT', 'retire')
        self.assertEqual(self.rows()[self.label(self.a)]['conveners']['change_asked_by'], ['EDT'])

    def a_group(self, group):
        PhysicsConfig.objects.filter(label=self.label(self.a)).update(requestors=[group])
        return self.a

    def test_the_stage_and_the_decision_are_the_filters_own(self):
        for ds in (self.c, self.d):
            self.proposal(ds).delete()
        self.apply(self.d, 'retire')
        self.propose(self.c, status='denied')
        rows = self.rows()
        self.assertEqual({rows[self.label(ds)]['decision'] for ds in (self.d, self.c)}, {'retire', 'denied'})
        for key in ('stage', 'decision'):
            for value in {row[key] for row in rows.values()}:
                self.assertEqual(self.found(f=f'{key}:{value}'),
                                 [pc for pc, row in rows.items() if row[key] == value], (key, value))

    def test_every_field_of_a_result(self):
        self.maxDiff = None
        self.delivered(self.b, {'26.12.0': 300_000, '26.12.1': 100_000}, 400_000, 'complete')
        label = self.new
        row, = self.read(campaign=TARGET, editions='1').json()['rows']
        self.assertEqual(row, {
            'pc': label, 'url': f'{reverse("pcs:pcs_campaign_plan")}?campaign={TARGET}&editions=1#pc-{label}',
            'physics': self.b.physics_tag.tag_label, 'process': 'DEMP', 'beam': '18x275', 'q2': '', 'settings': '',
            'generator': '', 'sample': '', 'requestors': ['INCLUSIVE'], 'priority': 3,
            'task': self.task(self.edition).get().composed_name, 'withdrawn': False, 'background': None,
            'dataset': self.edition.composed_name, 'requests': [], 'target': 400_000, 'target_source': 'included',
            'requested': None, 'release': '26.12.1', 'delivered': 100_000, 'percent': 25, 'delivered_total': 400_000,
            'releases': [{'release': '26.12.0', 'delivered': 300_000, 'percent': 75, 'withdrawn': False},
                         {'release': '26.12.1', 'delivered': 100_000, 'percent': 25, 'withdrawn': False}],
            'status': 'complete', 'next_campaign': 'continue'})

    def test_a_withdrawn_release_is_marked_and_not_counted(self):
        campaign_edition_set_withdrawn(TARGET, '26.12.1', True, note='test only', changed_by='owner')
        self.delivered(self.b, {'26.12.1': 100_000}, 400_000, 'below target', withdrawn=['26.12.1'])
        row, = self.read(campaign=TARGET, editions='1').json()['rows']
        self.assertEqual((row['withdrawn'], row['status'], row['delivered_total']), (True, 'below-target', 0))
        self.assertEqual(row['releases'],
                         [{'release': '26.12.1', 'delivered': 100_000, 'percent': 25, 'withdrawn': True}])
        self.assertTrue(self.rows()[self.new]['withdrawn'])

    def test_a_configuration_with_no_edition_names_its_own_generator(self):
        """A row whose configuration nothing was ever made of says what its
        own record holds, as the page does."""
        tag = PhysicsTag.objects.create(tag_number=next(NUMBERS), category=self.category, parameters=DEMP,
                                        created_by='owner')
        PhysicsConfig.objects.create(label='pc999901', config_key='bare', physics_tag=tag, sample_name='pi+',
                                     evgen_display='eSTARlight 1.2.0', requestors=['EDT'])
        campaign_plan_entries_set(TARGET, {'pc999901': {'disposition': 'defer', 'target_events': None, 'priority': None}},
                                  'test decision', changed_by='owner')
        row = self.rows()['pc999901']
        self.assertEqual((row['generator'], row['sample'], row['beam'], row['requestors'], row['task']),
                         ('eSTARlight 1.2.0', 'pi+', '18x275', ['EDT'], None))
        self.assertEqual((row['stage'], row['decision']), ('aside', 'defer'))
        self.assertIn('eSTARlight 1.2.0', self.page())

    # The search and the query

    def test_the_search_finds_a_text_in_a_row(self):
        self.recommend(self.c, 'INCLUSIVE', 'include', 3_000_000, 'Needed for  F2')
        a, b, c, d = (self.label(ds) for ds in (self.a, self.b, self.c, self.d))
        for q, want in ((a, {a}), ('needed FOR f2', {c}), ('3,000,000', {c}), ('3000000', {c}), ('approved', {a}),
                        ('demp', {b, d}), ('10x100 · q2_1to10', {a, c}), ('26.12.1', {b}), ('/pcs/plan/', set()),
                        ('nothing like it', set())):
            self.assertEqual(set(self.found(q=q)), want, q)
        self.assertEqual(set(self.found(q='demp', f='priority:none')), set())

    def test_the_answer_says_which_query_was_understood(self):
        for query, understood in (({}, {}), ({'f': 'DEMP'}, {}), ({'step': 'open'}, {}),
                                  ({'f': 'process:DEMP|18x275', 'q': ' pc '}, {'f': 'process:DEMP', 'q': 'pc'}),
                                  ({'priority': '1'}, {'n': 'priority:1'}), ({'f': 'dispo:retire'}, {'f': 'decision:retire'})):
            self.assertEqual(self.read(campaign=TARGET, **query).json()['query'], understood, query)

    # Who may read it, and that it only reads

    def test_it_is_refused_without_a_sign_in_or_a_token(self):
        for header in (None, 'Token wrong', 'Basic cmVhZGVyOng='):
            answer = self.read(who=None, header=header, campaign=TARGET)
            self.assertIn(answer.status_code, (401, 403), header)
            self.assertNotIn(self.new, answer.content.decode())
        self.client.force_login(get_user_model().objects.get(username='reader'))
        self.assertEqual(self.client.get(reverse('pcs:campaign_plan')).status_code, 200)

    def test_a_token_that_was_taken_back_reads_nothing(self):
        user = get_user_model().objects.get(username='reader')
        key = Token.objects.create(user=user).key
        self.assertEqual(self.read(who=None, header=f'Token {key}').status_code, 200)
        Token.objects.filter(user=user).delete()
        self.assertIn(self.read(who=None, header=f'Token {key}').status_code, (401, 403))
        key = Token.objects.create(user=user).key
        get_user_model().objects.filter(pk=user.pk).update(is_active=False)
        self.assertIn(self.read(who=None, header=f'Token {key}').status_code, (401, 403))

    def test_it_only_reads(self):
        token = Token.objects.create(user=get_user_model().objects.get(username='operator'))

        def held():
            return (Campaign.objects.filter(name=TARGET).values().get(),
                    list(Proposal.objects.order_by('pk').values_list('pk', 'status', 'payload')))
        before = held()
        for method in ('post', 'put', 'patch', 'delete'):
            answer = getattr(self.client, method)(reverse('pcs:campaign_plan'), '{}', content_type='application/json',
                                                  HTTP_AUTHORIZATION=f'Token {token.key}')
            self.assertEqual(answer.status_code, 405, method)
        self.assertEqual(self.read('operator', campaign=TARGET).status_code, 200)
        self.assertEqual(held(), before)
