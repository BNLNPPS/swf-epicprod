"""Which files of earlier tries leave a task's datasets, and how they are
taken out (pcs/earlier_tries.py). Plain records; no Rucio, no PanDA."""
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from pcs import earlier_tries, manifests
from pcs.commands import BY_ROW, WITH_SAMPLE
from pcs.earlier_tries import events_in, events_within, spans_taken, take_out, to_leave
from pcs.replaced_copies import Held

DIR = 'DIS/NC/18x275/q2_1'
BASE = f'/RECO/26.12.1/epic_craterlake/{DIR}'
FULL = f'/FULL/26.12.1/epic_craterlake/{DIR}'


def chunk(number, c, events=100, level='RECO', location=None):
    mark = f'.try{number}' if number > 1 else ''
    return Held(f"{location or (BASE if level == 'RECO' else FULL)}/run001.{c:04d}{mark}.root", level,
                (DIR, 'run001', f'{c:04d}'), number, events)


def close(number, job, index, events=500):
    mark = f'.try{number}' if number > 1 else ''
    return Held(f'{BASE}/run001.{job}.{index:04d}{mark}.root', 'RECO',
                (DIR, f'run001.{job}', f'{index:04d}'), number, events)


def rows(*chunks):
    return [manifests.Row(f'{DIR}/run001', 'hepmc3.tree.root', 100, c) for c in chunks]


def attempt(number, made=None, **metadata):
    if made:
        metadata['manifest'] = manifests.make_record(made, 'submission')
    metadata.setdefault('output_datasets', [{'dataset': f'epic:{d}'} for d in (BASE, FULL)])
    return SimpleNamespace(try_number=number, jedi_task_id=40000 + number, metadata=metadata)


def again(old_files, **more):
    return {'original_datasets': True, 'old_files': old_files, **more}


