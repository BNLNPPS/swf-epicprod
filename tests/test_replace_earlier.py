"""What a rerun's job takes out of its dataset (payload replace_earlier.py):
only the copies on its own row's list, of its own chunk and an earlier
try, after its own output is checked. A fake catalog; no Rucio."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'swf_epicprod', 'payload'))
import payload_report  # noqa: E402
import replace_earlier as swap  # noqa: E402

DATASET = '/RECO/26.12.1/epic_craterlake/DIS/NC/18x275'


def reco(chunk, mark='', dataset=DATASET, stem='run001'):
    return f'{dataset}/{stem}.{chunk:04d}{mark}.eicrecon.edm4eic.root'


def full(chunk, mark=''):
    return f'/FULL/26.12.1/epic_craterlake/DIS/NC/18x275/run001.{chunk:04d}{mark}.edm4hep.root'


class DataIdentifierNotFound(Exception):
    pass


class DuplicateRule(Exception):
    pass


class Catalog:
    """Files as {name: ({rse: state}, events)}; every change is logged."""

    def __init__(self, files, fail=()):
        self.files, self.fail, self.changes = dict(files), dict(fail), []

    def _answer(self, call, name):
        if (call, name) in self.fail or (call, None) in self.fail:
            raise self.fail.get((call, name)) or self.fail[(call, None)]

    def list_replicas(self, dids, all_states=False):
        assert all_states
        name = dids[0]['name']
        self._answer('list_replicas', name)
        return iter([{'name': name, 'states': dict(self.files[name][0])}] if name in self.files else [])

    def get_metadata(self, scope, name):
        self._answer('get_metadata', name)
        return {'events': self.files[name][1]}

    def add_replication_rule(self, dids, copies, rse_expression, lifetime=None, comment=None):
        self._answer('add_replication_rule', dids[0]['name'])
        self.changes.append(('keep', dids[0]['name'], rse_expression, lifetime))

    def detach_dids(self, scope, name, dids):
        assert len(dids) == 1
        self._answer('detach_dids', dids[0]['name'])
        self.changes.append(('detach', name, dids[0]['name']))


ON_DISK = {'EIC-XRD': 'AVAILABLE', 'JLAB-TAPE-SE': 'AVAILABLE'}
OLD, NEW = reco(7), reco(7, '.try2')


class ReplaceTest(unittest.TestCase):

    def run_it(self, files=None, listed=(OLD,), own=NEW, events=100, keep_s=3600, fail=(), rse='EIC-XRD'):
        files = {OLD: (ON_DISK, 100), NEW: ({'EIC-XRD': 'AVAILABLE'}, 100), **(files or {})}
        self.catalog = Catalog(files, fail)
        self.said = []
        return swap.replace(self.catalog, 'epic', own, rse, events, list(listed), keep_s, self.said.append)

    def untouched(self, reason, name=OLD, **kw):
        result = self.run_it(**kw)
        self.assertEqual((self.catalog.changes, result['taken_out']), ([], []))
        self.assertRegex(result['left'][name], reason)

    def test_the_old_copy_is_kept_a_while_then_leaves_the_dataset(self):
        result = self.run_it()
        self.assertEqual(self.catalog.changes,
                         [('keep', OLD, 'EIC-XRD', 3600), ('detach', DATASET, OLD)])
        self.assertEqual((result['taken_out'], result['left']), ([OLD], {}))

    def test_keep_0_makes_no_rule(self):
        self.run_it(keep_s=0)
        self.assertEqual(self.catalog.changes, [('detach', DATASET, OLD)])

    def test_a_ghost_has_nothing_to_keep(self):
        for states in ({}, {'EIC-XRD': 'COPYING'}, {'EIC-XRD': 'UNAVAILABLE'}):
            # Its count is of no data, so it holds nothing back.
            self.run_it(files={OLD: (states, 500)})
            self.assertEqual(self.catalog.changes, [('detach', DATASET, OLD)])

    def test_the_copy_is_kept_where_it_lies(self):
        self.run_it(files={OLD: ({'JLAB-TAPE-SE': 'AVAILABLE', 'LANCASTER-XRD': 'AVAILABLE'}, 100)})
        self.assertEqual(self.catalog.changes[0], ('keep', OLD, 'LANCASTER-XRD', 3600))
        self.run_it(files={OLD: ({'JLAB-TAPE-SE': 'AVAILABLE'}, 100)})
        self.assertEqual(self.catalog.changes[0], ('keep', OLD, 'JLAB-TAPE-SE', 3600))

    def test_every_listed_earlier_copy_goes(self):
        marked, second = reco(7, '.p461'), reco(7, '.try2.p99')
        own = reco(7, '.try3')
        result = self.run_it(files={marked: (ON_DISK, 100), second: (ON_DISK, 100), own: (ON_DISK, 100)},
                             listed=[OLD, marked, second], own=own)
        self.assertEqual(result['taken_out'], [OLD, marked, second])

    def test_nothing_goes_until_the_new_file_is_checked(self):
        self.untouched('no available replica at EIC-XRD', files={NEW: ({'EIC-XRD': 'COPYING'}, 100)})
        self.untouched('no available replica at EIC-XRD', files={NEW: ({'BNL-XRD': 'AVAILABLE'}, 100)})
        self.untouched('carries None events', files={NEW: (ON_DISK, None)})
        self.untouched('carries 90 events', files={NEW: (ON_DISK, 90)})
        self.untouched('the job counted None', events=None)
        self.untouched('the job counted 0', events=0, files={NEW: (ON_DISK, 0)})
        self.untouched('could not be checked', fail={('list_replicas', NEW): OSError('door')})
        self.untouched('could not be checked', fail={('get_metadata', NEW): OSError('door')})

    def test_only_an_earlier_try_of_this_output_goes(self):
        for other in (reco(8), reco(7, stem='run002'), reco(7, dataset=DATASET + '/other'),
                      reco(7, dataset='/RECO/26.12.1/epic_craterlake/try2/DIS/NC/18x275'),
                      NEW, reco(7, '.try3'), DATASET + '/notes.eicrecon.edm4eic.root'):
            self.untouched('not an earlier try of this output', name=other, listed=[other],
                           files={other: (ON_DISK, 100)} if other != NEW else None)

    def test_a_stranger_on_the_list_does_not_hold_back_the_rest(self):
        result = self.run_it(files={reco(8): (ON_DISK, 100)}, listed=[reco(8), OLD])
        self.assertEqual((result['taken_out'], list(result['left'])), ([OLD], [reco(8)]))

    def test_each_level_answers_for_itself(self):
        own = full(7, '.try2')
        result = self.run_it(files={own: (ON_DISK, 100), full(7): (ON_DISK, 100)},
                             listed=[full(7), OLD], own=own)
        self.assertEqual(self.catalog.changes[-1], ('detach', own.rpartition('/')[0], full(7)))
        self.assertEqual((result['taken_out'], result['left']), ([full(7)], {}))

    def test_a_copy_with_more_events_stays(self):
        self.untouched('it holds 200 events and the new file 100', files={OLD: (ON_DISK, 200)})
        self.run_it(files={OLD: (ON_DISK, None)})
        self.assertEqual(self.catalog.changes[-1][0], 'detach')

    def test_no_rule_no_detach(self):
        self.untouched('quota', fail={('add_replication_rule', OLD): RuntimeError('quota')})
        self.run_it(fail={('add_replication_rule', OLD): DuplicateRule('there')})
        self.assertEqual(self.catalog.changes, [('detach', DATASET, OLD)])

    def test_a_refused_detach_is_reported(self):
        result = self.run_it(fail={('detach_dids', OLD): RuntimeError('access denied')})
        self.assertEqual(result['taken_out'], [])
        self.assertIn('access denied', result['left'][OLD])
        # Gone already: nothing to take out and nothing left.
        result = self.run_it(fail={('detach_dids', OLD): DataIdentifierNotFound('gone')})
        self.assertEqual((result['taken_out'], result['left']), ([], {}))

    def test_an_unlikely_list_is_refused_whole(self):
        many = [reco(7, f'.p{n}') for n in range(swap.MOST_COPIES + 1)]
        self.untouched('copies listed for one output', name=many[0], listed=many,
                       files={n: (ON_DISK, 100) for n in many})

    def main(self, listing, *more):
        with tempfile.TemporaryDirectory() as tmp:
            path, out = os.path.join(tmp, 'list.json'), os.path.join(tmp, 'out.jsonl')
            if listing is not None:
                with open(path, 'w') as handle:
                    handle.write(listing)
            self.catalog = Catalog({OLD: (ON_DISK, 100), NEW: (ON_DISK, 100)})
            argv = ['x', '--scope', 'epic', '--own', NEW, '--rse', 'EIC-XRD', '--events', '100',
                    '--list', path, '--out', out, *more]
            tokens = mock.Mock(rucio_client=lambda: self.catalog)
            with mock.patch.object(sys, 'argv', argv), mock.patch.dict(sys.modules, {'tokens': tokens}):
                self.assertEqual(swap.main(), 0)
            return payload_report.replaced_record(out)

    def test_the_command_reports_and_never_fails(self):
        self.assertEqual(self.main(json.dumps([OLD]))[0]['taken_out'], [OLD])
        # Two days unless told otherwise, and an unreadable value is the default.
        for more in ((), ('--keep=',), ('--keep=-5',), ('--keep=soon',)):
            self.main(json.dumps([OLD]), *more)
            self.assertEqual(self.catalog.changes[0], ('keep', OLD, 'EIC-XRD', 172800))
        self.main(json.dumps([OLD]), '--keep=0')
        self.assertEqual([c[0] for c in self.catalog.changes], ['detach'])
        for listing in (None, 'not json', '{"a": 1}'):
            record = self.main(listing)
            self.assertEqual((record[0]['taken_out'], self.catalog.changes), ([], []))
            self.assertIn('error', record[0])


class RunShTest(unittest.TestCase):
    """The replacement's shell function, and where run.sh calls it."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, 'swf_epicprod', 'payload', 'run.sh')) as handle:
            cls.text = handle.read()
        cls.function = re.search(r'^replace_earlier\(\) \{.*?^\}$', cls.text, re.M | re.S).group(0)

    def call(self, python='echo "CALLED $*"', **env):
        script = ('set -Euo pipefail\ntrap \'echo TRAPPED; exit 9\' ERR\nSCRIPT_DIR=/p\nREPLACED_OUT=/o\n'
                  f'timeout() {{ shift 2; {python}; }}\n{self.function}\nreplace_earlier /RECO/a 100\necho after\n')
        done = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                              env=dict({'PATH': os.environ['PATH']}, **env))
        return done.returncode, done.stdout

    def test_off_when_unset(self):
        self.assertEqual(self.call(), (0, 'after\n'))
        self.assertEqual(self.call(EPICPROD_SWITCH_REPLACES=''), (0, 'after\n'))

    def test_the_call(self):
        code, out = self.call(EPICPROD_SWITCH_REPLACES='/w/replaces.json', OUT_RSE='BNL-XRD',
                              EPICPROD_SWITCH_REPLACED_KEEP_S='0')
        self.assertEqual(code, 0)
        self.assertIn('--own /RECO/a --rse BNL-XRD --events 100 --list /w/replaces.json --keep 0 --out /o', out)

    def test_a_failure_never_ends_the_job(self):
        code, out = self.call(python='return 124', EPICPROD_SWITCH_REPLACES='/w/replaces.json')
        self.assertEqual(code, 0)
        self.assertNotIn('TRAPPED', out)
        self.assertTrue(out.endswith('after\n'))

    def test_only_a_registered_output_replaces(self):
        """Every call follows a registration that succeeded, or finds the
        output delivered; none is in the pending, stash or failure paths."""
        before = [self.text[:m.start()].rstrip().splitlines()[-1].strip()
                  for m in re.finditer(r'^ +replace_earlier "', self.text, re.M)]
        self.assertEqual(before, [
            '# That attempt may have ended before it took out what it replaced.',
            '[ -s "${DIVERTED_OUT}" ] && REGISTERED_DID=$(cat "${DIVERTED_OUT}")',
            'stage registration diverted "${DIVERTED_DID}"',
            'stage registration ok "/${RECO_DIR}/${TASKNAME}.eicrecon.edm4eic.root"'])


if __name__ == '__main__':
    unittest.main()
