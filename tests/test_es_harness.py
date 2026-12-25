"""The node harness's unit cutting (payload es/es_harness.py): the pool
over a feed, blocks of K single-event ranges cut when whole, partial
blocks at the end, one range per unit without K.

Plain unittest over the payload files; no pilot, no container.
"""
import json
import os
import random
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'swf_epicprod', 'payload', 'es'))

import es_harness as h  # noqa: E402


def ranges(events, lfn='f'):
    return [{'eventRangeID': f'r-{e}', 'startEvent': e, 'lastEvent': e, 'LFN': lfn} for e in events]


class TestStreamingStart(unittest.TestCase):
    def test_initial_cohort_waits_for_all_slots_then_releases_together(self):
        class Slot:
            def __init__(self):
                self.spec = None
                self.at = None

            def free(self):
                return self.spec is None

            def give(self, spec):
                self.spec, self.at = spec, time.monotonic()

        class Pool:
            exhausted = False

            def __init__(self):
                self.units = [ranges(range(1, 5))]

            def take_unit(self, *args, **kwargs):
                return self.units.pop(0) if self.units else []

            def want(self):
                pass

        pool, slots, buffered = Pool(), [Slot() for _ in range(4)], []
        self.assertFalse(h.dispatch_initial(slots, pool, buffered, 4, 4, 'p', 'steer', 's'))
        self.assertTrue(all(slot.spec is None for slot in slots))
        pool.units = [ranges(range(i, i + 4)) for i in (5, 9, 13)]
        self.assertTrue(h.dispatch_initial(slots, pool, buffered, 4, 4, 'p', 'steer', 's'))
        self.assertLess(max(s.at for s in slots) - min(s.at for s in slots), 0.05)
        self.assertEqual(sorted(r['startEvent'] for s in slots for r in s.spec['ranges']),
                         list(range(1, 17)))

    def test_free_slot_takes_a_partial_block_of_min_events(self):
        """A free slot starts on the contiguous run it has (at least min_events)."""
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges, feed.exhausted, feed.reports = ranges(range(1, 21)), False, []
        pool = h.Pool(feed, lookahead=20)
        time.sleep(0.3)
        feed.exhausted = False                   # more of the block is still "coming"
        unit = pool.take_unit(163, min_events=16)
        self.assertEqual([r['startEvent'] for r in unit][:2], [1, 2])
        self.assertGreaterEqual(len(unit), 16)
        self.assertEqual(pool.take_unit(163, min_events=0), [])   # without a minimum it waits for the block

    def test_the_short_rest_of_a_cut_block_does_not_block_the_pool(self):
        """Job 3618888: a streaming start took events 251-496 of block 251-500,
        and the 4-event rest held every slot idle until the file ran out."""
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges, feed.exhausted, feed.reports = ranges(range(1, 21)), False, []
        pool = h.Pool(feed, lookahead=20)
        time.sleep(0.3)
        feed.exhausted = False                   # more of the file is still "coming"
        with pool.lock:
            del pool.ranges[6:]                  # events 1-6 in, 7-10 not yet
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=4)], list(range(1, 7)))
        with pool.lock:
            pool.ranges = ranges(range(7, 21))
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=16)], [7, 8, 9, 10])
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=16)], list(range(11, 21)))


class TestNoHeadOfLine(unittest.TestCase):
    def _pool(self, events):
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges, feed.exhausted, feed.reports = ranges(events), False, []
        pool = h.Pool(feed, lookahead=len(events))
        time.sleep(0.3)
        feed.exhausted = False                   # more is still "coming"
        return pool

    def test_a_late_event_is_cut_when_the_rest_of_its_block_is_gone(self):
        """Job 3618931: event 5984 arrived after 5751-5983 and 5985-6000 were cut."""
        pool = self._pool([1, 2, 3, 4, 6, 7, 8, 9, 10])
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=3)], [1, 2, 3, 4])
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=3)], [6, 7, 8, 9, 10])
        with pool.lock:
            pool.ranges = ranges([5])
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=3)], [5])

    def test_a_run_that_must_wait_does_not_hold_up_the_runs_behind_it(self):
        pool = self._pool([1, 2] + list(range(11, 21)))
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=16)], list(range(11, 21)))
        self.assertEqual(pool.take_unit(10, min_events=16), [])      # 1-2 still wait for 3-10


