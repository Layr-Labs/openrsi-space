"""Bedrock local access must not expand remote credential handoff."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.common import OpenRSIError
from openrsi_space.cli import build_parser
from openrsi_space.credentials import encode_provider_access, require_remote_models
from openrsi_space.contracts.accounting import pricing_schedule
from openrsi_space.integrations.dungeness.agent import model_profile
from openrsi_space.integrations.dungeness.local import credential_input, temporary_environment


class BedrockAccessTests(unittest.TestCase):
    def test_private_local_token_staging_cleanup_and_remote_rejection(self):
        provider = "amazon-bedrock-claude"
        secret = "synthetic-private-bedrock-token"
        args = build_parser()[0].parse_args([
            "local", "run", "fixture", "--provider-token-env", "BEDROCK_TEST_TOKEN"])
        with patch.dict(os.environ, {"BEDROCK_TEST_TOKEN": secret}):
            access = credential_input(args, {provider})
        with temporary_environment(access) as (path, environment):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("TESTBED_AWS_BEARER_TOKEN_BEDROCK=" + secret, path.read_text())
            self.assertNotIn(secret, json.dumps(environment))
        self.assertFalse(path.exists())
        self.assertEqual(access, {})
        with self.assertRaises(OpenRSIError):
            encode_provider_access({provider: secret})
        with self.assertRaisesRegex(OpenRSIError, "local-only"):
            require_remote_models([{"provider": provider}])

    def test_native_messages_selected_only_when_runtime_advertises_route(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "runtime-contract.json").write_text(json.dumps({
                "schema_version": 1, "runtime": "dungeness",
                "capabilities": ["cache-duration-accounting-v1"]}))
            with patch("openrsi_space.integrations.dungeness.providers.model_providers",
                       return_value={"amazon-bedrock-claude"}):
                result = model_profile(root, "us.anthropic.claude-opus-5-5",
                                       "amazon-bedrock-claude", pricing_schedule())
                self.assertEqual(result["api"], "anthropic-messages")
                self.assertEqual(result["upstream_id"], "anthropic/claude-opus-5.5")
            with patch("openrsi_space.integrations.dungeness.providers.model_providers",
                       return_value={"anthropic"}), self.assertRaises(OpenRSIError):
                model_profile(root, "us.anthropic.claude-opus-5-5",
                              "amazon-bedrock-claude", pricing_schedule())
