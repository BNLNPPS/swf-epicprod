"""What a rerun's job takes out of its dataset (payload replace_earlier.py):
only the copies on its own row's list, of its own chunk and an earlier
try, after its own output is checked. A fake catalog; no Rucio."""
import datetime as dt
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
        self.parents, self.rules = {}, []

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

    def list_parent_dids(self, scope, name):
        self._answer('list_parent_dids', name)
        return iter([{'scope': scope, 'name': d} for d in self.parents.get(name, [name.rpartition('/')[0]])])

    def list_did_rules(self, scope, name):
        return iter(self.rules)

    def update_replication_rule(self, rule_id, options):
        self.changes.append(('extend', rule_id, options))

    def add_replication_rule(self, dids, copies, rse_expression, lifetime=None, comment=None):
        assert len(comment) <= 250
        self._answer('add_replication_rule', dids[0]['name'])
        self.changes.append(('keep', dids[0]['name'], rse_expression, lifetime))

    def detach_dids(self, scope, name, dids):
        assert len(dids) == 1
        self._answer('detach_dids', dids[0]['name'])
        self.changes.append(('detach', name, dids[0]['name']))


ON_DISK = {'EIC-XRD': 'AVAILABLE', 'JLAB-TAPE-SE': 'AVAILABLE'}
OLD, NEW = reco(7), reco(7, '.try2')