class TestDrain(unittest.TestCase):
    def test_a_capped_unit_is_cut_at_once_and_its_rest_follows(self):
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges, feed.exhausted, feed.reports = ranges(range(1, 21)), False, []
        pool = h.Pool(feed, lookahead=20)
        time.sleep(0.3)
        feed.exhausted = False
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=16, max_events=3)], [1, 2, 3])
        self.assertEqual([r['startEvent'] for r in pool.take_unit(10, min_events=16)], list(range(4, 11)))

    def test_seconds_per_event_over_the_finished_units(self):
        self.assertIsNone(h.seconds_per_event([]))
        self.assertAlmostEqual(h.seconds_per_event([(16, 118.0), (250, 540.0)]), 658.0 / 266)


class TestLookahead(unittest.TestCase):
    def test_sparse_legacy_pool_drains_at_its_bound(self):
        """A one-slot five-event unit must not stall on ten shuffled ranges."""
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges = ranges([1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20])
        feed.exhausted, feed.reports = False, []
        pool = h.Pool(feed, lookahead=5)
        deadline = time.monotonic() + 3
        taken = []
        while time.monotonic() < deadline:
            unit = pool.take_unit(5, min_events=16)
            if unit:
                taken.extend(r['startEvent'] for r in unit)
            elif pool.exhausted and not len(pool):
                break
            else:
                pool.want()
                time.sleep(.01)
        feed.exhausted = True
        pool.thread.join(timeout=1)
        self.assertEqual(sorted(taken), list(range(1, 21)))

    def test_pool_stops_at_the_lookahead_until_wanted(self):
        """The pool holds at most the lookahead, so "No more events" is not
        drawn from the pilot at the start (job 3618786)."""
        feed = h.FileFeed.__new__(h.FileFeed)
        feed.ranges, feed.exhausted, feed.reports = ranges(range(1, 41)), False, []
        pool = h.Pool(feed, lookahead=10)
        time.sleep(0.3)
        self.assertEqual(len(pool), 10)
        self.assertFalse(feed.exhausted)
        self.assertEqual(len(pool.take_unit(5)), 5)
        time.sleep(0.3)
        self.assertEqual(len(pool), 10)          # refilled to the lookahead, no further
        pool.want()
        time.sleep(0.3)
        self.assertEqual(len(pool), 11)          # one more on demand
        taken = 16                               # 5 cut above, 11 pooled
        deadline = time.time() + 10
        while not pool.exhausted and time.time() < deadline:
            taken += len(pool.take_unit(5) or pool.want() or [])
            time.sleep(0.05)
        self.assertTrue(pool.exhausted)          # "No more events" only once all 40 were asked for


class SlowFeed(h.FileFeed):
    """A feed that hands one range per ask with a pause, as the pilot does."""

    def __init__(self, rs, pause=0.01):
        path = tempfile.mktemp()
        with open(path, 'w') as f:
            json.dump(rs, f)
        super().__init__(path)
        self.pause = pause

    def ask(self):
        time.sleep(self.pause)
        return super().ask()


def cut_all(pool, K, wait=2.0):
    """Every unit the pool yields until it is drained."""
    units, t0 = [], time.time()
    while time.time() - t0 < wait:
        m = pool.take_unit(K)
        if m:
            spec = h.unit_spec(m, K, 'p', 'x', 's')
            units.append((m[0]['startEvent'], m[-1]['lastEvent'], spec.get('block')))
        elif pool.exhausted and not len(pool):
            break
        else:
            time.sleep(0.01)
    return units


