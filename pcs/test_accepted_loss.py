"""An accepted loss gives up exactly the listed undelivered rows."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from pcs import accepted_loss, dataset_check, manifests, services

DATASET = '/RECO/26.07.3/epic_craterlake/DIS/example'


class AcceptedLossTest(TestCase):
    def setUp(self):
        rows = [('DIS/example/gun', 'hepmc3.tree.root', 2000, n) for n in range(4)]
        self.attempt = SimpleNamespace(pk=3, try_number=1, jedi_task_id=40857, save=lambda **k: None, metadata={
            'manifest': dict(manifests.compact(rows), source='submission'),
            'output_datasets': [{'dataset': f'epic:{DATASET}', 'level': 'RECO'}]})
        self.task = SimpleNamespace(pk=7, overrides={}, name='example', composed_name='example',
                                    panda_tasks=SimpleNamespace(all=lambda: [self.attempt]))
        files = [f'{DATASET}/gun.{n:04d}.eicrecon.edm4eic.root' for n in (0, 1)]
        for target, value in (('pcs.manifests.choose_attempt', self.attempt),
                              ('pcs.dataset_check.read_dataset', (files, set())),
                              ('pcs.commands.output_prefix', ''),
                              ('pcs.dataset_check.output_prefix', ''),
                              ('django.db.transaction.atomic', nullcontext())):
            patch(target, return_value=value).start()
        self.log = patch('monitor_app.epicprod_logging.log_epicprod_action', return_value=1).start()
        patch('pcs.models.PandaTasks.objects').start().select_for_update().get.return_value = self.attempt
        self.addCleanup(patch.stopall)

    def rows(self, *chunks):
        return [{'file': 'DIS/example/gun', 'chunk': c} for c in chunks]

    def finding(self):
        return dataset_check.check_task(self.task, datetime.now(timezone.utc) - timedelta(days=1))

    def test_the_accepted_row_is_not_missing_and_the_other_still_is(self):
        self.assertEqual(self.finding()['missing'], 2)
        records = accepted_loss.accept(self.task, self.rows(2), 'crashes at every try', by='op')
        self.assertEqual([(r['events'], r['reason'], r['by']) for r in records],
                         [(2000, 'crashes at every try', 'op')])
        found = self.finding()
        self.assertEqual((found['error'], found['missing'], found['accepted_loss'], found['sound']), ('', 1, 1, False))
        accepted_loss.accept(self.task, self.rows('0003'), 'same')
        self.assertTrue(self.finding()['sound'])
        accepted_loss.withdraw(self.task, self.rows(2), 'fixed release')
        self.assertEqual(self.finding()['missing_sample'], ['RECO DIS/example/gun.0002'])
        self.assertEqual(self.log.call_count, 3)

    def test_what_is_refused(self):
        accepted_loss.accept(self.task, self.rows(2), 'reason')
        for listed, reason in ((self.rows(1), 'delivered'), (self.rows(2), 'twice'), (self.rows(3), ' '),
                               (self.rows(9), 'no such row'), ([], 'none'), (None, 'none')):
            with self.subTest(reason=reason), self.assertRaises(services.ServiceError):
                accepted_loss.accept(self.task, listed, reason)
        with self.assertRaises(services.ServiceError):
            accepted_loss.withdraw(self.task, self.rows(3), 'was not accepted')
        self.assertEqual(self.log.call_count, 1)

    def test_a_changed_manifest_is_an_error_not_a_loss(self):
        accepted_loss.accept(self.task, self.rows(2), 'reason')
        self.attempt.metadata['accepted_loss'][0]['manifest_sha256'] = 'other'
        self.assertIn('does not match', self.finding()['error'])
