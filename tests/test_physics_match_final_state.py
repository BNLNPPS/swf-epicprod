"""The path reader's final-state axis: a task name spells the sign of a
charged pion, a path writes it, and both are one physics.

Pure: derive_physics over path strings, no database.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from pcs.physics_match import derive_physics, taskname_remainder_path  # noqa: E402

PATH = 'EXCLUSIVE/DEMP/DEMPgen-1.2.5/9x275/q2_3_10/%s'


def test_spelled_sign_reads_as_the_sign():
    for word, sign in (('pi_plus', 'pi+'), ('pi_minus', 'pi-')):
        named = derive_physics(taskname_remainder_path((PATH % word).replace('/', '.')))
        assert named == derive_physics(PATH % sign)
        assert named == {'process': 'DEMP', 'final_state': sign, 'q2_range': 'q2_3_10',
                         'beam_energy_electron': '9', 'beam_energy_hadron': '275'}


def test_single_particle_names_are_read_as_written():
    assert derive_physics('SINGLE/pi_plus/100MeV/3to50deg')['particle'] == 'pi_plus'
