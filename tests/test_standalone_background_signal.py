"""A standalone background sample (synchrotron radiation, beam gas) is a
signal sample of the Background physics category: the path reader gives
it a physics identity of its own, and no process is carried as the
signal-free p6001 tag plus a k tag."""
from django.test import SimpleTestCase

from pcs import services
from pcs.physics_match import (K_TAG_PROCESSES, derive_evgen, derive_physics,
                               release_repository_evgen)
from pcs.schemas import TAG_SCHEMAS

ROOT = 'EVGEN/BACKGROUNDS/SYNRAD/dataprod_rel_1.0.0'
BEAMGAS = 'EVGEN/BACKGROUNDS/BEAMGAS'


class StandaloneBackgroundSignalTests(SimpleTestCase):
    def test_synrad_maps_to_the_background_category(self):
        self.assertEqual(services._PROCESS_CATEGORY['SYNRAD'], 6)

    def test_synrad_is_not_a_k_tag_process(self):
        self.assertNotIn('SYNRAD', K_TAG_PROCESSES)

    def test_beam_energies_come_from_the_path(self):
        self.assertEqual(
            derive_physics(f'{ROOT}/18x275', beam=''),
            {'process': 'SYNRAD', 'beam_energy_electron': '18',
             'beam_energy_hadron': '275'})

    def test_given_beam_is_kept(self):
        derived = derive_physics(f'{ROOT}/10x275', beam='10x275')
        self.assertEqual((derived['beam_energy_electron'],
                          derived['beam_energy_hadron']), ('10', '275'))
        self.assertNotIn('coating', derived)

    def test_coating_is_part_of_the_identity(self):
        plain = derive_physics(f'{ROOT}/10x275', beam='10x275')
        coated = derive_physics(f'{ROOT}/10x275/GoldCoating/10um', beam='10x275')
        self.assertEqual(coated['coating'], 'GoldCoating/10um')
        self.assertIn('coating', services._PHYSICS_MATCH_FIELDS)
        self.assertNotEqual(services._physics_key(plain),
                            services._physics_key(coated))

    def test_past_output_path_derives_the_same_identity(self):
        self.assertEqual(
            derive_physics('BACKGROUNDS/SYNRAD/dataprod_rel_1.0.0/18x275', beam='18x275'),
            derive_physics(f'{ROOT}/18x275', beam=''))

    def test_beamgas_maps_to_the_background_category(self):
        self.assertEqual(services._PROCESS_CATEGORY['BEAMGAS'], 6)
        self.assertNotIn('BEAMGAS', K_TAG_PROCESSES)

    def test_beamgas_identity_from_a_mechanism_path(self):
        self.assertEqual(
            derive_physics(f'{BEAMGAS}/electron/brems/EIC_ESR_Xsuite/dataprod_rel_1.0.1/'
                           '10x275/10000Ahr/MachineRuntime50s', beam='10x275'),
            {'process': 'BEAMGAS', 'beam_energy_electron': '10',
             'beam_energy_hadron': '275', 'bg_source': 'electron',
             'bg_mechanism': 'brems', 'vacuum': '10000Ahr',
             'machine_runtime': 'MachineRuntime50s'})

    def test_beamgas_generator_segment_is_not_a_mechanism(self):
        electron = derive_physics(f'{BEAMGAS}/electron/GETaLM1.0.0-1.0/10GeV', beam='')
        self.assertEqual(electron, {
            'process': 'BEAMGAS', 'beam_energy_electron': '10',
            'beam_energy_hadron': 'N/A', 'bg_source': 'electron', 'bg_mechanism': ''})
        proton = derive_physics(f'{BEAMGAS}/proton/pythia8.306-1.0/275GeV', beam='')
        self.assertEqual((proton['beam_energy_electron'], proton['beam_energy_hadron'],
                          proton['bg_source'], proton['bg_mechanism']),
                         ('N/A', '275', 'proton', ''))

    def test_beamgas_samples_are_distinct_tags(self):
        root = f'{BEAMGAS}/electron'
        tail = 'EIC_ESR_Xsuite/dataprod_rel_1.0.1/18x275/10000Ahr/MachineRuntime50s'
        keys = {services._physics_key(derive_physics(p, beam=''))
                for p in (f'{root}/brems/{tail}', f'{root}/coulomb/{tail}',
                          f'{root}/touschek/{tail}',
                          f'{root}/brems/EIC_ESR_Xsuite/dataprod_rel_1.0.0/18x275/'
                          '10000Ahr/MachineRuntime10ms',
                          f'{root}/GETaLM1.0.0-1.1/18GeV',
                          f'{BEAMGAS}/proton/pythia8.306-1.0/275GeV',
                          f'{BEAMGAS}/proton/pythia8.306-1.0/100GeV')}
        self.assertEqual(len(keys), 7)

    def test_a_record_takes_only_the_dataset_of_its_coating(self):
        from types import SimpleNamespace as NS
        plain = NS(physics_tag=NS(parameters={'process': 'SYNRAD'}))
        coated = NS(physics_tag=NS(parameters={
            'process': 'SYNRAD', 'coating': 'GoldCoating/10um'}))
        tail = 'BACKGROUNDS/SYNRAD/dataprod_rel_1.0.0/10x275'
        self.assertTrue(services._coating_admits(plain, tail))
        self.assertFalse(services._coating_admits(plain, f'{tail}/GoldCoating/10um'))
        self.assertTrue(services._coating_admits(coated, f'{tail}/GoldCoating/10um'))
        self.assertFalse(services._coating_admits(coated, tail))
        self.assertTrue(services._coating_admits(
            NS(physics_tag=None), 'DIS/NC/10x275/minQ2=1'))

    def test_coating_is_read_from_the_sweep_lower_cased_tail(self):
        from types import SimpleNamespace as NS
        plain = NS(physics_tag=NS(parameters={'process': 'SYNRAD'}))
        coated = NS(physics_tag=NS(parameters={
            'process': 'SYNRAD', 'coating': 'GoldCoating/10um'}))
        did = 'epic:/EVGEN/BACKGROUNDS/SYNRAD/dataprod_rel_1.0.0/10x275'
        tail = services._evgen_did_tail(did)
        coated_tail = services._evgen_did_tail(f'{did}/GoldCoating/10um')
        self.assertEqual(coated_tail, coated_tail.lower())
        self.assertTrue(services._coating_admits(plain, tail))
        self.assertFalse(services._coating_admits(plain, coated_tail))
        self.assertTrue(services._coating_admits(coated, coated_tail))
        self.assertFalse(services._coating_admits(coated, tail))

    def test_path_reader_takes_the_coating_in_its_own_case_only(self):
        off_case = derive_physics(f'{ROOT}/10x275/goldcoating/10um')
        self.assertNotIn('coating', off_case)
        from pcs.physics_match import _coating
        segs = ['goldcoating', '10um']
        self.assertEqual(_coating(segs), '')
        self.assertEqual(_coating(segs, any_case=True), 'goldcoating/10um')

    def test_thickness_is_read_in_its_own_case_by_the_path_reader(self):
        from pcs.physics_match import _coating
        segs = ['GoldCoating', '10UM']
        self.assertEqual(_coating(segs), 'GoldCoating')
        self.assertEqual(_coating(segs, any_case=True), 'GoldCoating/10UM')
        self.assertEqual(derive_physics(f'{ROOT}/10x275/GoldCoating/10UM')['coating'],
                         'GoldCoating')

    def test_candidates_offer_a_single_beam_task_its_datasets(self):
        """The pre-filter in task_evgen_candidates alone decides here: the
        derivation and the edition comparison accept every dataset."""
        from types import SimpleNamespace as NS
        from unittest import mock
        from pcs import registered_samples as rs
        proton = 'epic:/EVGEN/BACKGROUNDS/BEAMGAS/proton/pythia8.306-1.0'
        inventory = [{'did': d, 'events': 1} for d in (
            f'{proton}/275GeV', f'{proton}/275GeV/combined', f'{proton}/100GeV',
            'epic:/EVGEN/BACKGROUNDS/BEAMGAS/electron/GETaLM1.0.0-1.0/10GeV',
            f'epic:/{ROOT}/10x275')]

        def offered(path):
            task = NS(dataset=NS(physics_tag=NS(parameters=derive_physics(path))))
            with mock.patch.object(rs, '_matched_dids', return_value=set()), \
                    mock.patch.object(rs, '_inventory_records', return_value=inventory), \
                    mock.patch.object(rs, 'derive_registered_sample',
                                      return_value=({}, '')), \
                    mock.patch.object(rs, '_fits_edition', return_value=''), \
                    mock.patch.object(services, '_rucio_evgen_entry', return_value={}):
                return [c['did'] for c in rs.task_evgen_candidates(task)]

        self.assertEqual(offered(f'{BEAMGAS}/proton/pythia8.306-1.0/275GeV'),
                         [f'{proton}/275GeV', f'{proton}/275GeV/combined'])
        self.assertEqual(offered(f'{BEAMGAS}/electron/GETaLM1.0.0-1.0/10GeV'),
                         ['epic:/EVGEN/BACKGROUNDS/BEAMGAS/electron/GETaLM1.0.0-1.0/10GeV'])
        self.assertEqual(offered(f'{ROOT}/10x275'), [f'epic:/{ROOT}/10x275'])
        self.assertEqual(len(offered('EVGEN/SINGLE/e-/10GeV/130to177deg')), 5)

    def test_candidate_pre_filter_names_the_beam_as_the_path_does(self):
        from pcs.registered_samples import _beam_path_token
        for path, token in (
                (f'{BEAMGAS}/proton/pythia8.306-1.0/275GeV', '275GeV'),
                (f'{BEAMGAS}/electron/GETaLM1.0.0-1.0/10GeV', '10GeV'),
                (f'{ROOT}/10x275', '10x275'),
                ('EVGEN/SINGLE/e-/10GeV/130to177deg', '')):
            derived = derive_physics(path)
            self.assertEqual(_beam_path_token(derived), token)
            if token:
                self.assertIn(token, path.split('/'))

    def test_registered_synrad_release_path_names_its_generator(self):
        want = {'generator': 'EIC_SR_Geant4', 'generator_version': 'dataprod_rel_1.0.0'}
        for tail in ('10x275', '18x275', '10x275/GoldCoating/10um'):
            self.assertEqual(release_repository_evgen(f'{ROOT}/{tail}'), want)
        for path in (ROOT[len('EVGEN/'):] + '/10x275',
                     'EVGEN/BACKGROUNDS/SYNRAD/10x275',
                     'EVGEN/BACKGROUNDS/SYNRAD/dataprod_release_notes/10x275',
                     f'{BEAMGAS}/electron/brems/EIC_ESR_Xsuite/dataprod_rel_1.0.1/10x275',
                     'EVGEN/DIS/NC/10x275/minQ2=1', ''):
            self.assertIsNone(release_repository_evgen(path))

    def test_registered_sample_takes_the_release_generator(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        from pcs import registered_samples as rs
        from pcs.models import PhysicsConfig
        tag = NS(tag_label='p6521')
        no_config = mock.Mock()
        no_config.filter.return_value.first.return_value = None
        with mock.patch.object(services, 'find_or_create_physics_tag',
                               return_value=(tag, False)), \
                mock.patch.object(PhysicsConfig, 'objects', no_config):
            identity, reason = rs.derive_registered_sample(
                f'epic:/{ROOT}/10x275/GoldCoating/10um')
        self.assertEqual(reason, '')
        self.assertEqual(identity['evgen'], {
            'generator': 'EIC_SR_Geant4', 'generator_version': 'dataprod_rel_1.0.0'})
        self.assertEqual(identity['physics']['coating'], 'GoldCoating/10um')
        self.assertEqual(identity['physics_tag'], 'p6521')

    def test_catalogue_records_keep_the_generator_of_their_tag(self):
        """The general path reader names no generator for a SYNRAD path, so
        a record there is identified by its tag as before."""
        from types import SimpleNamespace as NS
        from pcs.physics_config import evgen_identity
        self.assertIsNone(derive_evgen(f'{ROOT}/10x275'))
        tail = ROOT[len('EVGEN/'):]
        record = NS(evgen_tag=NS(parameters={'generator': 'unrecorded',
                                             'generator_version': 'unrecorded'}),
                    evgen_tag_id=1, metadata={'source': {
                        'location': f'epic:/RECO/26.07.1/epic_craterlake/{tail}/10x275'}})
        self.assertEqual(evgen_identity(record),
                         (('unrecorded', 'unrecorded', '', ''), 'tag'))

    def test_tag_form_offers_synrad_and_the_coating(self):
        schema = TAG_SCHEMAS['p']
        self.assertIn('SYNRAD', schema['choices']['process'])
        self.assertIn('coating', schema['optional'])
