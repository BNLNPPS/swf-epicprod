"""es_close.sh registers nothing once PanDA has closed the job (tokens.py
job-open, exit 6), and registers when the job is open, when PanDA gives no
answer, and outside PanDA. The payload's other files are stubs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

CLOSE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'swf_epicprod', 'payload', 'es', 'es_close.sh')


@unittest.skipUnless(shutil.which('jq'), 'es_close.sh needs jq')
class JobOpenTest(unittest.TestCase):
    def close(self, job_open_exit, pandaid='7'):
        with tempfile.TemporaryDirectory() as d:
            def put(name, text):
                path = os.path.join(d, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w') as f:
                    f.write(text)
                return path
            os.makedirs(os.path.join(d, 'payload/es'))
            shutil.copy(CLOSE, os.path.join(d, 'payload/es/es_close.sh'))
            put('payload/grid_env.sh', '')
            put('payload/test_jlab_unreachable.sh', '')
            put('payload/rucio_auth.sh', 'rucio_auth() { :; }\n')
            put('payload/tokens.py', f'import sys; open({d + "/asked"!r}, "a").write(" ".join(sys.argv[1:])); '
                                     f'sys.exit({job_open_exit})\n')
            put('payload/validate_rootfile.py', 'import sys; open(sys.argv[3], "w").write("5")\n')
            put('payload/register_to_rucio.py', f'open({d + "/registered"!r}, "w").close()\n')
            os.makedirs(os.path.join(d, 'bin'))
            for name in ('python', 'python3'):
                os.symlink(sys.executable, os.path.join(d, 'bin', name))
            handoff = put('unit/handoff.json', json.dumps({'file': put('unit/reco.root', 'x'), 'events': 5, 'dataset': '/D',
                                                           'rse': 'R', 'metadata': {}}))
            env = dict(os.environ, PATH=os.path.join(d, 'bin') + ':' + os.environ['PATH'], PANDAID=pandaid)
            done = subprocess.run(['bash', os.path.join(d, 'payload/es/es_close.sh'), os.path.join(d, 'close'), 'out.root',
                                   handoff], cwd=d, env=env, capture_output=True, text=True, timeout=60)
            with open(os.path.join(d, 'close/close.json')) as f:
                outcome = json.load(f)['outcome']
            return (done.returncode, outcome, os.path.exists(os.path.join(d, 'registered')),
                    os.path.exists(os.path.join(d, 'asked')))

    def test_a_closed_job_registers_nothing(self):
        self.assertEqual(self.close(6), (6, 'job_closed', False, True))

    def test_an_open_job_or_no_answer_registers(self):
        self.assertEqual(self.close(0), (0, 'registered', True, True))
        self.assertEqual(self.close(1), (0, 'registered', True, True))

    def test_outside_panda_nothing_is_asked(self):
        self.assertEqual(self.close(6, pandaid=''), (0, 'registered', True, False))


if __name__ == '__main__':
    unittest.main()