class PoolTests(unittest.TestCase):
    def test_blocks_cut_whole_from_a_shuffled_feed(self):
        ev = list(range(1, 21))
        random.seed(1)
        random.shuffle(ev)
        pool = h.Pool(SlowFeed(ranges(ev)))
        self.assertEqual(sorted(cut_all(pool, 5)), [(1, 5, 0), (6, 10, 1), (11, 15, 2), (16, 20, 3)])

    def test_a_block_waits_until_it_is_whole(self):
        # events 1..4 present, 5 still coming: block 0 is not cut yet
        feed = SlowFeed(ranges([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]), pause=0.2)
        pool = h.Pool(feed)
        time.sleep(0.95)                        # about four ranges in
        self.assertEqual(pool.take_unit(5), [])
        self.assertEqual(cut_all(pool, 5, wait=5), [(1, 5, 0), (6, 10, 1)])

    def test_a_block_missing_its_first_event_waits(self):
        # 2..5 in, 1 still coming: no unit until 1 arrives
        feed = SlowFeed(ranges([2, 3, 4, 5, 1, 6, 7, 8, 9, 10]), pause=0.15)
        pool = h.Pool(feed)
        time.sleep(0.7)                         # 2..5 in
        self.assertEqual(pool.take_unit(5), [])
        self.assertEqual(cut_all(pool, 5, wait=5), [(1, 5, 0), (6, 10, 1)])

    def test_partial_last_block_and_holes_cut_at_the_end(self):
        pool = h.Pool(SlowFeed(ranges([1, 2, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18])))
        self.assertEqual(sorted(cut_all(pool, 5)), [(1, 2, 0), (5, 5, 0), (6, 10, 1), (11, 15, 2), (16, 18, 3)])

    def test_one_range_per_unit_without_k(self):
        pool = h.Pool(SlowFeed([{'eventRangeID': 'b', 'startEvent': 6, 'lastEvent': 10, 'LFN': 'f'},
                                {'eventRangeID': 'a', 'startEvent': 1, 'lastEvent': 5, 'LFN': 'f'}]))
        units = cut_all(pool, 0)
        # a range is its own unit, taken as it arrives
        self.assertEqual(sorted(u[:2] for u in units), [(1, 5), (6, 10)])
        self.assertTrue(all(u[2] is None for u in units))

    def test_lfn_change_breaks_a_unit(self):
        pool = h.Pool(SlowFeed(ranges([1, 2]) + ranges([3, 4], lfn='g')))
        self.assertEqual([u[:2] for u in cut_all(pool, 5)], [(1, 2), (3, 4)])

    def test_unit_spec_names_the_block_and_carries_the_members(self):
        m = ranges([6, 7, 8, 9, 10])
        spec = h.unit_spec(m, 5, 'row/path', 'hepmc3.tree.root', 'stamp')
        self.assertEqual(spec['unit_id'], 'r-6')
        self.assertEqual((spec['range']['startEvent'], spec['range']['lastEvent']), (6, 10))
        self.assertEqual(spec['block'], 1)
        self.assertEqual(spec['unit_events'], 5)
        self.assertEqual(len(spec['ranges']), 5)



