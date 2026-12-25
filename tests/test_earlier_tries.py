"""Which files of earlier tries leave a task's datasets, and how they are
taken out (pcs/earlier_tries.py). Plain records; no Rucio, no PanDA."""
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from pcs import earlier_tries, manifests, residual_exclusions
from pcs.commands import BY_ROW, WITH_SAMPLE
from pcs.earlier_tries import common, credited_spans, events_in, less, spans_taken, take_out, to_leave, total, union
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
    return SimpleNamespace(try_number=number, jedi_task_id=40000 + number, metadata=metadata, status_snapshot='')


def again(old_files, **more):
    return {'original_datasets': True, 'old_files': old_files, **more}


def unsettled(registering=None, failed=None, numbers=None, fatal=None):
    return SimpleNamespace(registering=registering or {}, failed=failed or {}, numbers=numbers or {},
                           fatal=fatal or {})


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
        # A job without a record says nothing of its file, unless it ended
        # while the close registered.
        self.assertEqual(self.found(es, old + new), [])
        landed = made(72, 0, 500, number=2)
        for end, leave in ((1001, self.names(old)), (900, [])):
            with mock.patch('pcs.dataset_check_es.unsettled_closes',
                            return_value=unsettled({(72, 0): [(7, 501, end)]})):
                self.assertEqual(self.found(es, old + [new[0], landed], records={40002: record(1)}), leave)
        self.assertEqual(self.found(es, old + new, records=both), self.names(old))
        # Its left-over events, read by a task of their own.
        tail = attempt(3, event_service={'input_offset': 500}, rerun=again('none', event_service=True, covers={'run001.root': 500}))
        last = close(3, 73, 0)
        records = {**both, 40003: ({9: ('run001.root', 500)}, {last.name: [(9, 1, 501)]}, {73}, {73})}
        self.assertEqual(self.found(es + [tail], old + [new[0], last], records=records),
                         self.names(old))

    def test_a_file_with_fewer_events_than_its_record(self):
        """Files of 501-1000 that lack 200, or 100, of them, which the count of
        a file that repeats others must not hide."""
        covers = {'run001.root': 1000}
        es = [attempt(1), attempt(2, rerun=again(WITH_SAMPLE, event_service=True, covers=covers))]
        old, first, twice, holder = chunk(1, 0), made(71, 1, 500, 2), made(73, 1, 200, 2), made(74, 1, 200, 2)
        for short, there in ((made(72, 1, 300, 2, 'd'), 800), (made(72, 1, 400, 2), 900)):
            records = {40002: ({7: ('run001.root', 1000)},
                               {first.name: [(7, 1, 501)], made(72, 1, 500, 2).name: [(7, 501, 1001)],
                                twice.name: [(7, 1, 201)], holder.name: [(7, 501, 701)]}, set(), {71, 72, 73, 74})}
            self.assertEqual(self.found(es, [old, first, short, twice], records=records), [])
            self.assertIn(f'{there} of 1,000 events', self.reasons)
            # The file that holds what the short one lacks is there.
            self.assertEqual(self.found(es, [old, first, short, holder], records=records), [old.name])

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

    def test_a_row_accepted_as_lost_holds_nothing_back(self):
        """Three jobs of the new sample, the second accepted as lost
        (pcs/accepted_loss.py)."""
        made = rows(0, 1, 2)
        def loss(*numbers, rows=made):
            return [{'of': 40002, 'manifest_rows': 3, 'manifest_sha256': residual_exclusions.manifest_identity(rows),
                     'seq_numbers': [n]} for n in numbers]
        old = [close(1, 61, 0), close(1, 62, 0)]
        attempts = [attempt(1), attempt(2, made, rerun=again(WITH_SAMPLE))]
        new = [chunk(2, 0), chunk(2, 2)]
        self.assertEqual(self.found(attempts, old + new), [])
        self.assertIn('1 of 3 jobs have no new file', self.reasons)
        attempts[1].metadata['accepted_loss'] = loss(2)
        self.assertEqual(self.found(attempts, old + new), self.names(old))
        # Another row still owed; all of them lost; a record of other rows.
        self.assertEqual(self.found(attempts, old + new[:1]), [])
        self.assertIn('1 of 3 jobs have no new file', self.reasons)
        attempts[1].metadata['accepted_loss'] = loss(1, 2, 3)
        self.assertEqual(self.found(attempts, old), [])
        attempts[1].metadata['accepted_loss'] = loss(2, rows=made[::-1])
        self.assertEqual(self.found(attempts, old + new), [])
        self.assertIn('attempt 2: ', self.reasons)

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


