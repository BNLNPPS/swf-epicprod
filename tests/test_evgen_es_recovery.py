"""The recovery script (scripts/evgen-es-recovery.py): what it submits, what
it says, and when it stops. No database, no PanDA."""
import contextlib
import importlib.util
import io
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from pcs import services

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts', 'evgen-es-recovery.py')
SEGMENTS = [{'input_files': ['a'], 'input_offset': 1200, 'events': 50}, {'input_files': ['b'], 'input_offset': 0, 'events': 1000}]


class Recovery(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('evgen_es_recovery', PATH)
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)

    def run_it(self, *argv, found=None, free=True, submit=None, spec=None, task=None):
        """(what it printed, the message it stopped with)."""
        tool, out, stopped = self.tool, io.StringIO(), ''
        found = SimpleNamespace(**{**dict(taken={}, given={}, open=[], owed={}, lost=[], doubt={}, unexplained=[],
                                          unsent=[], unlisted=[], fatal={}), **(found or {})})
        self.submit = submit or mock.Mock(side_effect=lambda **k: SimpleNamespace(task_name='t.try4'))
        cursor = mock.MagicMock()
        cursor.fetchone.return_value = (free,)
        connection = mock.MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        with mock.patch('sys.argv', ['x', *argv]), mock.patch.object(tool, 'connection', connection), \
                mock.patch.object(tool.ProdTask.objects, 'get', **(task or {'return_value': SimpleNamespace(name='t', pk=5)})), \
                mock.patch.object(tool, 'spans_taken', return_value=found) as self.taken, \
                mock.patch.object(tool.evgen_es, 'recovery', return_value=list(SEGMENTS)), \
                mock.patch.object(tool, 'build_evgen_task_params', **(spec or {'return_value': {'nEvents': 5}})), \
                mock.patch('pcs.commands.pinned_site', return_value='X'), \
                mock.patch.object(services, 'prodtask_submit_tail', self.submit), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                tool.main()
            except SystemExit as exc:
                stopped = str(exc)
        self.locks = [c.args[1] for c in cursor.execute.call_args_list]
        return out.getvalue(), stopped

    def sent(self):
        return [(c.kwargs['event_service']['input_files'][0], c.kwargs['changed_by']) for c in self.submit.call_args_list]

    def test_it_submits_only_when_told_who_and_why(self):
        for argv in ([], ['--dry-run', '--by', 'x', '--reason', 'r'], ['--remake'], ['--fatal']):
            said, stopped = self.run_it('t', *argv)
            self.assertEqual((self.sent(), self.locks, stopped), ([], [], ''))
            self.assertIn('t: 2 segments to read, 1,050 events', said)
            self.assertEqual(self.taken.call_args.kwargs, {'remake': '--remake' in argv, 'fatal': '--fatal' in argv})
        self.assertIn('--by needs --reason', self.run_it('t', '--by', 'x')[0])
        said, _ = self.run_it('t', '--by', 'x', '--reason', 'r')
        self.assertEqual((self.sent(), self.locks), ([('a', 'x'), ('b', 'x')], [[self.tool.LOCK, 5]]))
        self.assertIn('a from 1,200, 50 events: queued as t.try4; reason: r', said)

    def test_which_segments(self):
        who = ('--by', 'x', '--reason', 'r')
        for argv, sent in ((('--only', 'a:1,200'), ['a']), (('--only', 'a:1200'), ['a']), (('--only', 'b:0'), ['b']),
                           (('--limit', '1'), ['a']), (('--limit', '5'), ['a', 'b'])):
            self.run_it('t', *who, *argv)
            self.assertEqual([name for name, _by in self.sent()], sent, argv)
        self.assertIn('no pending segment a:7', self.run_it('t', *who, '--only', 'a:7')[1])
        for argv in (('--limit', '0'), ('--limit', '-1'), ('--limit', 'x'), ('--only', 'a'), ('--only', 'a:x'), ('--only', ':5')):
            self.assertEqual((self.run_it('t', *who, *argv)[1], self.sent()), ('2', []), argv)

    def test_one_run_at_a_time(self):
        _said, stopped = self.run_it('t', '--by', 'x', '--reason', 'r', free=False)
        self.assertIn('another run is submitting', stopped)
        self.assertEqual((self.sent(), self.taken.call_count), ([], 0))

    def test_what_it_says(self):
        found = dict(given={'a': [(1, 10)]}, open=[(2, 40002, None), (3, None, datetime(2026, 12, 25, 6, 5))],
                     owed={'a': [(11, 30)]}, lost=['/RECO/x/f0'], doubt={'a': [(21, 60)]},
                     unexplained=[('/RECO/x/f1', 1, 71), ('/RECO/x/f2', 2, None)], unsent=[4], unlisted=[1])
        said, _ = self.run_it('t', found=found)
        for line in ('left out: 10 events given to attempts', 'try 2: PanDA task 40002', 'try 3: not in PanDA, made 2026-12-25 06:05 UTC',
                     'left out: 20 events made whose file is not there (--remake takes them', 'a events 11 to 30', 'of /RECO/x/f0',
                     'left out: 40 events that may be in 2 files', 'try 1, job 71: /RECO/x/f1', 'try 2, job unknown: /RECO/x/f2',
                     'never reached PanDA, nothing left out: tries 4', 'aborted tries 1:'):
            self.assertIn(line, said)
        said, _ = self.run_it('t', '--remake', found=found)
        self.assertIn('taken: 20 events made whose file is not there, but for 10 that may be in the files below', said)
        self.assertNotIn('failed the same way', said)
        for argv, line in (((), 'left out: 10 events that failed the same way every time (--fatal takes them'),
                           (('--fatal',), 'taken: 10 events that failed the same way every time\n')):
            said, _ = self.run_it('t', *argv, found=dict(fatal={'a': [(101, 110)]}))
            self.assertIn(line, said)
            self.assertIn('a events 101 to 110', said)
        found = dict(owed={'a': [(n, n) for n in range(1, 99, 2)]})
        self.assertIn('and 29 more', self.run_it('t', found=found)[0])

    def test_when_something_fails(self):
        missing = {'side_effect': self.tool.ProdTask.DoesNotExist}
        self.assertEqual(self.run_it('t', task=missing)[1], 't: no such task')
        self.assertEqual(self.run_it('t', spec={'side_effect': ValueError('no events per job')})[1], 't: no events per job')
        half = mock.Mock(side_effect=[SimpleNamespace(task_name='t.try4'), services.ServiceError('queue unreachable')])
        _said, stopped = self.run_it('t', '--by', 'x', '--reason', 'r', submit=half)
        self.assertIn('b from 0, 1,000 events: not queued: queue unreachable\n1 segments were queued before it', stopped)


class Resend(unittest.TestCase):
    """An attempt queued again is on its way to PanDA, not one that failed to
    get there."""

    def test_the_mark_of_the_failed_submission(self):
        for error in (None, services.ServiceError('unreachable', status=503)):
            marks = []
            attempt = SimpleNamespace(prod_task_id=5, metadata={'tail_files': ['a']}, jedi_task_id=None, site='X',
                                      task_name='t.try2', status_snapshot='submit_failed', save=mock.Mock())
            with mock.patch.object(services, 'refuse_closed_queue'), \
                    mock.patch.object(services, '_queue_tail_submission',
                                      side_effect=lambda _t, a: marks.append(a.status_snapshot) or self.fail_with(error)):
                with contextlib.nullcontext() if error is None else self.assertRaises(services.ServiceError):
                    services.prodtask_resend_tail(task=SimpleNamespace(pk=5, name='t'), panda_tasks=attempt)
            self.assertEqual((marks, attempt.status_snapshot), ([''], 'submit_failed' if error else ''))
            self.assertIn('status_snapshot', attempt.save.call_args.kwargs['update_fields'])

    @staticmethod
    def fail_with(error):
        if error is not None:
            raise error


if __name__ == '__main__':
    unittest.main()
