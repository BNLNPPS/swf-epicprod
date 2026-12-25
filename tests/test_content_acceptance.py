"""What accepting a dataset's content would detach, and what it refuses
(pcs/content_validation.py, acceptance_plan)."""
import unittest

from pcs.content_validation import acceptance_plan

DATASET = '/RECO/26.12.1/epic_craterlake/DIS/NC/18x275'


def name(mark):
    return f'{DATASET}/run001.0007{mark}.eicrecon.edm4eic.root'


class AcceptancePlan(unittest.TestCase):

    def plan(self, *orphans):
        return acceptance_plan({'dataset': DATASET, 'matched': [{'did': name(''), 'events': 100}],
                                'orphan_files': [{'did': n, 'file': n.rpartition('/')[2]} for n in orphans]})

    def test_a_stray_file_is_detached(self):
        apart = name('').replace('/epic_craterlake/', '/epic_craterlake/try2/')
        for stray in (name('.p461'), f'{DATASET}/notes.root', apart):
            plan = self.plan(stray)
            self.assertEqual((plan['acceptable'], plan['detach'], plan['delivered_events']), (True, [stray], 100))

    def test_a_later_try_the_record_does_not_know_is_no_stray(self):
        plan = self.plan(name('.p461'), name('.try2'))
        self.assertFalse(plan['acceptable'])
        self.assertIn('1 file(s) of a later try are not in the production record '
                      '(first run001.0007.try2.eicrecon.edm4eic.root)', plan['refusals'][0])


if __name__ == '__main__':
    unittest.main()