def made(job, index=1, events=100, number=1, clean='', derived=''):
    mark = clean + (f'.try{number}' if number > 1 else '') + derived
    return Held(f'{BASE}/run001.{job}.{index:04d}{mark}.eicrecon.edm4eic.root', 'RECO',
                (DIR, f'run001.{job}', f'{index:04d}'), number, events)


class SpansTaken(unittest.TestCase):
    """What a recovery must not read again."""

    def spans(self, attempts, files, records, credit, *, running=(), registering=None, failed=None, numbers=None,
              remake=False, length=1000, gone=(), in_panda=None, rows=None, crashed=None, fatal=False):
        """``credit`` is {try: {job: spans}}, or None for a try PanDA no
        longer tells; ``rows`` {try: spans} PanDA holds as fatal and
        ``crashed`` {job: spans} of the jobs' records; the segments left go to
        ``self.left``."""
        task = SimpleNamespace(name='t', overrides={}, panda_task_id=None,
                               panda_tasks=SimpleNamespace(all=lambda: attempts))
        services = SimpleNamespace(fetch_jlab_rucio_unarrived_files=lambda scope, names: set(gone))
        credited = {40000 + n: jobs and {job: {'run001.root': list(spans)} for job, spans in jobs.items()}
                    for n, jobs in credit.items()}
        with mock.patch.dict(sys.modules, {'pcs.services': services}), \
                mock.patch('pcs.services', services, create=True), \
                mock.patch('pcs.replaced_copies.output_files', return_value=files), \
                mock.patch('pcs.dataset_check_es.read_attempt', side_effect=records.get), \
                mock.patch('pcs.dataset_check_es.unsettled_closes',
                           return_value=unsettled(registering, failed, numbers, crashed)), \
                mock.patch.object(earlier_tries, 'fatal_spans', side_effect=lambda sent: {
                    a.jedi_task_id: {'run001.root': list(spans)} if spans else {}
                    for a in sent for spans in [(rows or {}).get(a.try_number)]}), \
                mock.patch.object(earlier_tries, 'in_panda', return_value=in_panda or {}), \
                mock.patch.object(earlier_tries, 'unfinished', return_value={40000 + n for n in running}), \
                mock.patch.object(earlier_tries, 'credited_spans',
                                  side_effect=lambda sent: {a.jedi_task_id: credited.get(a.jedi_task_id, {}) for a in sent}):
            found = spans_taken(task, remake=remake, fatal=fatal)
        from swf_epicprod.evgen_es import unread_segments
        self.left = unread_segments(length, found.taken.get('run001.root', []))
        return found

    @staticmethod
    def record(files=(), events=1000, jobs=()):
        """An attempt given ``events``, its ``files`` as [(file, first)]."""
        return ({7: ('run001.root', events)}, {f.name: [(7, at, at + f.events)] for f, at in files}, set(jobs), set(jobs))

    def test_credited_written_or_given_to_a_running_attempt(self):
        # 1-100 credited and there; 101-200 there, never credited; 201-300 in
        # a file that has not arrived; attempt 2 reads 301-350, attempt 3 ended
        # with nothing of 401-450.
        a, b, lost = made(71, 1), made(71, 2), made(71, 3)
        attempts = [attempt(1), attempt(2, event_service={'input_offset': 300}),
                    attempt(3, event_service={'input_offset': 400})]
        records = {40001: self.record([(a, 1), (b, 101), (lost, 201)], jobs=[71]),
                   40002: self.record(events=50), 40003: self.record(events=50)}
        some = dict(files=[a, b], records=records, credit={1: {71: [(1, 100)]}}, running=[2], length=500)
        found = self.spans(attempts, **some)
        self.assertEqual(self.left, [(300 + 50, 150)])
        self.assertEqual((found.owed, found.given, found.open, found.unexplained),
                         ({'run001.root': [(201, 300)]}, {'run001.root': [(301, 350)]}, [(2, 40002, None)], []))
        self.assertEqual(found.lost, [lost.name])
        self.spans(attempts, remake=True, **some)
        self.assertEqual(self.left, [(200, 100), (350, 150)])

    def test_a_close_that_was_registering_when_its_job_ended(self):
        first, last = made(71, 1), made(71, 2)
        some = dict(files=[first, last], records={40001: self.record([(first, 1)], jobs=[71])},
                    credit={1: {71: [(1, 100)]}})
        found = self.spans([attempt(1)], registering={(71, 2): [(7, 101, 201)]}, **some)
        self.assertEqual((self.left, found.unexplained), ([(200, 800)], []))
        # As many events as the record gives it, or it may be any of them.
        found = self.spans([attempt(1)], registering={(71, 2): [(7, 101, 191)]}, **some)
        self.assertEqual((self.left, found.unexplained, total(found.doubt)), ([], [(last.name, 1, 71)], 900))
        self.assertEqual(found.lost, [])
        # Its file is not in the catalog, or has no replica: owed, and taken
        # once it is known to be lost.
        for files, gone in (([first], ()), ([first, last], [last.name])):
            some.update(files=files, gone=gone, registering={(71, 2): [(7, 101, 201)]})
            found = self.spans([attempt(1)], **some)
            self.assertEqual((self.left, found.owed), ([(200, 800)], {'run001.root': [(101, 200)]}))
            self.assertIn('0002' if gone else 'close 2 of job 71', found.lost[0])
            self.spans([attempt(1)], remake=True, **some)
            self.assertEqual(self.left, [(100, 900)])

    def test_a_close_its_job_gave_up(self):
        """Its events went back to PanDA. They are held only where its file
        landed all the same, and its number is no gap."""
        first, second, third = made(71, 1), made(71, 2), made(71, 3)
        records, credit = {40001: self.record([(first, 1)], jobs=[71])}, {1: {71: [(1, 100)]}}
        some = dict(records=records, credit=credit, failed={(71, 2): [(7, 101, 201)]}, numbers={71: {1, 2, 3}})
        found = self.spans([attempt(1)], [first, second], **some)
        self.assertEqual((self.left, found.unexplained, found.owed), ([(200, 800)], [], {}))
        found = self.spans([attempt(1)], [first], **some)
        self.assertEqual((self.left, found.owed), ([(100, 900)], {}))
        # PanDA credits the job with what a file off the record holds.
        some['credit'] = {1: {71: [(1, 100), (301, 400)]}}
        found = self.spans([attempt(1)], [first, third], **some)
        self.assertEqual((self.left, found.unexplained), ([(100, 200), (400, 600)], []))

    def test_a_file_under_another_name_than_its_record(self):
        """A diverted registration; a clean copy, which lacks what PanDA
        credits to another job."""
        first, moved = made(71), made(71, derived='.p71')
        found = self.spans([attempt(1)], [moved], {40001: self.record([(first, 1)], jobs=[71])}, {1: {71: [(1, 100)]}})
        self.assertEqual((self.left, found.unexplained, found.owed, found.lost), ([(100, 900)], [], {}, []))
        copy, other = made(71, events=60, clean='d'), made(72, events=40)
        records = {40001: self.record([(first, 1), (other, 61)], jobs=[71, 72])}
        for files, credit, remake, left, doubt in (
                ([copy, other], {71: [(1, 60)], 72: [(61, 100)]}, False, [(100, 900)], 0),
                ([copy], {71: [(1, 60)], 72: [(61, 100)]}, False, [(100, 900)], 0),        # its holder is lost
                ([copy], {71: [(1, 60)], 72: [(61, 100)]}, True, [(60, 940)], 0),
                ([copy, other], {None: [(1, 100)]}, True, [(100, 900)], 0),                # a done task without rows
                ([copy], {71: [(1, 30)]}, True, [(100, 900)], 100)):                       # which ones it lacks is not known
            found = self.spans([attempt(1)], files, records, {1: credit}, remake=remake)
            self.assertEqual((self.left, total(found.doubt), len(found.unexplained)), (left, doubt, bool(doubt)))

    def test_a_job_without_a_record(self):
        known, unknown = made(71), made(72, events=200)
        records = {40001: self.record([(known, 1)], events=600, jobs=[71, 72]), 40002: self.record(events=400)}
        attempts = [attempt(1), attempt(2, event_service={'input_offset': 600})]
        # PanDA credits the job with what its file holds.
        found = self.spans(attempts, [known, unknown], records, {1: {71: [(1, 100)], 72: [(301, 500)]}})
        self.assertEqual((self.left, found.unexplained), ([(100, 200), (500, 500)], []))
        # With less: nothing the attempt was given is read again, also not
        # with --remake; what another attempt left is.
        for remake in (False, True):
            found = self.spans(attempts, [known, unknown], records, {1: {71: [(1, 100)], 72: [(301, 400)]}},
                               remake=remake)
            self.assertEqual((self.left, found.unexplained, total(found.doubt)), ([(600, 400)], [(unknown.name, 1, 72)], 500))

    def test_a_job_without_a_record_that_lost_a_file(self):
        """Its credited close of 100 events is gone; the one that is there
        holds 100 others."""
        first, second = made(72, 1), made(72, 2)
        records, credit = {40001: self.record(jobs=[72])}, {1: {72: [(1, 100)]}}
        self.assertEqual(self.spans([attempt(1)], [second], records, credit).unexplained, [(second.name, 1, 72)])
        self.assertEqual(self.left, [])
        both = [(first.name, 1, 72), (second.name, 1, 72)]
        for remake in (False, True):
            found = self.spans([attempt(1)], [first, second], records, credit, gone=[first.name], remake=remake)
            self.assertEqual((self.left, found.unexplained), ([], both))
        # All it was credited with, in a file that is there and one that is
        # not: the rest is free, and which of the 200 are lost is not known.
        some = ([attempt(1)], [first, second], records, {1: {72: [(1, 200)]}})
        for remake in (False, True):
            found = self.spans(*some, gone=[first.name], remake=remake)
            self.assertEqual((self.left, found.unexplained, total(found.doubt)), ([(200, 800)], both, 200))
        # Both there.
        self.spans(*some)
        self.assertEqual(self.left, [(200, 800)])
        # Both gone, and they held just what it was credited with.
        found = self.spans(*some, gone=[first.name, second.name])
        self.assertEqual((self.left, found.owed, found.unexplained), ([(200, 800)], {'run001.root': [(1, 200)]}, []))
        # A file without an event count says nothing of what it holds.
        found = self.spans([attempt(1)], [first, second._replace(events=None)], records, {1: {72: [(1, 100)]}})
        self.assertEqual((self.left, found.unexplained), ([], both))
        # Both gone: they may hold any event, until they are known to be lost.
        some = ([attempt(1)], [first, second], records, credit)
        found = self.spans(*some, gone=[first.name, second.name])
        self.assertEqual((self.left, found.unexplained), ([], both))
        found = self.spans(*some, gone=[first.name, second.name], remake=True)
        self.assertEqual((self.left, found.owed, found.lost, found.unexplained),
                         ([(0, 1000)], {'run001.root': [(1, 100)]}, [first.name, second.name], []))

    def test_the_credit_of_a_job_is_compared_with_its_own_closes(self):
        """Job 72 made 51-100 again; its events are not taken from 71's."""
        unknown, other = made(71), made(72, events=50)
        found = self.spans([attempt(1)], [unknown, other], {40001: self.record([(other, 51)], jobs=[71, 72])},
                           {1: {71: [(1, 100)]}})
        self.assertEqual((self.left, found.unexplained), ([(100, 900)], []))

    def test_a_file_with_other_events_than_its_record(self):
        file = made(71, events=200)
        records = {40001: ({7: ('run001.root', 600)}, {file.name: [(7, 1, 101)]}, {71}, {71})}
        found = self.spans([attempt(1)], [file], records, {1: {71: [(1, 100)]}})
        self.assertEqual((self.left, found.unexplained), ([(600, 400)], [(file.name, 1, 71)]))

    def test_credited_events_whose_file_is_lost(self):
        """Recorded or not, by a job or by a done task without event rows."""
        there, lost = made(71), made(72)
        for files, credit in (([(there, 1), (lost, 101)], {71: [(1, 100)], 72: [(101, 200)]}),
                              ([(there, 1)], {71: [(1, 100)], 72: [(101, 200)]}), ([(there, 1)], {None: [(1, 200)]})):
            some = ([attempt(1)], [there], {40001: self.record(files, jobs=[71])}, {1: credit})
            found = self.spans(*some)
            self.assertEqual((self.left, found.owed), ([(200, 800)], {'run001.root': [(101, 200)]}))
            self.spans(*some, remake=True)
            self.assertEqual(self.left, [(100, 900)])
        # Being read again.
        found = self.spans([attempt(1), attempt(2, event_service={'input_offset': 100})], [there],
                           {40001: self.record([(there, 1), (lost, 101)]), 40002: self.record(events=60)},
                           {1: {71: [(1, 100)], 72: [(101, 200)]}}, running=[2], remake=True)
        self.assertEqual((self.left, found.owed), ([(160, 840)], {'run001.root': [(161, 200)]}))
        # Read again since by another attempt.
        again = made(81, number=2)
        found = self.spans([attempt(1), attempt(2, event_service={'input_offset': 100})], [there, again],
                           {40001: self.record([(there, 1), (lost, 101)]), 40002: self.record([(again, 1)], events=100)},
                           {1: {71: [(1, 100)], 72: [(101, 200)]}, 2: {81: [(101, 200)]}}, remake=True)
        self.assertEqual((self.left, found.owed), ([(200, 800)], {}))

    def test_an_attempt_panda_does_not_list_yet(self):
        first = made(71)
        records = {40001: self.record([(first, 1)]), 40002: ({}, {}, set(), set())}
        credit = {1: {71: [(1, 100)]}}
        setup = {'input_files': ['run001.root'], 'file_events': {'run001.root': 300}, 'input_offset': 100}
        for change in ({}, {'jedi_task_id': None}):      # just taken in; still to be sent
            second = attempt(2, event_service=setup)
            second.__dict__.update(change)
            found = self.spans([attempt(1), second], [first], records, credit, running=[2])
            self.assertEqual((self.left, [number for number, _jedi, _made in found.open]), ([(400, 600)], [2]))
        whole = attempt(2, rerun=again('none', covers={'run001.root': 1000}))
        self.spans([attempt(1), whole], [first], records, credit, running=[2])
        self.assertEqual(self.left, [])
        with self.assertRaisesRegex(ValueError, 'try 2 is submitted and nothing says yet'):
            self.spans([attempt(1), attempt(2)], [first], records, credit, running=[2])

    def test_a_submission_that_failed(self):
        """It reads nothing, unless PanDA has the task all the same."""
        first = made(71)
        records = {40001: self.record([(first, 1)]), 40002: self.record(events=300)}
        second = attempt(2, event_service={'input_files': ['run001.root'], 'file_events': {'run001.root': 300},
                                           'input_offset': 100})
        second.__dict__.update(jedi_task_id=None, status_snapshot='submit_failed', task_name='t.try2')
        some = ([attempt(1), second], [first], records, {1: {71: [(1, 100)]}})
        found = self.spans(*some)
        self.assertEqual((self.left, found.open, found.unsent), ([(100, 900)], [], [2]))
        found = self.spans(*some, in_panda={'t.try2': 40002}, running=[2])
        self.assertEqual((self.left, found.open, found.unsent), ([(400, 600)], [(2, 40002, None)], []))
        # Queued again (services.prodtask_resend_tail).
        second.status_snapshot = ''
        found = self.spans(*some)
        self.assertEqual((self.left, found.open, found.unsent), ([(400, 600)], [(2, None, None)], []))

    def test_an_aborted_attempt_panda_no_longer_tells_of(self):
        known, unknown = made(81, number=2), made(82, number=2)
        records = {40001: self.record(), 40002: self.record([(known, 1)], events=500, jobs=[81, 82])}
        attempts = [attempt(1), attempt(2, event_service={'input_offset': 0})]
        found = self.spans(attempts, [known], records, {2: None})
        self.assertEqual((self.left, found.unlisted), ([(100, 900)], [2]))
        found = self.spans(attempts, [known, unknown], records, {2: None})
        self.assertEqual((self.left, found.unexplained), ([(500, 500)], [(unknown.name, 2, 82)]))

    def test_a_running_attempt_with_a_file_off_the_record(self):
        found = self.spans([attempt(1)], [made(71)], {40001: self.record(events=600, jobs=[71])}, {}, running=[1])
        self.assertEqual((self.left, found.unexplained, total(found.given)), ([(600, 400)], [], 600))

    def test_only_the_tries_of_the_sample_as_it_is_now(self):
        """Try 2 made the sample again: what try 1 read is nothing to it."""
        old, new = made(71), made(81, number=2)
        attempts = [attempt(1), attempt(2, rerun=again(WITH_SAMPLE, event_service=True, covers={'run001.root': 1000}))]
        self.spans(attempts, [old, new], {40002: self.record([(new, 201)], jobs=[81])},
                   {1: {71: [(1, 100)]}, 2: {81: [(201, 300)]}})
        self.assertEqual(self.left, [(0, 200), (300, 700)])

    def test_an_input_that_cannot_be_placed(self):
        file = made(71)
        for record, said in ((({7: ('run001.root', 500), 8: ('run001.root', 500)}, {}, set(), set()), 'more than once'),
                             (({7: ('run001.root', 500)}, {file.name: [(9, 1, 101)]}, {71}, {71}), 'does not list')):
            with self.assertRaisesRegex(ValueError, said):
                self.spans([attempt(1)], [file], {40001: record}, {})

    def test_events_that_fail_every_time(self):
        """1-100 made, 101-110 fatal, 111-1000 unread; from PanDA's rows, or
        from the job's record where those are gone."""
        first = made(71)
        def one(**more):
            return dict(attempts=[attempt(1)], files=[first], records={40001: self.record([(first, 1)], jobs=[71])},
                        credit={1: {71: [(1, 100)]}}, **more)
        for more in ({'rows': {1: [(101, 110)]}}, {'crashed': {71: [(7, 101, 111)]}},
                     {'rows': {1: [(101, 110)]}, 'crashed': {71: [(7, 101, 111)]}}):
            found = self.spans(**one(**more))
            self.assertEqual((self.left, found.fatal), ([(110, 890)], {'run001.root': [(101, 110)]}), more)
            found = self.spans(fatal=True, **one(**more))
            self.assertEqual((self.left, found.fatal), ([(100, 900)], {'run001.root': [(101, 110)]}), more)
        # An aborted task whose rows are gone: the record alone.
        found = self.spans(**{**one(crashed={71: [(7, 101, 111)]}), 'credit': {1: None}})
        self.assertEqual((self.left, found.fatal), ([(110, 890)], {'run001.root': [(101, 110)]}))
        # Counted from the start of the file; a unit of another input.
        tail = attempt(2, event_service={'input_offset': 500})
        records = {40001: self.record([(first, 1)], jobs=[71]), 40002: self.record(events=500, jobs=[81])}
        found = self.spans([attempt(1), tail], [first], records, {1: {71: [(1, 100)]}},
                           crashed={81: [(7, 1, 11), (9, 1, 11)]})
        self.assertEqual((self.left, found.fatal), ([(100, 400), (510, 490)], {'run001.root': [(501, 510)]}))

    def test_events_that_failed_once_and_were_made_since(self):
        first, again = made(71), made(81, events=50, number=2)
        records = {40001: self.record([(first, 1)], jobs=[71]), 40002: self.record([(again, 1)], events=50, jobs=[81])}
        attempts = [attempt(1), attempt(2, event_service={'input_offset': 100})]
        found = self.spans(attempts, [first, again], records, {1: {71: [(1, 100)]}, 2: {81: [(101, 150)]}},
                           rows={1: [(101, 110)]})
        self.assertEqual((self.left, found.fatal), ([(150, 850)], {}))
        # Being read again now.
        found = self.spans(attempts, [first], records, {1: {71: [(1, 100)]}}, rows={1: [(101, 110)]}, running=[2])
        self.assertEqual((self.left, found.fatal), ([(150, 850)], {}))

    def test_a_done_task_counts_its_fatal_events_as_read(self):
        """Its rows are gone, so every event it was given reads as credited:
        the ten its job's record names as fatal are in no file."""
        parts = [made(71, 1), made(71, 2, 890)]
        some = dict(attempts=[attempt(1)], files=parts, credit={1: {None: [(1, 1000)]}},
                    records={40001: self.record([(parts[0], 1), (parts[1], 111)], jobs=[71])},
                    crashed={71: [(7, 101, 111)]})
        found = self.spans(**some)
        self.assertEqual((self.left, found.fatal, found.owed), ([], {'run001.root': [(101, 110)]}, {}))
        found = self.spans(fatal=True, **some)
        self.assertEqual((self.left, found.owed), ([(100, 10)], {}))
        # --remake is for events whose file is lost, and these had none.
        self.spans(remake=True, **some)
        self.assertEqual(self.left, [])

    def test_a_failed_recovery_is_offered_again(self):
        first = made(71)
        attempts = [attempt(1), attempt(2, event_service={'input_files': ['run001.root'], 'input_offset': 100})]
        self.spans(attempts, [first], {40001: self.record([(first, 1)]), 40002: self.record(events=900)},
                   {1: {71: [(1, 100)]}})
        self.assertEqual(self.left, [(100, 900)])

    def test_a_file_of_no_attempt_or_of_one_without_events(self):
        records = {40001: self.record(), 40002: ({}, {}, set(), set())}
        for attempts, said in (([attempt(1)], 'no attempt on record made'),
                               ([attempt(1), attempt(2)], 'PanDA lists no events for try 2')):
            with self.assertRaisesRegex(ValueError, said):
                self.spans(attempts, [made(99, number=2)], records, {})

    def test_less(self):
        for part, other, left in (([(1, 10)], [(1, 10)], None), ([(1, 10)], [(10, 10)], [(1, 9)]),
                                  ([(1, 10)], [(1, 1)], [(2, 10)]), ([(5, 10)], [(1, 4), (11, 20)], [(5, 10)]),
                                  ([(1, 3), (4, 6), (9, 9)], [(3, 4)], [(1, 2), (5, 6), (9, 9)])):
            self.assertEqual(less({'a': part}, {'a': other}).get('a'), left)
        self.assertEqual(common({'a': [(1, 10)], 'b': [(1, 2)]}, {'a': [(5, 20)]}), {'a': [(5, 10)]})
        self.assertEqual(union({'a': [(1, 3)]}, {'a': [(4, 6)], 'b': [(2, 2)]}), {'a': [(1, 6)], 'b': [(2, 2)]})
        self.assertEqual(less({'a': [(1, 10), (20, 30)], 'b': [(1, 5)]}, {'a': [(3, 4), (8, 21)]}, {'a': [(30, 40)], 'b': [(1, 9)]}),
                         {'a': [(1, 2), (5, 7), (22, 29)]})


