"""An Event Service unit's random numbers are the campaign's: seed 1 for
the whole file, npsim's own event seeder on (payload es/resident_unit.py,
es/resident_sim.py), and a unit's events may be any ranges of the file
(es/es_harness.py, es_closeout.py).

Plain unittest over the payload files; no container.
"""
import os
import sys
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'swf_epicprod', 'payload', 'es'))

import es_harness as h  # noqa: E402
import resident_sim  # noqa: E402
import resident_unit  # noqa: E402
from swf_epicprod import es_closeout  # noqa: E402

EVGEN = ['--runType', 'batch', '--random.seed', '1', '--random.enableEventSeed',
         '--numberOfEvents', '10', '--skipNEvents', '20', '--outputFile', '/tmp/a.root',
         '--hepmc3.useHepMC3', 'true', '--inputFiles', '/tmp/source.hepmc3.tree.root']


GUN = ['--runType', 'run', '--enableGun', '--random.seed', '275148410', '--random.enableEventSeed',
       '--numberOfEvents', '20', '--meta.eventNumberOffset', '40', '--outputFile', '/tmp/g.root']


def changed(args, flag, value):
    args = list(args)
    args[args.index(flag) + 1] = value
    return args


class SeedOfAUnit(unittest.TestCase):
    def test_every_unit_of_a_file_has_the_seed_of_a_job_over_the_file(self):
        for chunk, skip in (('0000', 0), ('0123', 12340)):
            self.assertEqual(resident_unit.seed_chunk(chunk, skip, 100, {}), '0')
            self.assertEqual(resident_unit.seed_chunk(
                chunk, skip, 100, {'EPICPROD_SWITCH_ES_INPUT_OFFSET': '5000'}), '0')

    def test_a_second_run_is_a_job_of_its_own_chunk(self):
        self.assertEqual(resident_unit.seed_chunk('0123', 12340, 100, {}, fresh=True), '0123')
        self.assertEqual(resident_unit.seed_chunk(
            '0123', 17340, 100, {'EPICPROD_SWITCH_ES_INPUT_OFFSET': '5000'}, fresh=True), '0173')

    def test_units_that_mix_background_draw_by_their_chunk(self):
        self.assertEqual(resident_unit.seed_chunk('0123', 12340, 100, {'BG_FILES': 'bg.json'}), '0123')


class SeedingOfAResident(unittest.TestCase):
    def test_the_event_seeder_stays_on(self):
        fixed, values = resident_sim.configuration(EVGEN)
        self.assertIn('--random.enableEventSeed', fixed)
        self.assertEqual(str(values['seed']), '1')

    def test_an_evgen_request_without_the_event_seeder_is_refused(self):
        with self.assertRaises(ValueError):
            resident_sim.configuration([a for a in EVGEN if a != '--random.enableEventSeed'])

    def test_a_resident_is_of_one_seed_and_any_events(self):
        same = resident_sim.configuration(EVGEN)[1]['configuration_sha256']
        self.assertEqual(resident_sim.configuration(
            changed(EVGEN, '--skipNEvents', '990'))[1]['configuration_sha256'], same)
        self.assertNotEqual(resident_sim.configuration(
            changed(EVGEN, '--random.seed', '2'))[1]['configuration_sha256'], same)


class SeedingOfAGun(unittest.TestCase):
    def setUp(self):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.steer', delete=False) as steer:
            steer.write('SIM = None\n')
        self.addCleanup(os.unlink, steer.name)
        self.args = GUN + ['--steeringFile', steer.name]

    def test_the_event_seeder_stays_on(self):
        self.assertIn('--random.enableEventSeed', resident_sim.configuration(self.args)[0])
        with self.assertRaises(ValueError):
            resident_sim.configuration([a for a in self.args if a != '--random.enableEventSeed'])

    def test_one_resident_serves_groups_of_different_seeds(self):
        first = resident_sim.configuration(self.args)[1]
        other = resident_sim.configuration(changed(self.args, '--random.seed', '275148430'))[1]
        self.assertEqual(first['configuration_sha256'], other['configuration_sha256'])
        self.assertNotEqual(first['seed'], other['seed'])

    def test_no_two_groups_of_a_sample_share_a_seed(self):
        template = {'task': '.0000', 'taskname': 'gun.0000', 'gun_stem_hash': '0f3a9c1', 'gun_events': True}
        seeds = {resident_unit.identity(template, '0000', '', skip)[1] for skip in range(0, 1000000, 20)}
        self.assertEqual(len(seeds), 50000)


def rng(first, attempt=1, n=10):
    return {'eventRangeID': f'1-2-3-{first}-{attempt}', 'startEvent': first,
            'lastEvent': first + n - 1, 'LFN': 'f'}


class UnitsOfAnyRanges(unittest.TestCase):
    def pool(self, ranges):
        import threading
        pool = object.__new__(h.Pool)
        pool.lock, pool.ranges = threading.RLock(), list(ranges)
        pool.events = sum(h.span(r) for r in ranges)
        return pool

    def test_the_next_ranges_held_make_the_unit_in_any_order(self):
        pool = self.pool([rng(f) for f in (161, 21, 101, 1)])
        self.assertEqual([r['startEvent'] for r in pool.take(30)], [161, 21, 101])
        self.assertEqual([r['startEvent'] for r in pool.take(30)], [1])
        self.assertEqual((pool.events, pool.take(30)), (0, []))

    def test_off_unless_set(self):
        with patch.dict(os.environ):
            os.environ.pop('EPICPROD_SWITCH_ES_ANY_RANGES', None)
            self.assertFalse(h.any_ranges_on())

    def test_the_close_out_credits_each_range_under_its_own_attempt(self):
        record = {'range_events': 10, 'done': [
            {'unit_id': '1-2-3-161-1', 'range': rng(161), 'ranges': [[161, 170, 1], [21, 30, 2]]},
            {'unit_id': '1-2-3-41-3', 'range': {'startEvent': 41, 'lastEvent': 60}}]}
        self.assertEqual([str(i) for i in es_closeout.closed_range_ids(record)],
                         ['1-2-3-161-1', '1-2-3-21-2', '1-2-3-41-3', '1-2-3-51-3'])
        self.assertEqual(es_closeout.closed_events(record), 40)


if __name__ == '__main__':
    unittest.main()
