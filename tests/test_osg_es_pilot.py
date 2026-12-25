"""The OSG production pilot that also runs Event Service jobs: its template
settings, the channel shipped with it, and the launcher's handling of it."""
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / 'pilot/native/epic-native-pilot.sh'


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / f'scripts/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def channel_archive(path, member='es-channel/python/yampl.so'):
    with tarfile.open(path, 'w:gz') as archive:
        info = tarfile.TarInfo(member)
        info.size = 1
        archive.addfile(info, io.BytesIO(b'x'))


class Template(unittest.TestCase):
    TEXT = ('executable = /r/native-a/epic-native-pilot.sh\n'
            'environment = "HARVESTER_ID={harvesterID} EPICPROD_NATIVE_IMAGE=/img EPICPROD_NATIVE_NESTING=off"\n'
            'request_cpus = {nCoreTotal}\nRequirements = (A) && (B)\n'
            'transfer_input_files = /r/native-a/pilot3-native.tar.gz,/r/native-a/rucio.cfg\n')

    def setUp(self):
        self.module = load('retarget-native-grex')
        self.runtime = Path(tempfile.mkdtemp())
        channel_archive(self.runtime / 'es-channel.tar.gz')

    def test_adds_the_channel_and_settings_and_nothing_else(self):
        after = self.module.event_service(self.TEXT, self.runtime).splitlines()
        before = self.TEXT.splitlines()
        self.assertEqual([i for i, (a, b) in enumerate(zip(before, after)) if a != b], [1, 4])
        self.assertTrue(after[1].startswith(before[1][:-1] + ' EPICPROD_ES_CHANNEL=es-channel.tar.gz '))
        self.assertTrue(after[1].endswith(' ATHENA_PROC_NUMBER={nCoreTotal}"'))
        self.assertEqual(after[4], f'{before[4]},{self.runtime}/es-channel.tar.gz')

    def test_refuses_a_second_time_or_without_the_channel(self):
        after = self.module.event_service(self.TEXT, self.runtime)
        with self.assertRaisesRegex(ValueError, 'already carries'):
            self.module.event_service(after, self.runtime)
        with self.assertRaisesRegex(ValueError, 'ships no channel'):
            self.module.event_service(self.TEXT, Path(tempfile.mkdtemp()))


class Launcher(unittest.TestCase):
    def start(self, channel, archive=True):
        """The launcher as in an OSG slot, up to its first later requirement."""
        here = Path(tempfile.mkdtemp())
        image = here / 'image'
        image.mkdir()
        if archive:
            channel_archive(here / 'es-channel.tar.gz')
        env = {k: v for k, v in os.environ.items() if not k.startswith('EPICPROD_')}
        env.update(EPICPROD_NATIVE_IMAGE=str(image), EPICPROD_NATIVE_ARCHIVE='pilot3-native.tar.gz',
                   APPTAINER_CONTAINER=str(image), X509_USER_PROXY='/nonexistent')
        if channel:
            env['EPICPROD_ES_CHANNEL'] = channel
        done = subprocess.run(['bash', str(LAUNCHER), '-q', 'Q'], cwd=here, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 67, done.stderr)     # the unreadable proxy, after the channel
        return here, done

    def test_unpacks_the_shipped_channel(self):
        here, done = self.start('es-channel.tar.gz')
        self.assertTrue((here / 'es-channel/python/yampl.so').is_file())
        self.assertIn('channel unpacked in', done.stdout)

    def test_goes_on_without_an_archive(self):
        _, done = self.start('es-channel.tar.gz', archive=False)
        self.assertIn('not unpacked', done.stderr)

    def test_a_directory_or_no_channel_as_before(self):
        for channel in ('/cvmfs/somewhere/es-channel', ''):
            here, done = self.start(channel)
            self.assertFalse((here / 'es-channel').exists())
            self.assertNotIn('hannel', done.stdout + done.stderr)


class Runtime(unittest.TestCase):
    def test_the_channel_is_staged_where_the_baseline_has_it(self):
        self.assertEqual(load('stage-native-runtime').OPTIONAL_ASSETS, ('es-channel.tar.gz',))


if __name__ == '__main__':
    unittest.main()