class CreditedSpans(unittest.TestCase):
    """PanDA's answers, by task."""
    TASKS = {1: ('finished', 2, [(71, 'group.EIC.esinput.a', 1, 10), (72, 'a', 11, 20)]), 2: ('done', 0, [('a', 50, 'finished')]),
             3: ('aborted', 0, []), 4: ('failed', 0, []), 5: ('done', 0, [('a', 50, 'ready')])}

    def credit(self, *numbers, offset=0):
        def execute(sql, params):
            row = self.TASKS.get(params[0])
            self.answer = ([] if row is None else [(row[0],)] if 'SELECT status' in sql
                           else [(row[1],)] if 'count(*)' in sql else row[2])
        cursor = mock.MagicMock()
        cursor.execute.side_effect = execute
        cursor.fetchone.side_effect = lambda: self.answer[0] if self.answer else None
        cursor.fetchall.side_effect = lambda: self.answer
        connections = mock.MagicMock()
        connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = cursor
        meta = {'event_service': {'input_offset': offset}}
        with mock.patch('django.db.connections', connections):
            return credited_spans([SimpleNamespace(jedi_task_id=n, metadata=meta) for n in numbers])

    def test_what_panda_credits(self):
        with mock.patch('swf_epicprod.evgen_es.LFN_PREFIX', 'group.EIC.esinput.'):
            self.assertEqual(self.credit(1, offset=100), {1: {71: {'a': [(101, 110)]}, 72: {'a': [(111, 120)]}}})
        # The rows of a done and of an aborted task are gone after three days.
        self.assertEqual(self.credit(2, 3, 4), {2: {None: {'a': [(1, 50)]}}, 3: None, 4: {}})
        for number, said in ((5, 'its credit cannot be read'), (9, 'is not in PanDA')):
            with self.assertRaisesRegex(ValueError, said):
                self.credit(number)


class FatalSpans(unittest.TestCase):

    def test_what_panda_holds_as_fatal(self):
        cursor, connections = mock.MagicMock(), mock.MagicMock()
        cursor.fetchall.side_effect = [[('group.EIC.esinput.a', 1, 10), ('a', 31, 40)], []]
        connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = cursor
        sent = [SimpleNamespace(jedi_task_id=n, metadata={'event_service': {'input_offset': 100}}) for n in (1, 2)]
        with mock.patch('django.db.connections', connections), \
                mock.patch('swf_epicprod.evgen_es.LFN_PREFIX', 'group.EIC.esinput.'):
            self.assertEqual(earlier_tries.fatal_spans(sent), {1: {'a': [(101, 110), (131, 140)]}, 2: {}})
        self.assertEqual([c.args[1] for c in cursor.execute.call_args_list], [[1, 8], [2, 8]])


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
