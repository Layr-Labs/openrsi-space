"""Login protocol and account binding tests; never use real accounts or networking."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

DASH = Path(__file__).resolve().parents[1] / 'tools/local-dashboard'
with patch.object(sys, 'path', [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location('dashboard_yukon_login', DASH / 'yukon_login.py')
    login = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(login)


class Ready:
    def is_set(self):
        return False

    def wait(self, seconds):
        return False


class LoginTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = 1000
        self.calls = []
        self.account = {'id': 'user-a', 'username': 'researcher'}
        self.response = {'access_token': 'private-access', 'refresh_token': 'private-refresh', 'expires_in': 3600}
        self.config = {'deviceCode': 'd' * 64, 'userCode': 'ABCD-EFGH',
                       'verificationUri': 'https://yukon.example/cli/auth/verify',
                       'supabaseUrl': 'https://identity.example', 'publishableKey': 'public-key',
                       'expiresIn': 600, 'interval': 1}
        self.manager = login.YukonLogin(self.temp.name, api='https://api.example',
                         verifier='https://verifier.example', request=self.request, clock=lambda: self.clock)

    def request(self, url, body=None, **headers):
        self.calls.append((url, body, headers))
        if url.endswith('/cli/auth/device'):
            return self.config
        if url.endswith('/cli/auth/device/poll'):
            self.pending_status = self.manager.status()
            return {'status': 'approved', 'authorizationCode': 'private-authorization-code'}
        if '/auth/v1/token?' in url:
            return self.response
        if url.endswith('/api/cli/account'):
            return {'account': {**self.account, 'email': 'must-not-reach-browser@example.test'}}
        self.fail('Unexpected request')

    def sign_in(self):
        self.manager.pending = {}
        self.manager._login(Ready())
        self.assertEqual(self.manager.status()['state'], 'signed_in')

    def test_pkce_private_storage_and_public_status(self):
        self.sign_in()
        exchange = next(body for url, body, headers in self.calls if 'grant_type=pkce' in url)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange['code_verifier'].encode()).digest()).decode().rstrip('=')
        self.assertEqual(self.calls[0][1], {'codeChallenge': challenge})
        self.assertEqual(self.pending_status['user_code'], 'ABCD-EFGH')
        public = json.dumps([self.pending_status, self.manager.status()])
        for value in ('private-access', 'private-refresh', 'private-authorization-code', 'd' * 64,
                      exchange['code_verifier'], 'must-not-reach-browser'):
            self.assertNotIn(value, public)
        setting = self.manager.credentials()
        self.assertEqual(Path(setting['token_file']).read_text(), 'private-access')
        self.assertEqual(os.stat(setting['token_file']).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.manager.session_file).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.manager.directory).st_mode & 0o777, 0o700)

    def test_refresh_preserves_original_run_token_path_and_account(self):
        self.sign_in()
        target = self.manager.credentials()
        self.clock += 3700
        self.response = {**self.response, 'access_token': 'rotated-access'}
        self.manager.refresh_for_submission(target)
        self.assertEqual(self.manager.credentials(), target)
        self.assertEqual(Path(target['token_file']).read_text(), 'rotated-access')
        self.assertTrue(any('grant_type=refresh_token' in url for url, _, _ in self.calls))

    def test_switching_accounts_cannot_submit_previous_accounts_run(self):
        self.sign_in()
        old = self.manager.credentials()
        self.account = {'id': 'user-b', 'username': 'other-researcher'}
        self.sign_in()
        self.assertNotEqual(old['token_file'], self.manager.credentials()['token_file'])
        self.assertFalse(Path(old['token_file']).exists())
        with self.assertRaisesRegex(ValueError, 'account that started'):
            self.manager.refresh_for_submission(old)
        self.manager.disconnect()
        self.assertEqual(self.manager.status()['state'], 'signed_out')
        self.assertFalse(self.manager.session_file.exists())

    def test_refresh_refuses_a_different_account_without_overwriting_original_token(self):
        self.sign_in()
        original = self.manager.credentials()
        self.account = {'id': 'user-b', 'username': 'other'}
        self.clock += 3700
        with self.assertRaisesRegex(ValueError, 'account changed'):
            self.manager.credentials()
        self.assertEqual(Path(original['token_file']).read_text(), 'private-access')

    def test_duplicate_start_reuses_attempt_and_cancelled_approval_does_not_save(self):
        with patch.object(login.threading, 'Thread') as worker:
            self.manager.start()
            self.manager.start()
            self.assertEqual(worker.call_count, 1)
        self.manager.disconnect()
        event = threading.Event()
        event.set()
        self.manager._login(event)
        self.assertFalse(self.manager.session_file.exists())

    def test_malformed_or_denied_login_stays_signed_out_and_never_leaks_error_data(self):
        for changes in ({'verificationUri': 'https://evil.example/cli/auth/verify?secret'},
                        {'supabaseUrl': 'http://identity.example'}, {'interval': 0},
                        {'userCode': '<script>'}, {'deviceCode': 'invalid'}):
            original = dict(self.config)
            self.config.update(changes)
            self.manager._login(Ready())
            self.assertEqual(self.manager.status()['state'], 'signed_out')
            self.assertFalse(self.manager.session_file.exists())
            self.config = original
        self.manager.request = lambda *a, **kw: (_ for _ in ()).throw(ValueError('private-access'))
        self.manager._login(Ready())
        self.assertNotIn('private-access', json.dumps(self.manager.status()))

    def test_custom_profile_credentials_are_not_read_or_replaced(self):
        self.manager.refresh_for_submission({'endpoint': 'https://other.example', 'token_file': '/custom/key'})
        self.assertEqual(self.calls, [])

    def test_pending_account_change_cannot_supply_run_credentials(self):
        self.sign_in()
        self.manager.pending = {}
        with self.assertRaisesRegex(ValueError, 'Finish Yukon sign-in'):
            self.manager.credentials()
        for invalid in (None, [], {'token_file': None}):
            with self.assertRaises(ValueError):
                self.manager.refresh_for_submission(invalid)

    def test_reloaded_session_status_makes_no_network_call(self):
        self.sign_in()
        other = login.YukonLogin(self.temp.name, api='https://api.example',
                                 request=lambda *a, **kw: self.fail('Status must be local'), clock=lambda: self.clock)
        self.assertEqual(other.status()['account'], self.account)
        self.assertNotIn('token', json.dumps(other.status()))

    def test_existing_sign_in_displays_only_its_github_avatar_without_network(self):
        picture = 'https://avatars.githubusercontent.com/u/42?v=4'
        def jwt(metadata):
            payload = base64.urlsafe_b64encode(json.dumps({'user_metadata': metadata}).encode()).decode().rstrip('=')
            return 'header.' + payload + '.signature'
        self.response['access_token'] = jwt({'avatar_url': picture, 'email': 'private@example.test'})
        self.sign_in()
        self.manager.request = lambda *a, **kw: self.fail('Avatar must use existing local sign-in')
        state = self.manager.status()
        self.assertEqual(state['avatar_url'], picture)
        self.assertEqual(state['account'], self.account)
        self.assertNotIn('private@example.test', json.dumps(state))
        self.assertNotIn(self.response['access_token'], json.dumps(state))
        for value in ('javascript:alert(1)', 'http://avatars.githubusercontent.com/u/42',
                      'https://avatars.githubusercontent.com.evil.test/u/42',
                      'https://secret@avatars.githubusercontent.com/u/42', ['invalid']):
            self.manager.token_path(self.account).write_text(jwt({'avatar_url': value}))
            self.assertIsNone(self.manager.status()['avatar_url'])
            self.assertEqual(self.manager.status()['state'], 'signed_in')
        self.manager.token_path(self.account).write_text('malformed token')
        self.assertIsNone(self.manager.status()['avatar_url'])


if __name__ == '__main__':
    unittest.main()