class ToLeave(unittest.TestCase):

    def found(self, attempts, files, absent=(), records=None):
        task = SimpleNamespace(name='t', panda_task_id=None, overrides={},
                               panda_tasks=SimpleNamespace(all=lambda: attempts))
        services = SimpleNamespace(fetch_jlab_rucio_unarrived_files=lambda scope, names: set(absent) & set(names))
        with mock.patch.dict(sys.modules, {'pcs.services': services}), \
                mock.patch('pcs.services', services, create=True), \
                mock.patch('pcs.replaced_copies.output_files', return_value=list(files)), \
                mock.patch('pcs.dataset_check_es.read_attempt',
                           side_effect=lambda jedi: (records or {}).get(jedi, ({}, {}, set(), set()))):
            found = to_leave(task)
        self.reasons = '; '.join(reason for _n, reason in found['stay'])
        return [f.name for f in found['leave']]

    def names(self, files):
        return [f.name for f in files]

    def test_what_a_job_left_in_place(self):
        two = [attempt(1, rows(0, 1, 2)), attempt(2, rows(1), rerun=again(BY_ROW))]
        files = [chunk(1, 0), chunk(1, 1), chunk(1, 2), chunk(2, 1)]
        self.assertEqual(self.found(two, files), [files[1].name])
        # Its new file has not arrived, or holds less.
        self.assertEqual(self.found(two, files, absent=[files[3].name]), [])
        self.assertEqual(self.found(two, files[:3] + [chunk(2, 1, 90)]), [])
        self.assertIn('holds 100 events and', self.reasons)
        # A ghost holds nothing back, by its count or without one; a fuller
        # copy whose storage does not answer now stays.
        self.assertEqual(self.found(two, files, absent=[files[1].name]), [files[1].name])
        self.assertEqual(self.found(two, [chunk(1, 1, None), files[3]], absent=[files[1].name]), [files[1].name])
        self.assertEqual(self.found(two, files[:3] + [chunk(2, 1, 90)], absent=[files[1].name]), [])

    def test_chunks_of_another_cut_are_no_copies(self):
        """Attempt 2 of before this rule, in its own dataset at another size."""
        files = [chunk(1, 1, 50), chunk(2, 1, 100, location=f'/RECO/26.12.1/epic_craterlake/try2/{DIR}')]
        self.assertEqual(self.found([attempt(1), attempt(2)], files), [])

    def test_a_sample_made_again_by_event_service(self):
        covers = {'run001.root': 1000}
        es = [attempt(1, rows(*range(10))), attempt(2, rerun=again(WITH_SAMPLE, event_service=True, covers=covers))]
        old = [chunk(1, c) for c in range(10)]
        new = [close(2, 71, 0), close(2, 72, 0)]
        def record(*starts):
            return ({7: ('run001.root', 1000)}, {f.name: [(7, at, at + 500)] for f, at in zip(new, starts)},
                    {71, 72}, {71, 72})
        both = {40002: record(1, 501)}
        self.assertEqual(self.found(es, old + new[:1], records=both), [])
        self.assertIn('RECO of the tries before 2: 500 of 1,000 events are delivered', self.reasons)
        # One file has not arrived.
        self.assertEqual(self.found(es, old + new, absent=[new[1].name], records=both), [])
        # Two files of the same events: as many as asked for, and half missing.
        self.assertEqual(self.found(es, old + new, records={40002: record(1, 1)}), [])
        self.assertIn('500 of 1,000 events', self.reasons)
        # A job without a record says nothing of its file.
        self.assertEqual(self.found(es, old + new), [])
        self.assertEqual(self.found(es, old + new, records=both), self.names(old))
        # Its left-over events, read by a task of their own.
        tail = attempt(3, event_service={'input_offset': 500}, rerun=again('none', event_service=True, covers={'run001.root': 500}))
        last = close(3, 73, 0)
        records = {**both, 40003: ({9: ('run001.root', 500)}, {last.name: [(9, 1, 501)]}, {73}, {73})}
        self.assertEqual(self.found(es + [tail], old + [new[0], last], records=records),
                         self.names(old))

    def test_only_a_dataset_the_rerun_writes_into(self):
        other = BASE.replace('26.12.1', '26.12.0')
        attempts = [attempt(1, rows(0)), attempt(2, rows(0), rerun=again(BY_ROW))]
        self.assertEqual(self.found(attempts, [chunk(1, 0, location=other), chunk(2, 0)]), [])
        attempts[1].metadata['rerun'] = again(WITH_SAMPLE)
        old = [chunk(1, 5), chunk(1, 0, location=other)]
        self.assertEqual(self.found(attempts, old + [chunk(2, 0)]), [old[0].name])
        self.assertIn(f'does not write into (first {other})', self.reasons)

    def test_new_files_in_another_dataset_replace_nothing_here(self):
        """One of two rows made here, the other by a residual with datasets of
        its own."""
        apart = BASE.replace('/epic_craterlake/', '/epic_craterlake/try3/')
        attempts = [attempt(1), attempt(2, rows(0, 1), rerun=again(WITH_SAMPLE)),
                    attempt(3, rows(1), residual={'rows_residual': 1}, output_datasets=[{'dataset': f'epic:{apart}'}])]
        old = [close(1, 61, 0), close(1, 62, 0)]
        self.assertEqual(self.found(attempts, old + [chunk(2, 0), chunk(3, 1, location=apart)]), [])
        self.assertEqual(self.found(attempts, old + [chunk(2, 0), chunk(3, 1)]), self.names(old))

    def test_a_sample_made_again_by_ordinary_jobs(self):
        attempts = [attempt(1, rerun=None), attempt(2, rows(0, 1), rerun=again(WITH_SAMPLE)),
                    attempt(3, rows(1), residual={'rows_residual': 1}, rerun=again(BY_ROW))]
        old = [close(1, 61, 0), close(1, 62, 0)]
        self.assertEqual(self.found(attempts, old + [chunk(2, 0)]), [])
        self.assertIn('1 of 2 jobs have no new file', self.reasons)
        self.assertEqual(self.found(attempts, old + [chunk(2, 0), chunk(3, 1, 40)]), [])
        self.assertEqual(self.found(attempts, old + [chunk(2, 0), chunk(3, 1, None)]), [])
        self.assertIn('no event count', self.reasons)
        self.assertEqual(self.found(attempts, old + [chunk(2, 0), chunk(3, 1)]), self.names(old))
        # A new file shares a chunk with an old one of the sample replaced.
        self.assertEqual(self.found(attempts, [chunk(1, 0), chunk(2, 0)]), [])

    def test_each_level_waits_for_its_own(self):
        attempts = [attempt(1), attempt(2, rows(0), rerun=again(WITH_SAMPLE))]
        old = [close(1, 61, 0), chunk(1, 0, level='FULL')]
        self.assertEqual(self.found(attempts, old + [chunk(2, 0)]), [old[0].name])
        self.assertIn('FULL of the tries before 2', self.reasons)

    def test_nothing_of_a_first_try_leaves(self):
        self.assertEqual(self.found([attempt(1, rows(0))], [chunk(1, 0), close(1, 61, 0)]), [])

    def test_events_are_counted_once(self):
        self.assertEqual(events_in([(1, 100), (51, 150), (301, 400)]), 250)
        self.assertEqual(events_in([(1, 100), (90, 500)], 120), 120)
        self.assertEqual(events_in([]), 0)


class Client:
    def __init__(self, states, refuse=()):
        self.states, self.refuse, self.did = states, refuse, []

    def list_replicas(self, dids, all_states=False):
        return [{'name': d['name'], 'states': self.states.get(d['name'], {})} for d in dids]

    def add_replication_rule(self, dids, copies, rse_expression, lifetime=None, comment=None):
        if len(dids) > 1 and 'together' in self.refuse:
            raise RuntimeError('DuplicateRule')
        self.did.append(('keep', rse_expression, lifetime, [d['name'][-1] for d in dids]))

    def detach_dids(self, scope, dataset, dids):
        if any(d['name'] in self.refuse for d in dids):
            raise RuntimeError('refused')
        self.did.append(('detach', dataset, [d['name'][-1] for d in dids]))


