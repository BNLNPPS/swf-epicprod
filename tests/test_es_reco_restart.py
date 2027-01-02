"""A pool member past its memory limit is ended after its reply and started
afresh by the next request (payload es/reco_pool.py)."""
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'swf_epicprod/payload/es'))
import reco_pool  # noqa: E402


class RecoRestart(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.alive, self.started, self.killed, self.used = set(), [], [], {}

    def start(self, pool, member, compact, startup_s):
        pid = 1000 + len(self.started)
        self.started.append(member)
        self.alive.add(pid)
        return {'member': member, 'pid': pid, 'socket': 's', 'compact': compact,
                'initialization_started_at': 0, 'initialized_at': 1, 'requests': 0}

    def kill(self, pid, sig):
        self.killed.append((pid, sig))
        self.alive.discard(pid)

    def ask(self, mb, members=1, prefer=0, **env):
        used = mb and {'rss_kb': mb * 1000 + 300000, 'anon_kb': mb * 1000}
        with patch.dict(os.environ, {'EPICPROD_SWITCH_ES_RECO_POOL': str(members), **env}), \
                patch.object(reco_pool, 'start', self.start), \
                patch.object(reco_pool, 'running', lambda pid, sock: pid in self.alive), \
                patch.object(reco_pool, 'memory', lambda pid: used), \
                patch.object(reco_pool.zmq_request, 'request', lambda *a: {'status': 'completed'}), \
                patch.object(reco_pool.os, 'killpg', self.kill):
            return reco_pool.request(self.dir.name, {}, 'xml', prefer=prefer)

    def test_off_by_default(self):
        self.ask(9000)
        self.assertEqual(self.killed, [])

    def test_restarted_past_the_limit_only(self):
        on = {'EPICPROD_SWITCH_ES_RECO_RESTART_MB': '4000'}
        self.assertNotIn('ended_at_mb', self.ask(3900, **on)['pool'])
        self.assertEqual(self.killed, [])
        reply = self.ask(4100, **on)
        self.assertEqual((reply['status'], reply['pool']['ended_at_mb']), ('completed', 4100))
        self.assertEqual(self.killed, [(1000, signal.SIGKILL)])
        fresh = self.ask(3000, **on)['pool']
        self.assertTrue(fresh['started'])
        self.assertIn('was ended at 4100 MB', fresh['restarted'])
        self.assertNotIn('ended_at_mb', fresh)

    def test_members_restart_one_at_a_time(self):
        on = {'EPICPROD_SWITCH_ES_RECO_RESTART_MB': '4000'}
        self.ask(4100, members=2, prefer=0, **on)
        self.assertNotIn('ended_at_mb', self.ask(4100, members=2, prefer=1, **on)['pool'])
        with patch.object(reco_pool, 'RESTART_GAP_S', 0):
            self.assertIn('ended_at_mb', self.ask(4100, members=2, prefer=1, **on)['pool'])

    def test_memory_read_without_smaps(self):
        # A slot's container is refused the smaps_rollup of a member another
        # slot started; the limit is checked all the same.
        whole = reco_pool.memory(os.getpid())
        self.assertGreater(whole['pss_kb'], 0)
        real = open

        def refused(path, *a, **k):
            if str(path).endswith('smaps_rollup'):
                raise PermissionError(13, 'Permission denied', path)
            return real(path, *a, **k)
        with patch('builtins.open', refused):
            part = reco_pool.memory(os.getpid())
        self.assertEqual(set(part), {'rss_kb', 'anon_kb'})
        self.assertGreater(part['rss_kb'], part['anon_kb'])
        self.assertGreater(part['anon_kb'], 0)

    def test_memory_of_a_process_that_is_gone(self):
        self.assertIsNone(reco_pool.memory(2 ** 22 + 1))
        on = {'EPICPROD_SWITCH_ES_RECO_RESTART_MB': '4000'}
        self.assertNotIn('ended_at_mb', self.ask(None, **on)['pool'])
        self.assertEqual(self.killed, [])


if __name__ == '__main__':
    unittest.main()
