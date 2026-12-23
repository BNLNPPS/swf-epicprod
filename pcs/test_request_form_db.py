"""PostgreSQL tests of the production request form: its page
(``/pcs/request/``), what a request must give, how it is recorded, and what
the request list shows of it."""

import json
import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from monitor_app.models import UserPreference

from pcs import request_form, services, views
from pcs.models import Dataset, EvgenTag, PhysicsCategory, PhysicsConfig, PhysicsTag, ProdRequest
from pcs.physics_config import config_name, physics_config_key

JETS = 'Jets and Heavy Flavour'
CONTACT = {'contact_name': 'A. Tester', 'contact_email': 'tester@example.org', 'background_mode': 'none'}
GENERATOR = {
    **CONTACT, 'simulation': 'generator', 'pwgs': ['Inclusive'], 'process': 'DIS', 'beam': '10x100',
    'generator': 'pythia8', 'generator_version': '8.316', 'simu_path': 'epic:/EVGEN/DIS/sample',
    'repository': 'https://example.org/cards', 'repository_ref': 'v1.2', 'nevents': '1.5 million'}
SINGLE = {
    **CONTACT, 'simulation': 'single', 'dscs': ['Calorimetry', 'Tracking'], 'particle': 'pi+, pi-',
    'gun_energy': '1, 5, 10 GeV', 'sample': '3 to 50 deg, eta -1.7', 'nevents': '500k'}