class TakeOut(unittest.TestCase):
    A, B, C = '/RECO/x/a', '/RECO/x/b', '/RECO/x/c'
    STATES = {A: {'EIC-XRD': 'AVAILABLE'}, B: {'EIC-XRD': 'AVAILABLE', 'JLAB-TAPE-SE': 'AVAILABLE'}, C: {}}

    def run_it(self, keep_s=60, refuse=(), batch=500):
        self.client, said = Client(self.STATES, refuse), []
        leave = [Held(n, 'RECO', None, 1, 1) for n in (self.A, self.B, self.C)]
        return take_out(self.client, leave, keep_s, said.append, batch), said

    def test_together(self):
        self.assertEqual(self.run_it(), (3, []))
        self.assertEqual(self.client.did, [('keep', 'EIC-XRD', 60, ['a', 'b']), ('detach', '/RECO/x', ['a', 'b', 'c'])])
        self.assertEqual(self.run_it(keep_s=0)[0], 3)
        self.assertEqual(self.client.did, [('detach', '/RECO/x', ['a', 'b', 'c'])])
        take_out(self.client, [Held('/RECO/y/a', '', None, 0, None)], 0, dataset='/RECO/x')
        self.assertEqual(self.client.did[-1][:2], ('detach', '/RECO/x'))
        self.run_it(batch=1)
        self.assertEqual([d[-1] for d in self.client.did if d[0] == 'detach'], [['a'], ['b'], ['c']])

    def test_one_by_one_where_the_catalog_refuses(self):
        done, _said = self.run_it(refuse=('together',))
        self.assertEqual((done, [d[-1] for d in self.client.did if d[0] == 'detach']), (3, [['a'], ['b'], ['c']]))
        done, said = self.run_it(refuse=(self.B,))
        self.assertEqual(done, 2)
        self.assertIn('/RECO/x/b stays: RuntimeError: refused', said)


class SpansTaken(unittest.TestCase):
    """What a recovery must not read again."""

    def test_credited_written_or_given_to_a_running_attempt(self):
        files = [close(1, 71, 0, 100), close(1, 71, 1, 100)]
        lost = close(1, 71, 2, 100)
        # 1-100 credited and there; 101-200 there, never credited; 201-300 in
        # a file that has not arrived; attempt 2 reads 301-350, attempt 3 ended
        # with nothing of 401-450.
        records = {40001: ({7: ('run001.root', 1000)}, {f.name: [(7, 100 * n + 1, 100 * n + 101)] for n, f in
                                                       enumerate(files + [lost])}, {71}, {71}),
                   40002: ({8: ('run001.root', 50)}, {}, set(), {72}),
                   40003: ({9: ('run001.root', 50)}, {}, set(), {73})}
        attempts = [attempt(1), attempt(2, event_service={'input_offset': 300}),
                    attempt(3, event_service={'input_offset': 400})]
        task = SimpleNamespace(name='t', overrides={}, panda_tasks=SimpleNamespace(all=lambda: attempts))
        services = SimpleNamespace(fetch_jlab_rucio_unarrived_files=lambda scope, names: set())
        with mock.patch.dict(sys.modules, {'pcs.services': services}), \
                mock.patch('pcs.services', services, create=True), \
                mock.patch('pcs.replaced_copies.output_files', return_value=files), \
                mock.patch('pcs.dataset_check_es.read_attempt', side_effect=records.get), \
                mock.patch.object(earlier_tries, 'unfinished', return_value={40002}), \
                mock.patch.object(earlier_tries, 'credited_spans', return_value={'run001.root': [(1, 100)]}):
            taken, owed = spans_taken(task)
        from swf_epicprod.evgen_es import unread_segments
        self.assertEqual(unread_segments(500, taken['run001.root']), [(200, 100), (350, 150)])
        self.assertEqual(owed, {'run001.root': [(201, 300)]})
        self.assertEqual([events_within(owed['run001.root'], *at) for at in ((200, 100), (350, 150), (0, 250))],
                         [100, 0, 50])


class EventServiceNames(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts', 'es-dedup.py')
        spec = importlib.util.spec_from_file_location('es_dedup', path)
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)

    def test_the_job_and_close_of_a_name(self):
        name = '/RECO/x/pythia8.ab_1.0_run001.6789012.0044{}.eicrecon.edm4eic.root'
        for mark in ('', '.try2', 'd', 'd.try12', '.try2.p77'):
            self.assertEqual(self.tool.close_of(name.format(mark)), (6789012, 44), mark)
        self.assertEqual(self.tool.job_of(name.format('.try2')), 6789012)
        self.assertIsNone(self.tool.close_of('/RECO/x/run001.0044.eicrecon.edm4eic.root'))
        self.assertEqual(self.tool.clean_name(name.format('')), name.format('d'))
        self.assertEqual(self.tool.clean_name(name.format('.try2')), name.format('d.try2'))

    def test_only_the_tasks_own_files(self):
        names = [f'/RECO/x/run001.{job}.0001{mark}.eicrecon.edm4eic.root' for job, mark in ((11, ''), (12, '.try2'))]
        names.append('/RECO/x/run001.0001.eicrecon.edm4eic.root')
        self.assertEqual(self.tool.of_task(names, {12, 13}), names[1:2])


if __name__ == '__main__':
    unittest.main()