class AllocationDeadlineTest(unittest.TestCase):
    """The harness ends before the pilot's shutdown grace, not at the shutdown."""

    def run_harness(self, left_s):
        import subprocess
        import tempfile
        harness = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..',
                               'swf_epicprod', 'payload', 'es', 'es_harness.py')
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'features'))
            with open(os.path.join(d, 'features', 'shutdowntime'), 'w') as f:
                f.write(str(int(time.time() + left_s)))
            with open(os.path.join(d, 'x.csv'), 'w') as f:
                f.write('in.hepmc3.tree.root,hepmc3.tree.root,10,0000\n')
            with open(os.path.join(d, 'ranges'), 'w') as f:
                f.write('[]')
            env = dict(os.environ, MACHINEFEATURES=os.path.join(d, 'features'))
            return subprocess.run(
                [sys.executable, harness, '--work', os.path.join(d, 'work'), '--sandbox', d,
                 '--image', '/img', '--csv-base', 'x', '--stamp', 's', '--ranges-file',
                 os.path.join(d, 'ranges'), '--deadline-s', '14100', '--summary',
                 os.path.join(d, 'summary.json')],
                env=env, capture_output=True, text=True, timeout=60)

    def test_a_shutdown_inside_the_pilot_grace_leaves_no_harness_time(self):
        result = self.run_harness(700)
        self.assertEqual(result.returncode, 2, result.stderr[-500:] + result.stdout[-500:])
        self.assertIn('allocation deadline has already passed', result.stdout + result.stderr)


SLOT_STUB = """
import glob, json, os, sys, time
work = sys.argv[sys.argv.index('--work') + 1]
given = 0
while not os.path.exists(work + '/inbox/STOP'):
    for spec in sorted(glob.glob(work + '/inbox/*.unit.json')):
        uid = json.load(open(spec))['unit_id']
        os.remove(spec)
        given += 1
        if given > 1:
            time.sleep(300)                 # the unit in flight when the job is found closed
        out = work + '/outbox/' + uid
        os.makedirs(out)
        json.dump({}, open(out + '/handoff.json', 'w'))
        json.dump({'events': 1, 'wall_s': 1, 'handoff': {'name': 'n', 'events': 1,
                   'handoff_file': out + '/handoff.json'}}, open(out + '/unit.json', 'w'))
        open(out + '/done', 'w').close()
    time.sleep(.1)
"""


class ClosedJobTest(unittest.TestCase):
    """A close that finds its job closed by PanDA ends the job: nothing more
    runs, and the ranges, another job's by now, are not reported."""

    def ended(self, switches):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            for path, text in (
                    ('payload/es/es_slot.py', SLOT_STUB),
                    ('payload/es/es_close.sh', 'echo \'{"outcome": "job_closed", "message": "closed"}\' > "$1/close.json"; exit 6\n'),
                    # the container: the command alone, a process below it as in apptainer
                    ('bin/apptainer', '#!/bin/bash\nbash -c "${@: -1}"\nexit $?\n'),
                    ('x.csv', 'in.hepmc3.tree.root,hepmc3.tree.root,10,0000\n'),
                    ('ranges', json.dumps(ranges([1, 2, 3, 4])))):
                os.makedirs(os.path.dirname(os.path.join(d, path)), exist_ok=True)
                with open(os.path.join(d, path), 'w') as f:
                    f.write(text)
            os.chmod(os.path.join(d, 'bin/apptainer'), 0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith(('EPICPROD_', 'PANDAID', 'MACHINEFEATURES'))}
            env.update(switches, PATH=os.path.join(d, 'bin') + ':' + os.environ['PATH'])
            result = subprocess.run(
                [sys.executable, h.__file__, '--work', os.path.join(d, 'work'), '--sandbox', d, '--payload',
                 os.path.join(d, 'payload'), '--image', '/img', '--csv-base', 'x', '--stamp', 's', '--slots', '1',
                 '--close-s', '1', '--ranges-file', os.path.join(d, 'ranges'), '--deadline-s', '200',
                 '--margin-s', '20', '--summary', os.path.join(d, 'summary.json')],
                env=env, capture_output=True, text=True, timeout=90)
            left = subprocess.run(['pgrep', '-f', os.path.join(d, 'payload/es/es_slot.py')],
                                  capture_output=True, text=True).stdout.split()
            with open(os.path.join(d, 'summary.json')) as f:
                return result, json.load(f), left

    def test_the_job_ends_with_and_without_the_notice_switch(self):
        for switches in ({}, {'EPICPROD_SWITCH_ES_NOTICE': '1'}):
            with self.subTest(switches):
                result, summary, left = self.ended(switches)
                self.assertEqual(left, [], 'a slot outlived the job')
                self.assertIn('notice', summary, result.stdout[-1500:])
                self.assertEqual(len(summary['unshipped']), 1)
                self.assertEqual(len(summary['interrupted']), 1)
                self.assertEqual(summary['closes'][0]['outcome'], 'job_closed')
                self.assertNotIn('report: ', result.stdout)