class ReplaceTest(unittest.TestCase):

    def run_it(self, files=None, listed=(OLD,), own=NEW, events=100, keep_s=3600, fail=(), rse='EIC-XRD',
               asked=100, parents=None, rules=()):
        files = {OLD: (ON_DISK, 100), NEW: ({'EIC-XRD': 'AVAILABLE'}, 100), **(files or {})}
        self.catalog = Catalog(files, fail)
        self.catalog.parents, self.catalog.rules = dict(parents or {}), list(rules)
        self.said = []
        return swap.replace(self.catalog, 'epic', own, rse, events, list(listed), keep_s, self.said.append,
                            asked=asked)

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

    def test_a_copy_of_unknown_size_goes_only_for_a_whole_one(self):
        self.run_it(files={OLD: (ON_DISK, None)})
        self.assertEqual(self.catalog.changes[-1][0], 'detach')
        short = {OLD: (ON_DISK, None), NEW: (ON_DISK, 90)}
        self.untouched('no event count for it, and the new file holds 90 of the 100', files=short, events=90)
        self.untouched('of the unstated events', files=short, events=90, asked=None)

    def test_the_new_file_is_in_the_dataset(self):
        self.untouched('the new file is not in ' + DATASET, parents={NEW: ['/RECO/other']})

    def test_a_copy_its_storage_does_not_answer_for_is_kept_too(self):
        self.run_it(files={OLD: ({'EIC-XRD': 'TEMPORARY_UNAVAILABLE'}, 100)})
        self.assertEqual(self.catalog.changes, [('keep', OLD, 'EIC-XRD', 3600), ('detach', DATASET, OLD)])
        self.untouched('it holds 200', files={OLD: ({'EIC-XRD': 'TEMPORARY_UNAVAILABLE'}, 200)})

    def test_a_rule_already_there_is_made_to_last(self):
        soon, late = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(seconds=n)
                      for n in (60, 7200))
        there = {('add_replication_rule', OLD): DuplicateRule('there')}
        rules = [{'id': n, 'rse_expression': rse, 'expires_at': ends} for n, rse, ends in
                 (('a', 'EIC-XRD', soon), ('b', 'EIC-XRD', late), ('c', 'EIC-XRD', None), ('d', 'BNL-XRD', soon))]
        self.run_it(fail=there, rules=rules)
        self.assertEqual(self.catalog.changes, [('extend', 'a', {'lifetime': 3600}), ('detach', DATASET, OLD)])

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

    def call(self, python='echo "CALLED $*"', where='/o', **env):
        script = (f'set -Euo pipefail\ntrap \'echo TRAPPED; exit 9\' ERR\nSCRIPT_DIR=/p\nREPLACED_OUT={where}\n'
                  f'timeout() {{ shift 2; {python}; }}\n{self.function}\nreplace_earlier /RECO/a 100\necho after\n')
        done = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                              env=dict({'PATH': os.environ['PATH']}, **env))
        return done.returncode, done.stdout

    def test_off_when_unset(self):
        self.assertEqual(self.call(), (0, 'after\n'))
        self.assertEqual(self.call(EPICPROD_SWITCH_REPLACES=''), (0, 'after\n'))

    def test_the_call(self):
        code, out = self.call(EPICPROD_SWITCH_REPLACES='/w/replaces.json', OUT_RSE='BNL-XRD',
                              EVENTS_PER_TASK='500',
                              EPICPROD_SWITCH_REPLACED_KEEP_S='0')
        self.assertEqual(code, 0)
        self.assertIn('--own /RECO/a --rse BNL-XRD --events 100 --asked 500 --list /w/replaces.json --keep 0 --out /o', out)

    def test_a_failure_never_ends_the_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            # The report line cannot be written, then can.
            for where in ('/nowhere/o', f'{tmp}/o'):
                code, out = self.call(python='return 124', where=where, EPICPROD_SWITCH_REPLACES='/w/replaces.json')
                self.assertEqual(code, 0)
                self.assertNotIn('TRAPPED', out)
                self.assertTrue(out.endswith('after\n'))
            with open(f'{tmp}/o') as handle:
                self.assertEqual(json.loads(handle.read()),
                                 {'own': '/RECO/a', 'error': 'stopped before its end (exit 124)'})

    def test_the_full_copies_wait_for_the_reco(self):
        """A job that fails between its FULL and its RECO leaves the earlier
        pair whole."""
        full = self.text.index('FULL_REPLACES=("${REGISTERED_DID}"')
        calls = [m.start() for m in re.finditer(r'replace_earlier "\$\{FULL_REPLACES\[@\]\}"', self.text)]
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(c > self.text.index('registration_reco python') > full for c in calls))

    def canary(self, **env):
        """The canary block of run.sh; what it set, and the list it wrote."""
        block = re.search(r'^if \[\[ -n "\$\{CANARY_OUTPUT_DATASET:-\}" \]\]; then.*?^fi$',
                          self.text, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            script = ("set -Euo pipefail\nIFS=$'\\n\\t'\ntrap 'echo TRAPPED; exit 9' ERR\n"
                      "trap 'echo \"note=${REPORT_NOTE:-}\"' EXIT\n"
                      f'TMPDIR={tmp}\nTASKNAME=run001.0000${{EPICPROD_SWITCH_OUTPUT_TRY:+.try${{EPICPROD_SWITCH_OUTPUT_TRY}}}}\n'
                      f'FULL_DIR=FULL/x\nRECO_DIR=RECO/x\n{block}\n'
                      'echo "dir=${FULL_DIR} ${RECO_DIR}"\n'
                      'if [ -n "${EPICPROD_SWITCH_REPLACES:-}" ]; then echo "list=$(cat ${EPICPROD_SWITCH_REPLACES})"; fi\n')
            done = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                  env=dict({'PATH': os.environ['PATH']}, **env))
        self.assertEqual(done.stderr, '')
        found = dict(line.split('=', 1) for line in done.stdout.splitlines() if '=' in line)
        return done.returncode, found

    def test_a_canary_replaces_an_earlier_canarys_files(self):
        first, second = 'TEST/canary/20261224T1.Q_1.abc', 'TEST/canary/20261224T2.Q_1.def'
        code, plain = self.canary(CANARY_OUTPUT_DATASET=second)
        self.assertEqual((code, plain['dir'], 'list' in plain), (0, f'{second} {second}', False))
        code, found = self.canary(CANARY_OUTPUT_DATASET=second, EPICPROD_SWITCH_OUTPUT_TRY='3',
                                  EPICPROD_SWITCH_CANARY_REPLACES=first.rpartition('/')[2])
        self.assertEqual((code, found['dir']), (0, f'{first} {first}'))
        self.assertEqual(json.loads(found['list']), [
            f'/{first}/run001.0000{mark}{level}' for mark in ('', '.try2')
            for level in ('.edm4hep.root', '.eicrecon.edm4eic.root')])
        # Each is one the job accepts as an earlier try of its own output.
        own = swap.output_name(f'/{first}/run001.0000.try3.eicrecon.edm4eic.root')
        for name in json.loads(found['list'])[1::2]:
            self.assertEqual(swap.output_name(name)[0], own[0])

    def test_a_canary_that_cannot_replace_does_no_work(self):
        good = dict(CANARY_OUTPUT_DATASET='TEST/canary/b', EPICPROD_SWITCH_OUTPUT_TRY='2',
                    EPICPROD_SWITCH_CANARY_REPLACES='a')
        self.assertEqual(self.canary(**good)[0], 0)
        for bad in ({'EPICPROD_SWITCH_CANARY_REPLACES': '../../RECO/26.12.1'},
                    {'EPICPROD_SWITCH_CANARY_REPLACES': 'a/b'}, {'EPICPROD_SWITCH_CANARY_REPLACES': '..'},
                    {'EPICPROD_SWITCH_OUTPUT_TRY': ''}, {'EPICPROD_SWITCH_OUTPUT_TRY': '99'}):
            code, found = self.canary(**dict(good, **bad))
            self.assertEqual(code, 94, bad)
            self.assertIn('needs a canary', found['note'])

    def test_no_other_job_reads_the_canary_switch(self):
        code, found = self.canary(EPICPROD_SWITCH_CANARY_REPLACES='a', EPICPROD_SWITCH_OUTPUT_TRY='2')
        self.assertEqual((code, found['dir'], 'list' in found), (0, 'FULL/x RECO/x', False))
        self.assertEqual(self.text.count('EPICPROD_SWITCH_CANARY_REPLACES:-'), 1)

    def test_only_a_registered_output_replaces(self):
        """Every call follows a registration that succeeded, or finds the
        output delivered; none is in the pending, stash or failure paths."""
        before = [self.text[:m.start()].rstrip().splitlines()[-1].strip()
                  for m in re.finditer(r'^ +replace_earlier "', self.text, re.M)]
        self.assertEqual(before[-1], 'if [ "${COPYRECO:-false}" != "true" ] && [ ${#FULL_REPLACES[@]} -gt 0 ]; then')
        self.assertEqual(before[:-1], [
            '# That attempt may have ended before it took out what it replaced.',
            'stage registration diverted "${DIVERTED_DID}"',
            'stage registration ok "/${RECO_DIR}/${TASKNAME}.eicrecon.edm4eic.root"'])


if __name__ == '__main__':
    unittest.main()
