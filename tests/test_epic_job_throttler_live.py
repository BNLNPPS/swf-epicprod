"""The ePIC job throttler on live job counts: the count itself, the ledger
of passes in progress with real generator processes, and the JEDI-facing
engine in its three COUNTS modes over stand-ins for the PanDA modules."""
import importlib
import json
import multiprocessing
import os
import sys
import tempfile
import time
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import swf_epicprod.jedi.epic_job_throttler as ejt
from swf_epicprod.jedi.epic_job_throttler import PassLedger, SiteReading, readings_from_stats

FORK = multiprocessing.get_context('fork')


def queue(vo='epic', number=4, name='test', share=False):
    return SimpleNamespace(VO=vo, queue_id=number, queue_name=name, queue_type=name, is_global_share=share)


def task_buffer(rows, peer=queue('wlcg', 1)):
    """A task buffer whose job tables hold ``rows`` (a list, or a function
    returning one)."""
    tb = Mock()
    tb.getWorkQueueMap.return_value.getQueueByName.return_value = peer
    tb.querySQL.side_effect = lambda sql, variables: rows() if callable(rows) else rows
    return tb


class LiveStatisticsTest(unittest.TestCase):
    def test_both_vos_and_both_tables_in_one_statement(self):
        tb = task_buffer([('GREX', 'activated', 1)])
        self.assertEqual(ejt.live_statistics(tb, queue()), {'GREX': {'any': {'activated': 1}}})
        (sql, variables), _ = tb.querySQL.call_args
        self.assertEqual(tb.querySQL.call_count, 1)
        self.assertIn('jobsDefined4', sql)
        self.assertIn('jobsActive4', sql)
        self.assertEqual(variables, {':vo0': 'epic', ':queue0': 4, ':vo1': 'wlcg', ':queue1': 1})

    def test_a_site_in_both_tables_is_summed(self):
        tb = task_buffer([('OSG', 'defined', 3), ('OSG', 'activated', 4), ('OSG', 'activated', 1)])
        self.assertEqual(ejt.live_statistics(tb, queue()), {'OSG': {'any': {'activated': 8}}})

    def test_every_status_not_on_a_slot_or_past_it_is_queued(self):
        rows = [('OSG', s, 1) for s in ('defined', 'assigned', 'activated', 'pending', 'throttled', 'sent', 'new-one')]
        rows += [('OSG', 'running', 5), ('OSG', 'starting', 2), ('OSG', 'holding', 9), ('OSG', 'transferring', 9)]
        r = readings_from_stats(ejt.live_statistics(task_buffer(rows), queue()), 'SCORE', {})[0]
        self.assertEqual((r.queued, r.running), (7, 7))

    def test_a_failed_read_is_not_an_empty_queue(self):
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            ejt.live_statistics(task_buffer(lambda: None), queue())
        with self.assertRaisesRegex(ValueError, 'missing equivalent'):
            ejt.live_statistics(task_buffer([], peer=None), queue())
        with self.assertRaisesRegex(ValueError, 'global share'):
            ejt.live_statistics(task_buffer([], peer=queue('wlcg', 1, share=True)), queue(share=True))


class PassLedgerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'passes.json')
        PassLedger._open.clear()

    def ask(self, queued=0, end=True, counted_at=None, limit=2000):
        ledger = PassLedger(self.path)
        if end:
            ledger.end_pass()
        counted_at = time.time() if counted_at is None else counted_at
        reading = SiteReading('OSG', not_run=queued, nqueuelimit=limit)
        return ledger.reserve([reading], scope='q', counted_at=counted_at, exclusion_honored=True), reading.granted

    def elsewhere(self, work):
        """Run ``work`` in a generator process of its own; it stays alive
        until the returned event is set."""
        done, leave = FORK.Event(), FORK.Event()

        def body():
            work()
            done.set()
            leave.wait(20)
        p = FORK.Process(target=body)
        p.start()
        self.addCleanup(lambda: (leave.set(), p.join(5)))
        self.assertTrue(done.wait(10))
        return p, leave

    def test_passes_that_make_nothing_never_close_the_queue(self):
        # The BNL test queue, 2026-12-21: 4 jobs queued, held for 13 of 14 minutes.
        for _ in range(50):
            decision, granted = self.ask(queued=4)
            self.assertFalse(decision.throttled)
            self.assertEqual(granted, 0)

    def test_a_pass_in_progress_elsewhere_is_counted_until_it_ends(self):
        _, leave = self.elsewhere(lambda: self.ask())
        self.assertEqual(self.ask()[1], 300)

    def test_a_count_begun_before_a_pass_ended_still_carries_it(self):
        began = time.time()

        def one_pass():
            self.ask()
            PassLedger(self.path).end_pass()
        self.elsewhere(one_pass)
        self.assertEqual(self.ask(counted_at=began)[1], 300)
        PassLedger(self.path).end_pass()
        self.assertEqual(self.ask()[1], 0)

    def test_a_dead_process_ends_its_pass_once_even_while_refused(self):
        p, leave = self.elsewhere(lambda: self.ask(limit=300))
        self.assertTrue(self.ask(limit=300)[0].throttled)
        leave.set()
        p.join(5)
        self.assertTrue(self.ask(limit=300)[0].throttled)   # ended at this question
        self.assertFalse(self.ask(limit=300)[0].throttled)

    def test_a_pass_longer_than_the_generators_wait_is_counted_on(self):
        self.ask()
        real = time.time
        with patch.object(ejt.time, 'time', lambda: real() + ejt.PASS_JOIN_S + 1):
            decision, granted = self.ask(counted_at=real() + ejt.PASS_JOIN_S + 1)
            self.assertEqual(granted, 300)

    def test_a_garbled_file_raises(self):
        with open(self.path, 'w') as fh:
            fh.write('{not json')
        with self.assertRaises(ValueError):
            self.ask()

    def test_four_generators_cannot_flood_a_queue(self):
        # Every generator asks as fast as it can and fills its whole
        # allowance late in its pass; nothing leaves the queue.
        made = FORK.Value('i', 0)
        peak = FORK.Value('i', 0)

        def generator(seed):
            until = time.time() + 3
            while time.time() < until:
                ledger = PassLedger(self.path)
                ledger.end_pass()
                counted_at = time.time()
                r = SiteReading('OSG', not_run=made.value, nqueuelimit=2000)
                d = ledger.reserve([r], scope='q', counted_at=counted_at, exclusion_honored=True)
                if not d.throttled:
                    time.sleep(0.01 * seed)
                    with made.get_lock():
                        made.value += d.max_num_jobs
                        peak.value = max(peak.value, made.value)
        workers = [FORK.Process(target=generator, args=(i + 1,)) for i in range(4)]
        [w.start() for w in workers]
        [w.join(20) for w in workers]
        self.assertEqual(peak.value, 2000)