class NodeLossTest(unittest.TestCase):
    """A controlled preemption takes the pilot and all under it at once."""

    def test_the_pilot_and_everything_under_it_are_killed(self):
        import subprocess
        es = os.path.join(HERE, '..', 'swf_epicprod', 'payload', 'es')
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'harness.py'), 'w') as f:
                f.write(f"import sys, subprocess; sys.path.insert(0, {es!r}); import es_harness\n"
                        "subprocess.Popen(['sleep', '60'])\n"
                        "es_harness.lose_node()\n")
            with open(os.path.join(d, 'pilot.py'), 'w') as f:
                f.write("import subprocess, sys, time\n"
                        f"subprocess.Popen([sys.executable, {os.path.join(d, 'harness.py')!r}])\n"
                        "time.sleep(60)\n")
            pilot = subprocess.Popen([sys.executable, os.path.join(d, 'pilot.py')])
            self.assertEqual(pilot.wait(timeout=30), -9)

    def test_the_pool_knows_when_it_holds_the_task_first_event(self):
        with tempfile.TemporaryDirectory() as d:
            for events, first in (([3, 1, 2], True), ([5, 6], False)):
                path = os.path.join(d, 'r.json')
                with open(path, 'w') as f:
                    json.dump(ranges(events), f)
                pool = h.Pool(h.FileFeed(path))
                pool.thread.join(5)
                self.assertEqual(pool.holds_first, first)


class CloseNameTest(unittest.TestCase):
    """The file a close registers: its job, its index, and a later try."""

    def name(self, **handoff):
        with tempfile.TemporaryDirectory() as work:
            args = SimpleNamespace(work=work, shared_work=work, sandbox=work, payload=work, own_sessions=False)
            unit = (0, 'u', {'handoff': dict({'name': 'run001', 'handoff_file': '/x'}, **handoff)}, [])
            with patch.dict(os.environ, {'PANDAID': '6789012'}), patch.object(h, 'container_command'), \
                    patch.object(h.subprocess, 'Popen', return_value=SimpleNamespace(pid=1)):
                return h.Close(44, args, [unit]).name

    def test_names(self):
        self.assertEqual(self.name(), 'run001.6789012.0044.eicrecon.edm4eic.root')
        self.assertEqual(self.name(**{'try': ''}), 'run001.6789012.0044.eicrecon.edm4eic.root')
        self.assertEqual(self.name(**{'try': '2'}), 'run001.6789012.0044.try2.eicrecon.edm4eic.root')


