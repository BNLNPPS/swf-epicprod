"""The production credential check (swf_epicprod.credential_check): which
entries count toward the exit, and what the front's gate reads."""
import json
import os
import unittest
from unittest import mock

from swf_epicprod import credential_check as cc


def run(token_status, proxy_days):
    """main()'s exit and entries, with the JLab token's state and the BNL
    Rucio proxy's days left given and the PanDA token ok."""
    env = {'X509_USER_PROXY': '/robot', 'PANDA_CONFIG_ROOT': '/pathena'}
    token = {'credential': 'jlab_token', 'kind': 'token', 'path': '', 'status': token_status}
    with mock.patch.dict(os.environ, env), \
            mock.patch.object(cc.os.path, 'exists', return_value=True), \
            mock.patch.object(cc, '_x509_exp',
                              return_value=cc.time.time() + proxy_days * 86400.0), \
            mock.patch.object(cc, '_jwt_exp', return_value=cc.time.time() + 200 * 86400.0), \
            mock.patch.object(cc, '_jlab_token', return_value=token), \
            mock.patch('builtins.print') as printed:
        code = cc.main()
    entries = json.loads(printed.call_args[0][0])['credentials']
    return code, {e['credential']: e['status'] for e in entries}


class CredentialCheckTest(unittest.TestCase):
    def test_all_ok_is_healthy(self):
        self.assertEqual(run('ok', 300.0), (0, {
            'jlab_token': 'ok', 'panda_oidc_token': 'ok', 'bnl_rucio_proxy': 'ok'}))

    def test_an_expiring_proxy_is_a_warning(self):
        self.assertEqual(run('ok', 6.7)[0], 3)

    def test_an_expired_proxy_is_an_error(self):
        self.assertEqual(run('ok', -1.0)[0], 4)

    def test_an_unavailable_token_is_an_error(self):
        self.assertEqual(run('unavailable', 300.0)[0], 4)


class GateDaysTest(unittest.TestCase):
    """The days map the agent records and the front's gate reads."""

    def test_the_token_is_left_out_and_an_expiring_credential_is_green(self):
        from swf_epicprod.front import credential_verdict
        results = [
            {'credential': 'jlab_token', 'kind': 'token', 'status': 'ok'},
            {'credential': 'panda_oidc_token', 'status': 'expiring', 'days_left': 2.0},
            {'credential': 'bnl_rucio_proxy', 'status': 'ok', 'days_left': 30.0},
        ]
        days = cc.gate_days(results)
        self.assertEqual(days, {'panda_oidc_token': 2.0, 'bnl_rucio_proxy': 30.0})
        self.assertEqual(credential_verdict('warning', days, 1.0), (False, ''))

    def test_a_stalled_token_probe_is_unavailable_at_its_deadline(self):
        # The probe's child process sleeps past the deadline: the entry is
        # unavailable in about the deadline, and the check carries on.
        with mock.patch.object(cc, '_PROBE', 'import time\ntime.sleep(30)  # %d\n'), \
                mock.patch.object(cc, 'JLAB_TOKEN_DEADLINE_S', 1):
            started = cc.time.monotonic()
            entry = cc._jlab_token()
            took = cc.time.monotonic() - started
        self.assertEqual(entry['status'], 'unavailable')
        self.assertIn('no answer in 1 s', entry['reason'])
        self.assertLess(took, 5)

    def test_a_probe_that_exits_nonzero_is_unavailable_even_with_an_answer(self):
        probe = ("import json, sys\nprint(json.dumps({'account': 'eicprod'}))  # %d\n"
                 "sys.exit(1)\n")
        with mock.patch.object(cc, '_PROBE', probe):
            entry = cc._jlab_token()
        self.assertEqual(entry['status'], 'unavailable')

    def test_a_probe_that_answers_and_exits_zero_is_ok(self):
        probe = "import json\nprint(json.dumps({'account': 'eicprod'}))  # %d\n"
        with mock.patch.object(cc, '_PROBE', probe):
            entry = cc._jlab_token()
        self.assertEqual((entry['status'], entry['account']), ('ok', 'eicprod'))

    def test_the_deadline_leaves_the_proxy_its_time(self):
        # One openssl read at 15 s at most, inside the agent's 60 s.
        self.assertLessEqual(cc.JLAB_TOKEN_DEADLINE_S + 15, 55)


if __name__ == '__main__':
    unittest.main()