def engine_module():
    """The engine imported over stand-ins for pandacommon and pandajedi."""
    def module(name, **names):
        m = types.ModuleType(name)
        m.__dict__.update(names)
        return m

    class Base:
        def __init__(self, tb):
            self.taskBufferIF = tb
            self.retTmpError, self.retThrottled, self.retUnThrottled = ('failed', True), ('ok', True), ('ok', False)

        def refresh(self):
            self.maxNumJobs = None

        def setMaxNumJobs(self, n):
            self.maxNumJobs = n

    class Buffer:
        def getTasksToBeProcessed_JEDI(self, excluded_sites=None):
            pass
    log = Mock()
    fakes = {
        'pandacommon': module('pandacommon'), 'pandacommon.pandalogger': module('pandacommon.pandalogger'),
        'pandacommon.pandalogger.PandaLogger': module('x', PandaLogger=Mock()),
        'pandajedi': module('pandajedi'), 'pandajedi.jedicore': module('pandajedi.jedicore'),
        'pandajedi.jedithrottle': module('pandajedi.jedithrottle'),
        'pandajedi.jedicore.JediTaskBuffer': module('x', JediTaskBuffer=Buffer),
        'pandajedi.jediconfig': module('x', jedi_config=SimpleNamespace(
            jobgen=SimpleNamespace(lockProcess='wlcg|epic:any:any:any'))),
        'pandajedi.jedicore.MsgWrapper': module('x', MsgWrapper=lambda logger: log),
        'pandajedi.jedithrottle.JobThrottlerBase': module('x', JobThrottlerBase=Base),
    }
    sys.modules.pop('swf_epicprod.jedi.EpicProdJobThrottler', None)
    with patch.dict(sys.modules, fakes):
        return importlib.import_module('swf_epicprod.jedi.EpicProdJobThrottler'), log


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        PassLedger._open.clear()
        self.module, self.log = engine_module()
        self.addCleanup(sys.modules.pop, 'swf_epicprod.jedi.EpicProdJobThrottler', None)
        self.log.reset_mock()
        self.config = {'MODE': 'throttle'}
        self.rows = [('GREX', 'activated', 1)]
        self.tb = task_buffer(lambda: self.rows)
        self.tb.getConfigValue.side_effect = lambda comp, key, app, vo: self.config.get(key) if vo == 'epic' else None
        self.tb.getJobStatisticsByResourceTypeSite.side_effect = lambda q: (
            True, {'GREX': {'SCORE': {'activated': 1}}} if q.VO == 'epic' else {})
        with patch.object(self.module, 'ledger_path',
                          lambda name='grants.json': os.path.join(self.dir.name, name)):
            self.engine = self.module.EpicProdJobThrottler(self.tb)

    def ask(self, times=1):
        return [self.engine.toBeThrottled('epic', 'test', None, queue(), 'SCORE') for _ in range(times)]

    def lines(self, word):
        return [c.args[0] for m in (self.log.info, self.log.error) for c in m.call_args_list if word in c.args[0]]

    def test_cached_is_the_default_and_never_counts_live(self):
        answers = self.ask(30)
        self.assertIn(('ok', True), answers)        # the fault: empty passes close the queue
        self.tb.querySQL.assert_not_called()

    def test_live_stays_open_while_passes_make_nothing(self):
        self.config['COUNTS'] = 'live'
        self.assertEqual(set(self.ask(30)), {('ok', False)})
        self.assertEqual(self.engine.maxNumJobs, 300)
        self.tb.getJobStatisticsByResourceTypeSite.assert_not_called()
        self.assertEqual(len(self.lines('REGULATION_OK')), 30)

    def test_live_refuses_a_full_queue_and_holds_on_a_failed_count(self):
        self.config['COUNTS'] = 'live'
        self.rows = [('GREX', 'activated', 2500)]
        self.ask()
        self.assertEqual(self.engine.excluded_sites, ['GREX'])
        self.rows = None
        self.assertEqual(self.ask(), [('failed', True)])

    def test_compare_answers_as_cached_and_logs_the_difference(self):
        plain = self.ask(30)
        os.unlink(os.path.join(self.dir.name, 'grants.json'))
        self.engine._config_kept.clear()
        self.config['COUNTS'] = 'compare'
        self.assertEqual(self.ask(30), plain)
        said = self.lines(' LIVE ')
        self.assertEqual(len(said), 30)
        self.assertTrue(any("LIVE PASS 300 excluded=[] | cached SKIP excluded=['GREX'] | DIFFERS" in line
                            for line in said))
        self.assertIn('GREX=1+0/0', said[-1])

    def test_a_failed_comparison_changes_no_answer(self):
        self.config['COUNTS'] = 'compare'
        self.rows = None
        self.assertEqual(self.ask(), [('ok', False)])
        self.assertTrue(self.lines('decision unaffected'))
        with open(os.path.join(self.dir.name, ejt.PASSES_NAME), 'w') as fh:
            json.dump([], fh)
        self.rows = [('GREX', 'activated', 1)]
        self.assertEqual(self.ask(), [('ok', False)])

    def test_a_mistyped_setting_falls_back_to_cached(self):
        self.config['COUNTS'] = 'lvie'
        self.assertEqual(self.ask(), [('ok', False)])
        self.tb.querySQL.assert_not_called()
        self.assertTrue(self.lines('using cached'))


if __name__ == '__main__':
    unittest.main()
