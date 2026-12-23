"""What the request form reads and requires (``pcs/request_form.py``)."""

import pytest

from pcs import request_form as form


@pytest.mark.parametrize('text, events', [
    ('10M', 10_000_000), ('1e6', 1_000_000), ('1.5 million', 1_500_000), ('1B', 10 ** 9),
    ('10k', 10_000), ('500,000', 500_000), ('500 000 events', 500_000), ('2.5e6', 2_500_000),
    ('1.1e6', 1_100_000), ('0.3M', 300_000), ('1.0', 1), (2000, 2000), ('', None), (None, None)])
def test_events_are_read_as_people_write_them(text, events):
    assert form.read_events(text) == events


@pytest.mark.parametrize('text', ['ten million', '1.2', '0', 0, -5, '-5', '1e13', '5,00', '1.0005k', True])
def test_what_is_no_number_of_events_is_refused(text):
    with pytest.raises(ValueError):
        form.read_events(text)


@pytest.mark.parametrize('text, energies', [
    ('500MeV', ['500MeV']), ('1, 5, 10 GeV', ['1GeV', '5GeV', '10GeV']),
    ('500 mev, 1 GeV', ['500MeV', '1GeV']), ('1 GeV, 5', ['1GeV', '5GeV']),
    ('100, 500 MeV, 1, 2 GeV', ['100MeV', '500MeV', '1GeV', '2GeV']),
    ('1.50 GeV, 1.5GeV', ['1.5GeV']), ('1 and 5 GeV', ['1GeV', '5GeV']), ('', [])])
def test_energies(text, energies):
    assert form.read_energies(text) == energies


@pytest.mark.parametrize('text, particles', [
    ('pi+, pi-', ['pi+', 'pi-']), ('pi+ and pi-', ['pi+', 'pi-']), ('pi+, e-, and gamma', ['pi+', 'e-', 'gamma']),
    ('anti_proton; K0L or pi+', ['anti_proton', 'K0L', 'pi+']), ('pi+, pi+', ['pi+']), ('', [])])
def test_particles(text, particles):
    assert form.read_particles(text) == particles


@pytest.mark.parametrize('text', ['pi +', '+', '12', '1 GeV', 'neutral pion', 'pi/', 'e- gamma'])
def test_what_is_no_particle_is_refused(text):
    with pytest.raises(ValueError):
        form.read_particles(text)


@pytest.mark.parametrize('text', ['1 to 20 GeV', '1-20GeV', '5', '0 GeV', 'high'])
def test_an_energy_a_gun_cannot_run_is_refused(text):
    with pytest.raises(ValueError):
        form.read_energies(text)


@pytest.mark.parametrize('text, angles', [
    ('3to50deg', ['3to50deg']), ('3 to 50 deg', ['3to50deg']), ('3-50', ['3to50deg']),
    ('130\u00b0 to 177\u00b0', ['130to177deg']), ('eta-1.7', ['eta-1.7']), ('eta = 0', ['eta0.0']),
    ('eta -0', ['eta0.0']), ('\u03b7 \u22121.4, 3 \u2013 50 degrees', ['eta-1.4', '3to50deg']),
    ('eta -1.0, 0.0, 1', ['eta-1.0', 'eta0.0', 'eta1.0']), ('', [])])
def test_angles(text, angles):
    assert form.read_angles(text) == angles


@pytest.mark.parametrize('text', ['50 to 3', '3 to 3', '1 to 190', 'eta 1.75', 'forward', '45', '0.0, eta 1', 'eta 1, 3 to 50, 2'])
def test_an_angle_a_gun_cannot_run_is_refused(text):
    with pytest.raises(ValueError):
        form.read_angles(text)


def test_what_is_read_is_what_a_gun_takes():
    commands = pytest.importorskip('pcs.commands')
    for energy in form.read_energies('0.5, 1, 20 GeV, 100MeV'):
        assert commands.GUN_ENERGY_RE.fullmatch(energy)
    for angle in form.read_angles('3 to 50, 0.5-1.5 deg'):
        assert commands.GUN_ANGLE_RE.fullmatch(angle)
    for eta in form.read_angles('eta 1, eta -3.5'):
        assert commands.GUN_ETA_RE.fullmatch(eta)
    for particle in form.read_particles('pi+, e-, gamma'):
        assert commands.GUN_PARTICLE_RE.fullmatch(particle)


def test_a_long_run_of_spaces_is_read_at_once():
    for read in (form.read_events, form.read_particles, form.read_energies, form.read_angles):
        with pytest.raises(ValueError):
            read('eta' + ' ' * 100_000 + '1x')


def test_the_same_samples_in_another_order_or_unit():
    def key(particle, energy, angle='3to50deg'):
        return form.same_samples({'particle': particle, 'gun_energy': energy, 'sample': angle})
    assert key('pi+, pi-', '1GeV, 5GeV') == key('pi-, pi+', '5GeV, 1000MeV')
    assert key('pi+', '1GeV') != key('pi-', '1GeV')
    assert key('pi+', '1GeV') != key('pi+', '1GeV', 'eta-1.7')


def test_what_is_missing_follows_the_kind_of_simulation():
    assert form.missing(form.SINGLE, {}, []) == [
        'a PWG or DSC', 'the particle', 'the energy', 'the angle range or eta']
    assert form.missing(form.GENERATOR, {'process': 'DIS', 'generator': 'pythia8'}, ['Tracking']) == [
        'the generator version', 'the input files', 'the configuration repository',
        'the tag or commit of the configuration repository']
