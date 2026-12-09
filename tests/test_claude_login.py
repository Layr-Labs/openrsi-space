"""Saved Claude login import uses synthetic credentials only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.cli import build_parser
from openrsi_space.common import OpenRSIError
from openrsi_space.credentials import claude_access, encode_provider_access
from openrsi_space.integrations.dungeness.local import credential_input, temporary_environment


class ClaudeLoginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / 'claude'
        self.config.mkdir()
        self.source = self.config / '.credentials.json'
        self.login = {'accessToken': 'synthetic-claude-token', 'refreshToken': 'never-copy-refresh',
                      'expiresAt': int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp() * 1000)}
        self.source.write_text(json.dumps({'claudeAiOauth': self.login}))
        self.args = build_parser()[0].parse_args(['local', 'run', str(self.root / 'harness')])
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.config)}, clear=True).start()
        patch('openrsi_space.credentials.sys.platform', 'linux').start()

    def test_automatic_import_staging_cleanup_and_remote_rejection(self):
        before = self.source.read_bytes()
        access = credential_input(self.args, {'claude-subscription'})
        self.assertEqual(set(access['claude-subscription']), {'access_token', 'expires_at'})
        self.assertEqual(access['claude-subscription']['access_token'], self.login['accessToken'])
        with self.assertRaises(OpenRSIError):
            encode_provider_access(access)
        with temporary_environment(access) as (env_file, environment):
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            self.assertIn(self.login['accessToken'], env_file.read_text())
            self.assertNotIn(self.login['refreshToken'], env_file.read_text())
            self.assertNotIn(self.login['accessToken'], json.dumps(environment))
        self.assertFalse(env_file.exists())
        self.assertEqual(access, {})
        self.assertEqual(self.source.read_bytes(), before)

    def test_default_home_login(self):
        with patch.dict(os.environ, {}, clear=True), patch('pathlib.Path.home', return_value=self.root):
            self.config.rename(self.root / '.claude')
            self.assertEqual(claude_access(self.args.package)['access_token'], self.login['accessToken'])

    def test_missing_expired_wrong_or_malformed_login_gives_safe_action(self):
        cases = [None, b'not-json-secret', b'[]', b'null', b'{"apiKey":"not-a-subscription"}',
                 *[json.dumps({'claudeAiOauth': {**self.login, **change}}).encode() for change in (
                     {'expiresAt': 0}, {'expiresAt': True}, {'expiresAt': '9999999999999'},
                     {'accessToken': None}, {'accessToken': 'bad\nsecret'}, {'expiresAt': 10**1000})]]
        for raw in cases:
            with self.subTest(raw=raw is None):
                self.source.unlink(missing_ok=True)
                if raw is not None:
                    self.source.write_bytes(raw)
                with self.assertRaisesRegex(OpenRSIError, 'claude auth login') as caught:
                    claude_access(self.args.package)
                self.assertNotIn('secret', str(caught.exception))
                self.assertNotIn(self.login['accessToken'], str(caught.exception))

    def test_explicit_map_wins_and_other_providers_do_not_import(self):
        path = self.root / 'explicit.json'
        path.write_text(json.dumps({'claude-subscription': claude_access(self.args.package)}))
        self.args.provider_access_file = str(path)
        with patch('openrsi_space.credentials.claude_access', side_effect=AssertionError('implicit read')):
            self.assertIn('claude-subscription', credential_input(self.args, {'claude-subscription'}))
            self.args.provider_access_file = None
            for providers in ({'anthropic'}, {'openai-chatgpt'}, {'claude-subscription', 'openai-chatgpt'}):
                with self.assertRaises(OpenRSIError):
                    credential_input(self.args, providers)

    def test_packaged_login_and_symlink_rejected_before_read(self):
        for package in (self.config, self.root):
            with self.assertRaisesRegex(OpenRSIError, 'outside'):
                claude_access(package)
        target = self.root / 'harness'
        target.mkdir()
        (target / 'login.json').write_bytes(self.source.read_bytes())
        self.source.unlink()
        self.source.symlink_to(target / 'login.json')
        with self.assertRaisesRegex(OpenRSIError, 'outside'):
            claude_access(target)

    def test_native_store_is_captured_privately_and_custom_selection_is_respected(self):
        raw = json.dumps({'claudeAiOauth': self.login}).encode()
        with patch('openrsi_space.credentials.sys.platform', 'darwin'), \
             patch.dict(os.environ, {}, clear=True), \
             patch('openrsi_space.credentials.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, raw, b'')
            self.assertEqual(claude_access(self.args.package)['access_token'], self.login['accessToken'])
            self.assertEqual(run.call_args.args[0], ['/usr/bin/security', 'find-generic-password',
                                                   '-s', 'Claude Code-credentials', '-w'])
            self.assertTrue(run.call_args.kwargs['capture_output'])
            with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.config),
                                         'CLAUDE_KEYCHAIN_ITEM': 'selected-entry'}):
                claude_access(self.args.package)
                self.assertEqual(run.call_args.args[0][-2], 'selected-entry')
            run.reset_mock()
            with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.root / 'missing')}):
                with self.assertRaisesRegex(OpenRSIError, 'custom Claude configuration'):
                    claude_access(self.args.package)
                run.assert_not_called()

    def test_native_store_failure_does_not_leak_output_or_fallback_on_denial(self):
        with patch('openrsi_space.credentials.sys.platform', 'darwin'), \
             patch.dict(os.environ, {'CLAUDE_KEYCHAIN_ITEM': 'selected-entry'}), \
             patch('openrsi_space.credentials.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 44, b'', b'')
            self.assertEqual(claude_access(self.args.package)['access_token'], self.login['accessToken'])
            run.return_value = subprocess.CompletedProcess([], 1, b'private-output', b'private-error')
            with self.assertRaisesRegex(OpenRSIError, 'Allow credential access') as caught:
                claude_access(self.args.package)
            self.assertNotIn('private', str(caught.exception))
            run.side_effect = subprocess.TimeoutExpired('security', 30, output=b'private-output')
            with self.assertRaisesRegex(OpenRSIError, 'claude auth login') as caught:
                claude_access(self.args.package)
            self.assertNotIn('private', str(caught.exception))
