"""A standalone synchrotron-radiation sample is a signal sample of the
Background physics category: the path reader gives it a physics identity
of its own (beam energies and beam-pipe coating), and it is not one of
the processes carried as the signal-free p6001 tag plus a k tag."""
from django.test import SimpleTestCase

from pcs import services
from pcs.physics_match import K_TAG_PROCESSES, derive_physics
from pcs.schemas import TAG_SCHEMAS

ROOT = 'EVGEN/BACKGROUNDS/SYNRAD/dataprod_rel_1.0.0'


class SynradSignalCategoryTests(SimpleTestCase):
    def test_synrad_maps_to_the_background_category(self):
        self.assertEqual(services._PROCESS_CATEGORY['SYNRAD'], 6)

    def test_synrad_is_not_a_k_tag_process(self):
        self.assertNotIn('SYNRAD', K_TAG_PROCESSES)
        self.assertIn('BEAMGAS', K_TAG_PROCESSES)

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

    def test_beamgas_is_unchanged(self):
        derived = derive_physics(
            'EVGEN/BACKGROUNDS/BEAMGAS/electron/brems/EIC_ESR_Xsuite/'
            'dataprod_rel_1.0.1/10x275/10000Ahr/MachineRuntime50s', beam='10x275')
        self.assertEqual(derived['process'], 'BEAMGAS')
        self.assertIn(derived['process'], K_TAG_PROCESSES)
        self.assertNotIn('coating', derived)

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

    def test_tag_form_offers_synrad_and_the_coating(self):
        schema = TAG_SCHEMAS['p']
        self.assertIn('SYNRAD', schema['choices']['process'])
        self.assertIn('coating', schema['optional'])
