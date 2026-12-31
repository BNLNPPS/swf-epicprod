"""The close-out judges a job from its own record and reads the job's closes
only when the job is to be closed (swf_epicprod/es_closeout.py, es_records.py)."""
import io
import json
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from swf_epicprod import es_closeout, es_records  # noqa: E402

CLOSES = 30


class Store:
    """Jobs' shipped objects; counts the reads. ``fresh_after`` makes a job's
    record fresh from that read on."""

    def __init__(self, age_s, fresh_after=None):
        self.age_s, self.fresh_after = age_s, fresh_after
        self.records = self.closes = self.listings = 0

    def get_object(self, Bucket, Key):
        if Key.endswith('es.json'):
            self.records += 1
            fresh = self.fresh_after is not None and self.records > self.fresh_after
            body = {'kind': 'es_record', 'version': 2, 'range_events': 10, 'done': [], 'failed': [],
                    'closes': [], 'written_at': time.time() - (0 if fresh else self.age_s)}
        else:
            self.closes += 1
            n = int(Key[-9:-5])
            if n == 7:
                raise OSError('unreadable')
            first = 1 + 100 * n
            body = {'close': {'index': n, 'ok': True},
                    'units': [{'unit_id': f'1-2-3-{first}-1', 'range': {'startEvent': first, 'lastEvent': first + 99}}]}
        return {'Body': io.BytesIO(json.dumps(body).encode())}

    def list_objects_v2(self, Bucket, Prefix):
        self.listings += 1
        return {'Contents': [{'Key': f'{Prefix}{n:04d}.json'} for n in range(CLOSES)]}


class CloseoutReads(unittest.TestCase):
    def cycle(self, store):
        sent, modules = [], {name: types.ModuleType(name) for name in (
            'monitor_app', 'monitor_app.epicprod_logging', 'monitor_app.payload_reports',
            'swf_epicprod.perlmutter_production')}
        modules['monitor_app.epicprod_logging'].log_epicprod_action = lambda *a, **k: None
        modules['monitor_app.payload_reports'].sweeper_client = lambda: (store, 'bucket', 'reports/')
        modules['swf_epicprod.perlmutter_production'].replenish = lambda created_by: {}

        def finish(jobs):
            sent.extend(jobs)
            return [{'pandaid': j['pandaid'], 'ok': True} for j in jobs], ''
        with patch.dict(sys.modules, modules), \
                patch.object(es_closeout, 'setting', lambda key, seed=True: es_closeout.DEFAULTS[key]), \
                patch.object(es_closeout, 'candidates', lambda queues: [(2, 1, 'BNL_NPPS_GPU', 1)]), \
                patch.object(es_closeout, 'finish_in_pclient', finish):
            decisions, _ = es_closeout.run_cycle()
        return sent, decisions[0]

    def test_a_live_job_costs_one_read(self):
        store = Store(age_s=30)
        sent, decision = self.cycle(store)
        self.assertEqual((sent, decision['act']), ([], False))
        self.assertEqual((store.records, store.listings, store.closes), (1, 0, 0))

    def test_a_lost_node_is_credited_from_all_its_closes(self):
        store = Store(age_s=600)
        sent, decision = self.cycle(store)
        self.assertTrue(decision['act'])
        self.assertEqual(store.closes, CLOSES)
        self.assertEqual(sent[0]['events'], 100 * (CLOSES - 1))
        self.assertEqual(len(sent[0]['ids']), 10 * (CLOSES - 1))

    def test_a_job_that_writes_again_meanwhile_is_left_alone(self):
        sent, decision = self.cycle(Store(age_s=600, fresh_after=1))
        self.assertEqual((sent, decision['act']), ([], False))

    def test_closes_are_joined_in_order_and_the_unreadable_named(self):
        record = es_records.load(Store(age_s=0), 'bucket', 'reports/', 2)
        self.assertEqual([u['close'] for u in record['done']], [n for n in range(CLOSES) if n != 7])
        self.assertEqual(len(record['close_errors']), 1)
        self.assertIn('close-0007.json', record['close_errors'][0])


if __name__ == '__main__':
    unittest.main()
