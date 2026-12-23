"""The upload step without the X.509 client credential
(docs/EPICPROD_PAYLOAD.md item 31): always dropped, and no step falls back
to X.509. No catalog."""
import os
import sys
import tempfile
import unittest
import unittest.mock

PAYLOAD = os.path.join(os.path.dirname(__file__), '..', 'swf_epicprod', 'payload')
sys.path.insert(0, PAYLOAD)
import tokens  # noqa: E402

X509 = {'X509_USER_PROXY': '/creds/eicprod-proxy-for-jlab',
        'X509_USER_CERT': '/creds/cert', 'X509_USER_KEY': '/creds/key'}


def cfg(tmp, auth_type):
    path = os.path.join(tmp, 'rucio.cfg')
    with open(path, 'w') as f:
        f.write(f'[client]\nauth_type = {auth_type}\n')
        if auth_type == 'oidc':
            f.write(f'auth_token_file_path = {tmp}/rucio_token\n')
    return path


class UploadWithoutX509Test(unittest.TestCase):
    def test_drops_the_proxy_and_keeps_the_ca_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(X509, X509_CERT_DIR='/ca', RUCIO_CONFIG=cfg(tmp, 'oidc'))
            dropped = tokens.upload_without_x509(env)
        self.assertEqual(dropped, list(tokens.X509_CLIENT_VARS))
        for k in tokens.X509_CLIENT_VARS:
            self.assertNotIn(k, env)
        self.assertEqual(env['X509_CERT_DIR'], '/ca')

    def test_drops_it_whatever_the_rucio_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(X509, RUCIO_CONFIG=cfg(tmp, 'x509_proxy'))
            self.assertEqual(tokens.upload_without_x509(env), list(tokens.X509_CLIENT_VARS))
        self.assertEqual(tokens.upload_without_x509(dict(X509)), list(tokens.X509_CLIENT_VARS))

    def test_only_variables_present_are_reported(self):
        env = {'X509_USER_PROXY': '/p'}
        self.assertEqual(tokens.upload_without_x509(env), ['X509_USER_PROXY'])
        self.assertEqual(tokens.upload_without_x509(env), [])


class NoX509FallbackTest(unittest.TestCase):
    def refused(self, path):
        with unittest.mock.patch.dict(os.environ, {'RUCIO_CONFIG': path}):
            with self.assertRaises(tokens.NoPandaToken):
                tokens.rucio_client()

    def test_rucio_client_refuses_an_x509_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.refused(cfg(tmp, 'x509_proxy'))

    def test_rucio_client_refuses_the_payload_config_without_a_token(self):
        self.refused(os.path.join(PAYLOAD, 'rucio.cfg'))

    def test_the_token_config_made_from_the_payload_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, token = os.path.join(tmp, 'rucio-token.cfg'), os.path.join(tmp, 'rucio_token')
            tokens.write_rucio_config(token, out, os.path.join(PAYLOAD, 'rucio.cfg'))
            self.assertEqual(tokens.rucio_token_file(out), token)
            with open(out) as f:
                text = f.read()
        self.assertNotIn('x509', text.replace('X509', 'x509').split('ca_cert')[0])
        self.assertIn('eic_rucio_policy_package', text)

    def test_the_job_scripts_drop_the_certificate_after_the_sandbox_environment(self):
        for name in ('run.sh', 'es/es_close.sh'):
            with open(os.path.join(PAYLOAD, name)) as f:
                text = f.read()
            drop = text.index('unset X509_USER_PROXY X509_USER_CERT X509_USER_KEY')
            self.assertGreater(drop, text.index('source environment*.sh'), name)


if __name__ == '__main__':
    unittest.main()
