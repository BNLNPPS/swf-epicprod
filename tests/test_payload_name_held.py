"""An output name held by an attempt that died in its upload
(docs/EPICPROD_PAYLOAD.md, the delivered-output check): the retry works and
registers under a derived name. The registration script runs as the job runs
it, over a fake catalog and upload client."""
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PAYLOAD = os.path.join(os.path.dirname(__file__), '..', 'swf_epicprod', 'payload')
sys.path.insert(0, PAYLOAD)
import register_to_rucio as reg  # noqa: E402
from rucio.common.exception import DataIdentifierAlreadyExists  # noqa: E402

NAME = '/RECO/x/a.0001.eicrecon.edm4eic.root'
DERIVED = '/RECO/x/a.0001.p77.eicrecon.edm4eic.root'


class NameHeldTest(unittest.TestCase):
    def register(self, states, events=100, derived_fails=False):
        """The script's exit code, the names uploaded, the derived name it
        reports and the fake catalog, whose NAME has ``states``."""
        with tempfile.TemporaryDirectory() as d:
            local, marker, done = (os.path.join(d, n) for n in ('out.root', 'diverted', 'uploads'))
            open(local, 'wb').close()
            open(done, 'w').close()

            def upload(items):                       # in the script's child process
                name = items[0]['did_name']
                if name == NAME:
                    raise DataIdentifierAlreadyExists
                if derived_fails:
                    raise RuntimeError('door down')
                with open(done, 'a') as f:
                    f.write(name + '\n')
            catalog = mock.Mock()
            catalog.list_replicas.side_effect = lambda *a, **k: [{'name': NAME, 'states': states}]
            catalog.get_metadata.return_value = {'events': events}
            argv = ['register_to_rucio.py', '-f', local, '-d', NAME, '-s', 'epic', '-r', 'EIC-XRD',
                    '--events', '100']
            with mock.patch('rucio.client.uploadclient.UploadClient') as client, \
                    mock.patch.object(reg.tokens, 'rucio_client', return_value=catalog), \
                    mock.patch.dict(os.environ, {'PANDAID': '77', 'DIVERTED_OUT': marker}), \
                    mock.patch.object(sys, 'argv', argv):
                client.return_value.upload.side_effect = upload
                with self.assertRaises(SystemExit) as end:
                    runpy.run_path(os.path.join(PAYLOAD, 'register_to_rucio.py'), run_name='__main__')
            reported = ''
            if os.path.exists(marker):
                with open(marker) as f:
                    reported = f.read()
            with open(done) as f:
                return end.exception.code, f.read().split(), reported, catalog

    def test_a_dead_upload_diverts_and_is_left_alone(self):
        code, uploaded, reported, catalog = self.register({'EIC-XRD': 'COPYING'})
        self.assertEqual((code, uploaded, reported), (0, [DERIVED], DERIVED))
        catalog.set_metadata.assert_any_call('epic', DERIVED, 'events', 100)
        catalog.set_tombstone.assert_not_called()
        catalog.update_replicas_states.assert_not_called()

    def test_an_attempt_that_delivered_meanwhile_is_adopted(self):
        code, uploaded, reported, _ = self.register({'EIC-XRD': 'AVAILABLE'})
        self.assertEqual((code, uploaded, reported), (0, [], ''))

    def test_a_derived_name_that_cannot_register_goes_to_the_stash_under_it(self):
        code, uploaded, reported, _ = self.register({}, derived_fails=True)
        self.assertEqual((code, uploaded, reported), (reg.NOT_HOME_EXIT, [], DERIVED))

    def test_the_job_script_goes_on_and_owes_the_derived_name(self):
        with open(os.path.join(PAYLOAD, 'run.sh')) as f:
            text = f.read()
        held = text[text.index('\n  HELD)\n'):text.index('\n  MISMATCH)\n')]
        self.assertNotIn('exit', held.replace('(exit 79', ''))
        function = text[text.index('owed_name() {'):]
        function = function[:function.index('\n}\n') + 3]
        with tempfile.NamedTemporaryFile('w') as f:
            for content, name in (('', NAME), (DERIVED, DERIVED)):
                f.write(content)
                f.flush()
                out = subprocess.run(['bash', '-c', f'DIVERTED_OUT={f.name}\n{function}owed_name {NAME}'],
                                     stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout
                self.assertEqual(out.strip(), name)


if __name__ == '__main__':
    unittest.main()
