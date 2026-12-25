"""EPICPROD_SWITCH_ES_SLOT_IN_PLACE (payload es/es_harness.py): a slot starts
without a container of its own where the harness is in the task's image."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'swf_epicprod', 'payload', 'es'))

import es_harness  # noqa: E402

IMAGE = '/cvmfs/images/eic_xl:26.12.1-stable'
ON = {'EPICPROD_SWITCH_ES_SLOT_IN_PLACE': '1', 'APPTAINER_CONTAINER': IMAGE}


class TestSlotInPlace(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.sandbox = os.path.realpath(d.name)
        self.exec = os.path.join(self.sandbox, 'exec')
        with open(self.exec, 'w') as f:
            f.write('#!/bin/sh\nexport FROM_IMAGE=1\nexec "$@"\n')
        os.chmod(self.exec, 0o755)
        p = mock.patch.object(es_harness, 'IMAGE_EXEC', self.exec)
        p.start()
        self.addCleanup(p.stop)

    def command(self, environ, image=IMAGE, inner='env; pwd'):
        args = types.SimpleNamespace(sandbox=self.sandbox, work=self.sandbox, image=image)
        with mock.patch.dict(os.environ, environ, clear=True):
            return es_harness.container_command(args, inner)

    def test_a_container_unless_switched_on_in_the_same_image(self):
        for environ, image in (({'APPTAINER_CONTAINER': IMAGE}, IMAGE),
                               ({'EPICPROD_SWITCH_ES_SLOT_IN_PLACE': '1'}, IMAGE),
                               (ON, IMAGE.replace('26.12.1', '26.07.3'))):
            command = self.command(environ, image)
            self.assertIn('--cleanenv', command)
            self.assertIn(image, command)

    def test_a_container_where_the_image_has_no_start_of_its_own(self):
        os.remove(self.exec)
        self.assertIn('--cleanenv', self.command(ON))

    def test_in_place_the_environment_is_the_images(self):
        command = self.command(dict(ON, PYTHONPATH='/pilot', LD_LIBRARY_PATH='/pilot/lib',
                                    X509_USER_PROXY='/pilot/proxy', http_proxy='http://squid:3128',
                                    NO_PROXY='localhost', HOME='/srv'))
        out = subprocess.run(command, stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout.split('\n')
        for line in ('FROM_IMAGE=1', 'http_proxy=http://squid:3128', 'NO_PROXY=localhost', 'HOME=/srv',
                     'APPTAINER_CONTAINER=' + IMAGE, self.sandbox):
            self.assertIn(line, out)
        self.assertFalse([line for line in out if '/pilot' in line])


if __name__ == '__main__':
    unittest.main()
