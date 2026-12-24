"""The time limit on the upload (docs/EPICPROD_PAYLOAD.md item 32): an
upload blocked in C is stopped at the limit, a failure keeps its own
reason, and the job script stashes on the limit's exit. No catalog."""
import ctypes
import logging
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

PAYLOAD = os.path.join(os.path.dirname(__file__), '..', 'swf_epicprod', 'payload')
sys.path.insert(0, PAYLOAD)
import register_to_rucio as reg  # noqa: E402

LOG = logging.getLogger('test_upload_limit')


class UploadLimitTest(unittest.TestCase):
    def upload(self, limit, act):
        client = mock.Mock()
        client.return_value.upload.side_effect = act
        with mock.patch.object(reg.tokens, 'rucio_client'), \
                mock.patch.object(reg, 'UploadClient', client):
            return reg.upload_within([{'did_name': '/a/b'}], limit, LOG)

    def test_an_upload_blocked_in_c_is_stopped_at_the_limit(self):
        libc = ctypes.PyDLL(None)      # holds the interpreter lock, as a blocked library can
        started = time.monotonic()
        with self.assertRaisesRegex(reg.UploadLimit, 'limit of 1 s'):
            self.upload(1, lambda items: libc.sleep(30))
        self.assertLess(time.monotonic() - started, 5)

    def test_an_upload_inside_the_limit_returns(self):
        self.assertIsNone(self.upload(20, lambda items: None))
        self.assertIsNone(self.upload(0, lambda items: None))

    def test_a_failure_keeps_its_own_reason(self):
        def refuse(items):
            raise ValueError('the door refused')
        with self.assertRaisesRegex(RuntimeError, 'ValueError: the door refused'):
            self.upload(20, refuse)

    def test_a_process_that_dies_is_a_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'exit code -9'):
            self.upload(20, lambda items: os.kill(os.getpid(), 9))

    def test_the_setting(self):
        for value, limit in ((None, 600), ('', 600), ('45', 45), ('0', 0), ('soon', 600)):
            env = {} if value is None else {'EPICPROD_SWITCH_UPLOAD_LIMIT_S': value}
            with mock.patch.dict(os.environ, env):
                if value is None:
                    os.environ.pop('EPICPROD_SWITCH_UPLOAD_LIMIT_S', None)
                self.assertEqual(reg.upload_limit_s(), limit, value)

    def test_the_job_script_names_the_limit(self):
        with open(os.path.join(PAYLOAD, 'run.sh')) as f:
            text = f.read()
        start = text.index('registration_failure() {')
        function = text[start:text.index('\n}\n', start) + 3]
        def says(rc):
            return subprocess.run(['bash', '-c', f'{function}registration_failure {rc}'],
                                  capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(says(reg.UPLOAD_LIMIT_EXIT), 'JLab upload stopped at its limit of 600 s')
        self.assertEqual(says(1), 'JLab registration failed (exit 1)')


if __name__ == '__main__':
    unittest.main()
