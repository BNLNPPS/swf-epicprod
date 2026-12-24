"""EPICPROD_SWITCH_ES_RECO_IN_TURN (payload es/es_slot.py): a unit's run.sh is
given no resident npsim or EICrecon, so the slot holds one program at a time."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'swf_epicprod', 'payload', 'es'))

import es_slot  # noqa: E402

RUN_SH = '#!/bin/sh\nenv > "$PROBE"\n'


class TestRecoInTurn(unittest.TestCase):
    def unit_env(self, switches):
        with tempfile.TemporaryDirectory() as d:
            payload, work = os.path.join(d, 'payload'), os.path.join(d, 'slot000')
            os.makedirs(payload)
            os.makedirs(work)
            run = os.path.join(payload, 'run.sh')
            with open(run, 'w') as f:
                f.write(RUN_SH)
            os.chmod(run, 0o755)
            probe, spec = os.path.join(d, 'env'), os.path.join(d, 'u.unit.json')
            with open(spec, 'w') as f:
                json.dump({'unit_id': 'u', 'range': {'startEvent': 1, 'lastEvent': 10, 'LFN': 'f', 'GUID': 'g'},
                           'file_path': 'x', 'ext': 'steer', 'block': 0, 'unit_events': 10}, f)
            args = types.SimpleNamespace(work=work, payload=payload, sandbox=d, input='', handoff=True,
                                         env=[f'PROBE={probe}'])
            with mock.patch.dict(os.environ, switches):
                es_slot.run_unit(spec, args)
            with open(probe) as f:
                return dict(line.rstrip('\n').split('=', 1) for line in f if '=' in line)

    def test_off_the_unit_uses_the_residents(self):
        env = self.unit_env({})
        self.assertIn('EPICPROD_RECO_SOCKET', env)
        self.assertIn('EPICPROD_SIM_SOCKET', env)

    def test_on_the_unit_has_no_resident(self):
        env = self.unit_env({'EPICPROD_SWITCH_ES_RECO_IN_TURN': '1'})
        self.assertNotIn('EPICPROD_RECO_SOCKET', env)
        self.assertNotIn('EPICPROD_RECO_POOL', env)
        self.assertNotIn('EPICPROD_SIM_SOCKET', env)
        self.assertTrue(env['EPICPROD_RECO_HANDOFF'])


if __name__ == '__main__':
    unittest.main()
