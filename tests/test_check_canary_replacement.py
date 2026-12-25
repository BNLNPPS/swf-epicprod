"""What the check of a rerun canary says for each outcome in the catalog."""
import importlib.util
import os
import unittest

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts', 'check_canary_replacement.py')
_spec = importlib.util.spec_from_file_location('check_canary_replacement', PATH)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

DATASET = '/TEST/canary/20261224T1.Q_1.abc'
FIRST, SECOND, THIRD = (f'{DATASET}/run001.0000{m}.eicrecon.edm4eic.root' for m in ('', '.try2', '.try3'))


class Catalog:
    def __init__(self, attached, on_disk, rules=(), detached=(FIRST, SECOND)):
        self.attached, self.on_disk, self.rules = attached, on_disk, dict(rules)
        self.detached = [n for n in detached if n not in attached]

    def list_content_history(self, scope, name):
        assert (scope, name) == ('epic', DATASET)
        return [{'name': n} for n in self.detached]

    def list_files(self, scope, name):
        assert (scope, name) == ('epic', DATASET)
        return [{'name': n} for n in self.attached]

    def list_replicas(self, dids, all_states=False):
        name = dids[0]['name']
        return [{'name': name, 'states': {'EIC-XRD': 'AVAILABLE'}}] if name in self.on_disk else []

    def list_did_rules(self, scope, name):
        # The file's own rules; its dataset's are not among them.
        until = self.rules.get(name)
        return [{'rse_expression': 'EIC-XRD', 'expires_at': until}] if until else []


class CheckTest(unittest.TestCase):

    def run_it(self, expected, *args, **kw):
        said = []
        return checker.check(Catalog(*args, **kw), DATASET, expected, said.append), '\n'.join(said)

    def test_taken_out_and_kept(self):
        done, said = self.run_it(2, [SECOND], [FIRST, SECOND], {FIRST: '2026-12-24 20:00'})
        self.assertTrue(done)
        self.assertIn('replaced: run001.0000.eicrecon.edm4eic.root: still at EIC-XRD: '
                      'rule at EIC-XRD until 2026-12-24 20:00', said)

    def test_deleted(self):
        done, said = self.run_it(3, [THIRD], [SECOND, THIRD])
        self.assertTrue(done)
        self.assertIn('run001.0000.eicrecon.edm4eic.root: deleted', said)
        self.assertIn('run001.0000.try2.eicrecon.edm4eic.root: still at EIC-XRD: no rule holds it', said)

    def test_still_there(self):
        done, said = self.run_it(2, [FIRST, SECOND], [FIRST, SECOND])
        self.assertFalse(done)
        self.assertIn('NOT REPLACED: run001.0000.eicrecon.edm4eic.root', said)

    def test_a_first_canary_that_wrote_nothing(self):
        done, said = self.run_it(2, [SECOND], [SECOND], detached=())
        self.assertFalse(done)
        self.assertIn('NEVER THERE: run001.0000.eicrecon.edm4eic.root', said)

    def test_a_canary_that_failed_after_one_that_passed(self):
        # The third wrote nothing (task 42944), so the second's outcome stands.
        done, said = self.run_it(3, [SECOND], [SECOND], detached=(FIRST,))
        self.assertFalse(done)
        self.assertIn('NOT ARRIVED: the latest try in the dataset is 2, not 3', said)
        self.assertTrue(self.run_it(2, [SECOND], [SECOND], detached=(FIRST,))[0])

    def test_nothing_to_replace(self):
        done, said = self.run_it(2, [FIRST], [FIRST])
        self.assertFalse(done)
        self.assertIn('nothing was to be replaced', said)


if __name__ == '__main__':
    unittest.main()