class WorkdirGuardTest(unittest.TestCase):
    """Units held before the pilot's work-directory limit kills the job."""

    def pilot(self, d, queuedata):
        with open(os.path.join(d, 'queuedata.json'), 'w') as f:
            json.dump(queuedata, f)
        job = os.path.join(d, 'PanDA_Pilot-42')
        os.makedirs(job)
        return job

    def fill(self, job, name, mb):
        with open(os.path.join(job, name), 'wb') as f:
            f.write(b'\0' * int(mb * 1024 * 1024))

    def test_the_limit_is_maxwdir_with_the_pilot_grace(self):
        with tempfile.TemporaryDirectory() as d:
            self.pilot(d, {'maxwdir': 150000})
            self.assertEqual(h.pilot_workdir_limit(d), int(150000 * 1024 * 1024 * 1.2))
        with tempfile.TemporaryDirectory() as d:
            self.pilot(d, {'Q': {'maxwdir': 100, 'params': {'pilot_maxwdir_grace': 50}}})
            self.assertEqual(h.pilot_workdir_limit(d), 150 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(h.pilot_workdir_limit(d))

    def test_holds_at_the_hold_level_and_resumes_under_the_resume_level(self):
        with tempfile.TemporaryDirectory() as d:
            job = self.pilot(d, {'maxwdir': 10, 'params': {'pilot_maxwdir_grace': 0}})
            env = {'PILOT_HOME': d, 'PANDAID': '42'}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                guard = h.WorkdirGuard.from_env()
            finally:
                for k, v in old.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            self.assertEqual(guard.job_dir, job)
            self.fill(job, 'a', 6)
            guard.measure()
            self.assertFalse(guard.held)
            self.fill(job, 'b', 1.5)
            os.symlink(os.path.join(job, 'a'), os.path.join(job, 'link'))   # not counted, as the pilot
            guard.measure()
            self.assertTrue(guard.held)
            os.remove(os.path.join(job, 'b'))
            guard.measure()
            self.assertTrue(guard.held, 'between the levels the hold stands')
            os.remove(os.path.join(job, 'a'))
            guard.measure()
            self.assertFalse(guard.held)
            self.assertEqual(guard.snapshot()['holds'], 1)

    def test_off_without_a_pilot(self):
        old = {k: os.environ.pop(k, None) for k in ('PILOT_HOME', 'PANDAID')}
        try:
            self.assertIsNone(h.WorkdirGuard.from_env())
        finally:
            os.environ.update({k: v for k, v in old.items() if v is not None})


if __name__ == '__main__':
    unittest.main()


class TestRecordOut(unittest.TestCase):
    """The record shipped off the node as it is made (es_record.py)."""

    def test_writes_the_snapshot_under_the_job_key_and_halts_for_good(self):
        import es_record as r
        sent = []
        orig = r.put_object
        r.put_object = lambda body, bucket, key, *a, **k: (sent.append((key, json.loads(body))), (True, ''))[1]
        env = {'PANDAID': '42', 'REPORT_OUT_BUCKET': 'b', 'REPORT_OUT_ACCESS_KEY_ID': 'k',
               'REPORT_OUT_SECRET_ACCESS_KEY': 's'}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            rec = r.RecordOut(lambda: {'done': [r.trim_unit({'unit_id': 'u', 'events': 3, 'handoff': {'x': 1},
                                                             'range': {'startEvent': 1, 'lastEvent': 3, 'LFN': 'f'}})]},
                              interval=0.05).start()
            time.sleep(0.2)
            rec.halt()
            time.sleep(0.1)
            n = len(sent)
            self.assertGreaterEqual(n, 1)
            key, body = sent[-1]
            self.assertEqual(key, 'reports/42/es.json')
            self.assertEqual(body['done'][0], {'unit_id': 'u', 'events': 3, 'range': {'startEvent': 1, 'lastEvent': 3}})
            self.assertIn('written_at', body)
            rec.nudge()
            time.sleep(0.1)
            self.assertEqual(len(sent), n)            # halted: nothing more leaves the node
        finally:
            r.put_object = orig
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_a_flush_writes_at_once_where_a_nudge_waits_out_the_spacing(self):
        import es_record as r
        sent = []
        orig = r.put_object
        r.put_object = lambda body, *a, **k: (sent.append(body), (True, ''))[1]
        env = {'PANDAID': '42', 'REPORT_OUT_BUCKET': 'b', 'REPORT_OUT_ACCESS_KEY_ID': 'k',
               'REPORT_OUT_SECRET_ACCESS_KEY': 's'}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            rec = r.RecordOut(lambda: {}, interval=3600).start()
            rec.nudge()
            time.sleep(0.3)
            self.assertEqual(len(sent), 0, 'a nudge joins the next write, a spacing away')
            rec.flush()
            time.sleep(0.3)
            self.assertEqual(len(sent), 1, 'a close that stood is written at once')
            rec.halt()
        finally:
            r.put_object = orig
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