class RequestForm(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('tester')
        self.client.force_login(self.user)

    def compose(self, form, **changes):
        return self.client.post('/pcs/api/prod-requests/compose/', json.dumps({**form, **changes}),
                                content_type='application/json')

    def made(self, form, **changes):
        answer = self.compose(form, **changes)
        self.assertEqual(answer.status_code, 201, answer.content)
        return ProdRequest.objects.get(pk=answer.json()['id'])

    def refused(self, form, **changes):
        answer = self.compose(form, **changes)
        self.assertEqual(answer.status_code, 400, answer.content)
        self.assertFalse(ProdRequest.objects.exists())
        return answer.json()['detail']

    def revise(self, row, form, **changes):
        return self.client.post(f'/pcs/api/requests/{row.pk}/revise/', json.dumps({**form, **changes}),
                                content_type='application/json')

    def listed(self, row):
        page = self.client.get(reverse('pcs:pcs_requests_list'))
        return next(r for r in page.context['requests'] if r['pk'] == row.pk)

    # What a request must give

    def test_a_generator_request_gives_everything_whoever_asks(self):
        for groups in ({'pwgs': ['Inclusive'], 'dscs': []}, {'pwgs': [], 'dscs': ['Tracking']}):
            for field, words in (('process', 'the physics process'), ('generator', 'the generator'),
                                 ('generator_version', 'the generator version'), ('simu_path', 'the input files'),
                                 ('repository', 'the configuration repository'),
                                 ('repository_ref', 'the tag or commit')):
                with self.subTest(field=field, **groups):
                    detail = self.refused(GENERATOR, **groups, **{field: '', 'description': 'more of the same'})
                    self.assertIn(words, detail)

    def test_single_particles_need_no_generator_whoever_asks(self):
        for groups in ({'pwgs': ['Inclusive'], 'dscs': []}, {'pwgs': [], 'dscs': ['Tracking']}):
            with self.subTest(**groups):
                self.assertEqual(self.made(SINGLE, **groups).data['simulation'], 'single')

    def test_single_particles_give_particle_energy_and_angle(self):
        for field, words in (('particle', 'the particle'), ('gun_energy', 'the energy'), ('sample', 'the angle')):
            with self.subTest(field=field):
                self.assertIn(words, self.refused(SINGLE, **{field: ''}))

    def test_a_request_names_a_group_the_form_offers(self):
        self.assertIn('a PWG or DSC', self.refused(GENERATOR, pwgs=[]))
        self.assertIn('contact the Production WG (epic-prod-ops@lists.bnl.gov)', self.refused(GENERATOR, pwgs=['My group']))
        self.assertIn('contact the Production WG', self.refused(SINGLE, dscs=['Silicon Vertex Tracker']))
        self.assertIn('must be a list', self.refused(SINGLE, dscs='Tracking'))

    def test_a_release_link_gives_the_repository_and_the_tag(self):
        for text, read in (
                ('https://github.com/eic/DDVCSdataset/releases/tag/EpIC1.1.6-1.0', ('https://github.com/eic/DDVCSdataset', 'EpIC1.1.6-1.0')),
                ('https://gitlab.com/eic/mceg/PYTHIA-RAD-CORR/-/tree/1.2.0', ('https://gitlab.com/eic/mceg/PYTHIA-RAD-CORR', '1.2.0')),
                ('https://github.com/eic/DDVCSdataset', ('', '')), ('pythia8', ('', '')), ('', ('', '')), (None, ('', ''))):
            self.assertEqual(request_form.read_release(text), read)

    def test_what_cannot_be_read_is_refused_with_what_to_write(self):
        self.assertIn('fixed values', self.refused(SINGLE, gun_energy='1 to 20 GeV'))
        self.assertIn('0 to 180', self.refused(SINGLE, sample='50 to 3 deg'))
        self.assertIn('1e6', self.refused(GENERATOR, nevents='ten million'))

    # How it is recorded

    def test_events_are_recorded_as_written(self):
        for text, events in (('1e6', 1_000_000), ('10k', 10_000), ('1.5 million', 1_500_000), ('', None), (2000, 2000)):
            with self.subTest(text=text):
                self.assertEqual(self.made(GENERATOR, nevents=text).nevents, events)

    def test_single_particles_are_one_sample_for_each_combination(self):
        row = self.made(SINGLE, generator='left over', simu_path='left over', beam='10x100')
        self.assertEqual(row.data['filters'], {
            'process': 'SINGLE', 'particle': 'pi+, pi-', 'gun_energy': '1GeV, 5GeV, 10GeV',
            'sample': '3to50deg, eta-1.7', 'beam': '', 'species': '', 'q2': '', 'generator': ''})
        self.assertEqual((row.nevents, row.data['samples'], services.request_samples(row)), (500_000, 12, 12))
        self.assertEqual(self.listed(row)['events_total'], 12 * 500_000)
        self.assertEqual((row.gen_config, row.simu_path), ('', ''))
        self.assertEqual(row.data['dscs'], ['Calorimetry', 'Tracking'])
        self.assertEqual(row.requestor, 'Calorimetry; Tracking')

    def test_a_group_keeps_its_stored_name(self):
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        self.assertIn(f'value="{JETS}"', page)
        self.assertIn(f'<span>{JETS} (JETS_HF)</span>', page)
        self.assertIn('Electroweak (EW_BSM)</span>', page)
        self.assertEqual(self.made(GENERATOR, pwgs=[JETS]).data['pwgs'], [JETS])

    # The page

    def ticked(self, page, kind):
        boxes = re.findall(rf'data-rc-{kind} value="([^"]*)"( checked)?', page)
        return [name for name, on in boxes], [name for name, on in boxes if on]

    def test_the_page_offers_the_groups_and_remembers_the_last_ones(self):
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        self.assertEqual(self.ticked(page, 'dsc'), ([
            'Particle Identification', 'Calorimetry', 'Tracking', 'Far-Forward', 'Far-Backward'], []))
        self.assertIn('contact the Production WG at <a href="mailto:epic-prod-ops@lists.bnl.gov">', page)
        self.made(SINGLE, pwgs=['Inclusive'])
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        self.assertEqual(self.ticked(page, 'dsc')[1], ['Calorimetry', 'Tracking'])
        self.assertEqual(self.ticked(page, 'pwg')[1], ['Inclusive'])

    def test_a_remembered_group_that_is_no_choice_is_left_out(self):
        UserPreference.set_pref('tester', 'composer_pwgs', ['My group'])
        UserPreference.set_pref('tester', 'composer_dsc', 'Silicon Vertex Tracker')
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        self.assertNotIn('My group', page)
        self.assertNotIn('Silicon Vertex Tracker', page)

    def test_a_visitor_reads_the_form_and_cannot_submit(self):
        self.client.logout()
        page = self.client.get(reverse('pcs:pcs_request_composer'))
        self.assertContains(page, 'Browsing as a visitor')
        self.assertNotContains(page, 'id="rc-submit"')

    # Revising, and the request list

    def test_a_revision_saves_what_it_holds_and_the_list_shows_what_is_missing(self):
        row = self.made(GENERATOR)
        self.assertEqual(self.listed(row)['missing'], [])
        self.assertEqual(self.revise(row, GENERATOR, repository='', pwgs=[]).status_code, 200)
        self.assertEqual(self.listed(row)['missing'], ['a PWG or DSC', 'the configuration repository'])
        self.assertContains(self.client.get(reverse('pcs:pcs_requests_list')),
                            'Requester to add:</span> a PWG or DSC, the configuration repository')
        self.assertEqual(self.revise(row, SINGLE, gun_energy='any').status_code, 400)
        self.assertEqual(self.revise(row, SINGLE).status_code, 200)
        shown = self.listed(row)
        self.assertEqual(shown['missing'], [])
        self.assertEqual(shown['groups'], ['Calorimetry', 'Tracking'])
        self.assertIn('pi+, pi- · 1GeV, 5GeV, 10GeV', shown['physics'])

    def old_request(self, **data):
        """As the form recorded it before it asked the kind of simulation."""
        return ProdRequest.objects.create(
            requestor='Silicon Vertex Tracker', created_by='tester', source_row='composer:old', gen_config='pythia8',
            data={'composer': True, 'filters': {'process': 'DIS', 'generator': 'pythia8'}, 'contact_name': 'A. Tester',
                  'contact_email': 'tester@example.org', **data})

    def test_an_older_request_is_held_to_the_rule_it_was_made_under(self):
        self.assertEqual(services.request_missing(self.old_request(dsc='Silicon Vertex Tracker')), [])
        row = self.old_request(pwgs=['Inclusive'], repository='https://example.org/cards', repository_ref='v1')
        self.assertEqual(services.request_missing(row), ['the generator version', 'the input files'])

    def test_an_older_request_keeps_its_group_when_revised(self):
        row = self.old_request(dsc='Silicon Vertex Tracker')
        page = self.client.get(reverse('pcs:pcs_request_composer') + f'?revise={row.pk}').content.decode()
        self.assertEqual(self.ticked(page, 'dsc')[1], ['Silicon Vertex Tracker'])
        answer = self.revise(row, GENERATOR, pwgs=[], dscs=['Silicon Vertex Tracker', 'Tracking'])
        self.assertEqual(answer.status_code, 200, answer.content)
        row.refresh_from_db()
        self.assertEqual(services.request_dscs(row), ['Silicon Vertex Tracker', 'Tracking'])

    def test_an_older_request_saved_as_it_is_does_not_change(self):
        row = self.old_request(dsc='Silicon Vertex Tracker', background_request={'mode': 'none'})
        ProdRequest.objects.filter(pk=row.pk).update(description='more')
        row.refresh_from_db()
        filters = {'process': 'DIS', 'beam': '', 'species': '', 'q2': '', 'generator': 'pythia8', 'sample': ''}
        ProdRequest.objects.filter(pk=row.pk).update(data={**row.data, 'filters': filters})
        answer = self.revise(row, CONTACT, simulation='generator', dscs=['Silicon Vertex Tracker'], process='DIS',
                             generator='pythia8', description='more')
        self.assertEqual(answer.json()['changed'], [])
        row.refresh_from_db()
        self.assertNotIn('simulation', row.data)
        self.assertEqual(services.request_missing(row), [])

    def test_opposite_charges_are_not_the_same_physics(self):
        one = self.made(SINGLE, particle='pi+, K+')
        self.made(SINGLE, particle='pi-, K+')
        same = self.made(SINGLE, particle='K+, pi+', gun_energy='10, 5, 1 GeV')
        self.assertEqual(self.listed(one)['duplicates'], [same.pk])

    # Requests based on, or bound to, an existing sample

    def gun(self, sample='3to50deg', particle='pi+', energy='1GeV', **metadata):
        category, _ = PhysicsCategory.objects.get_or_create(digit=1, defaults={'name': 'Single particle', 'created_by': 'o'})
        evgen, _ = EvgenTag.objects.get_or_create(tag_number=900, defaults={
            'created_by': 'o', 'parameters': {'generator': 'particle_gun'}})
        number = 1900 + PhysicsTag.objects.count()
        tag = PhysicsTag.objects.create(tag_number=number, category=category, created_by='o', parameters={
            'process': 'SINGLE', 'particle': particle, 'gun_energy': energy})
        row = Dataset(detector_version='26.07.1', detector_config='epic', physics_tag=tag, evgen_tag=evgen,
                      sample_name=sample, created_by='o', metadata=metadata, **self.reconstruction())
        row.physics_config = PhysicsConfig.objects.create(
            label=f'pc{number}', config_key=config_name(physics_config_key(row)), physics_tag=tag, sample_name=sample,
            evgen_display='particle_gun', created_by='o')
        row.save()
        return row

    def reconstruction(self):
        from pcs.models import RecoTag, SimuTag
        return {'simu_tag': SimuTag.objects.get_or_create(tag_number=900, defaults={'created_by': 'o'})[0],
                'reco_tag': RecoTag.objects.get_or_create(tag_number=900, defaults={'created_by': 'o'})[0]}

    def test_a_request_based_on_a_sample_gives_everything_too(self):
        anchor = self.gun().composed_name
        for field in ('simu_path', 'repository', 'repository_ref', 'generator_version', 'process'):
            with self.subTest(field=field):
                self.refused(GENERATOR, pc_anchor=anchor, description='more', **{field: ''})
        self.assertIn('that one sample', self.refused(SINGLE, pc_anchor=anchor))

    def test_a_bound_request_asks_its_sample_for_the_events_of_one(self):
        row, gun = self.made(SINGLE), self.gun()
        services.prod_request_anchor_set(row.pk, gun.physics_config.label, changed_by='o')
        self.assertEqual(services._sample_event_target(gun)[0], 500_000)
        # And it is still revised as it stands.
        answer = self.revise(row, SINGLE, pc_anchor=gun.composed_name, description='for the TDR')
        self.assertEqual(answer.json().get('changed'), ['description'], answer.content)

    def test_what_a_request_cannot_be_based_on_is_not_offered(self):
        real = self.gun()
        self.gun('3to50deg.gES1', production_sample={'gun_sample': '3to50deg'})
        self.gun('etaScan', particle='e-')
        self.assertEqual([c['anchor'] for c in views._build_composer_configs()['configs']], [real.composed_name])

    def test_an_older_gun_request_opens_as_single_particles(self):
        row = self.old_request(dsc='Silicon Vertex Tracker', physics_config_anchor=self.gun().composed_name)
        ProdRequest.objects.filter(pk=row.pk).update(data={**row.data, 'filters': {'process': 'SINGLE', 'sample': '3to50deg'}})
        page = self.client.get(reverse('pcs:pcs_request_composer') + f'?revise={row.pk}&refresh=1')
        opened = page.context['revise']
        self.assertEqual((opened['simulation'], opened['filters']['particle'], opened['filters']['gun_energy']),
                         ('single', 'pi+', '1GeV'))

    # Saving twice, and who may

    def test_a_grid_saved_as_it_opens_does_not_change(self):
        row = self.made(SINGLE)
        opened = self.client.get(reverse('pcs:pcs_request_composer') + f'?revise={row.pk}').context['revise']
        f = opened['filters']
        answer = self.revise(row, SINGLE, nevents=str(opened['nevents']), particle=f['particle'],
                             gun_energy=f['gun_energy'], sample=f['sample'])
        self.assertEqual(answer.json()['changed'], [])
        # A caller that leaves the kind out leaves it as it is.
        self.assertEqual(self.revise(row, SINGLE, simulation=None).json()['changed'], [])

    def test_only_its_submitter_revises_a_request_and_nobody_unknown_sends_one(self):
        row = self.made(GENERATOR)
        self.client.force_login(get_user_model().objects.create_user('another'))
        self.assertEqual(self.revise(row, GENERATOR, nevents='1').status_code, 403)
        self.client.logout()
        self.assertIn(self.revise(row, GENERATOR, nevents='1').status_code, (401, 403))
        self.assertIn(self.compose(GENERATOR).status_code, (401, 403))
        self.assertEqual(ProdRequest.objects.get().nevents, 1_500_000)

    def test_a_visitor_is_not_shown_the_contact(self):
        address = reverse('pcs:pcs_request_composer') + f'?revise={self.made(GENERATOR).pk}'
        self.assertContains(self.client.get(address), 'tester@example.org')
        self.client.logout()
        self.assertNotContains(self.client.get(address), 'tester@example.org')

    def test_the_next_form_has_the_last_requests_groups_only(self):
        self.made(GENERATOR)
        self.made(SINGLE)
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        self.assertEqual((self.ticked(page, 'pwg')[1], self.ticked(page, 'dsc')[1]), ([], ['Calorimetry', 'Tracking']))

    # What an API caller can get wrong

    def test_input_files_that_do_not_fit_are_refused_in_words(self):
        self.assertEqual(self.made(GENERATOR, simu_path='x' * 500).simu_path, 'x' * 500)
        answer = self.compose(GENERATOR, simu_path='x' * 501)
        self.assertEqual((answer.status_code, '500 characters' in answer.json()['detail']), (400, True))

    def test_values_of_another_type_are_refused_or_read(self):
        self.assertEqual(self.made(GENERATOR, generator_version=8.316).data['generator_version'], '8.316')
        for bad in ({'process': ['DIS']}, {'simulation': True}, {'repository': {}}, {'nevents': [1]}):
            with self.subTest(**bad):
                self.assertEqual(self.compose(GENERATOR, **bad).status_code, 400)
        for body in ('[]', 'null', '"DIS"'):
            with self.subTest(body=body):
                self.assertEqual(self.client.post('/pcs/api/prod-requests/compose/', body,
                                                  content_type='application/json').status_code, 400)

    # What the list says

    def test_the_list_shows_what_a_coordinator_reads(self):
        self.made(SINGLE, pwgs=[JETS], intended_use='early science paper')
        page = self.client.get(reverse('pcs:pcs_requests_list')).content.decode()
        for text in ('<dt>Intended use</dt><dd>early science paper</dd>', '6,000,000', '12 samples of 500,000',
                     ' · JETS_HF, Calorimetry, Tracking', 'Jets and Heavy Flavour (JETS_HF)'):
            with self.subTest(text=text):
                self.assertIn(text, page)

    def test_the_sheets_tracking_requests_are_the_tracking_groups(self):
        sheet = ProdRequest.objects.create(requestor='TRACKING', source_row='26.07:12', created_by='o')
        self.assertEqual(self.listed(sheet)['groups'], ['Tracking'])

    def test_requested_events_counts_the_whole_request_and_names_it(self):
        from swf_epicprod.request_events import gather
        self.made(SINGLE)
        row = next(r for r in gather() if r.get('events'))
        self.assertEqual((row['events'], row['what'].startswith('SINGLE pi+, pi-')), (6_000_000, True))
