"""run.sh registers nothing for a job PanDA has closed (exit 93), and goes on
when the job is open, when PanDA gives no answer, and outside PanDA."""
import os
import subprocess
import tempfile
import unittest

RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'swf_epicprod', 'payload', 'run.sh')


class RefuseIfClosedTest(unittest.TestCase):
    def setUp(self):
        with open(RUN) as f:
            self.text = f.read()

    def run_with(self, job_open_exit, pandaid='7'):
        function = self.text[self.text.index('refuse_if_closed() {'):]
        function = function[:function.index('\n}\n') + 3]
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'python'), 'w') as f:
                f.write(f'#!/bin/bash\nexit {job_open_exit}\n')
            os.chmod(os.path.join(d, 'python'), 0o755)
            script = ('set -eE\ntrap "exit 1" ERR\nstage() { echo "stage $*"; }\n' + function +
                      '\nrefuse_if_closed RECO\necho registering\n')
            return subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                  env={'PATH': d + ':/usr/bin:/bin', 'PANDAID': pandaid, 'SCRIPT_DIR': d})

    def test_only_a_closed_job_is_stopped(self):
        closed = self.run_with(6)
        self.assertEqual(closed.returncode, 93)
        self.assertIn('stage registration fail RECO: PanDA has closed the job', closed.stdout)
        for exit_code, pandaid in ((0, '7'), (1, '7'), (6, '')):
            done = self.run_with(exit_code, pandaid)
            self.assertEqual((done.returncode, done.stdout.strip()), (0, 'registering'), done.stderr)

    def test_both_levels_ask_before_they_register(self):
        for level, call in (('FULL', 'monitor registration_full '), ('RECO', 'monitor registration_reco ')):
            asked = self.text.index(f'\n    refuse_if_closed {level}\n')
            self.assertLess(asked, self.text.index(call))


if __name__ == '__main__':
    unittest.main()
