import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/local-dashboard"))
import starter_harnesses
import draft_local_run
from harness_registry import HarnessRegistry
from openrsi_space.integrations.dungeness.stock_adapter import Recovery, AdapterFailure


class StockHarnessesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_fresh_workspace_has_two_self_contained_stock_versions_and_preserves_edits(self):
        (self.root / "state").mkdir()
        registry = HarnessRegistry(self.root / "state")
        starter_harnesses.prepare(self.root, registry)
        starters = starter_harnesses.available(self.root)
        self.assertEqual([s["name"] for s in starters], ["Codex Stock", "Claude Code Stock"])
        for item in starters:
            folder = Path(item["path"])
            self.assertTrue((folder / "dungeness_client.py").is_file())
            self.assertIn("run_cli", (folder / "agent.py").read_text())
        edited = Path(starters[0]["path"]) / "agent.py"
        edited.write_text("# User edits\n")
        starter_harnesses.prepare(self.root, registry)
        self.assertEqual(edited.read_text(), "# User edits\n")
        self.assertEqual(len(registry.items()), 2)
        with self.assertRaisesRegex(ValueError, "OpenAI model access"):
            starter_harnesses.validate_access(self.root, starters[0]["path"],
                {"model": {"provider": "none"}})
        with self.assertRaisesRegex(ValueError, "Anthropic model access"):
            starter_harnesses.validate_access(self.root, starters[1]["path"],
                {"model": {"provider": "openai-chatgpt"}})

    def test_stock_update_preserves_v1_and_registers_v2_in_same_harness(self):
        registry = HarnessRegistry(self.root)
        with patch.object(starter_harnesses, "VERSION", "v1"):
            starter_harnesses.prepare(self.root, registry)
            old = starter_harnesses.available(self.root)
        source = Path(old[0]["path"]) / "agent.py"
        source.write_text("# Existing user work\n")
        identities = {h["id"] for h in registry.items()}
        starter_harnesses.prepare(self.root, registry)
        starter_harnesses.prepare(self.root, registry)
        self.assertEqual(source.read_text(), "# Existing user work\n")
        self.assertEqual({h["id"] for h in registry.items()}, identities)
        for harness in registry.items():
            self.assertEqual({v["version"] for v in harness["versions"]}, {"v1", "v2"})
        self.assertTrue(all(s["version"] == "v2" for s in starter_harnesses.available(self.root)))

    def test_claude_keychain_is_read_only_on_launch_and_drops_refresh_token(self):
        with patch.object(draft_local_run.sys, "platform", "darwin"), patch.object(
                draft_local_run.subprocess, "run") as run:
            options = draft_local_run.access_options(self.root)
            self.assertIn("claude", [x["id"] for x in options])
            config = draft_local_run.settings({"access": "claude", "model": {
                "name": "claude-opus-5-5", "reasoning_effort": "high"}}, self.root)
            run.assert_not_called()
            run.return_value.stdout = json.dumps({"claudeAiOauth": {
                "accessToken": "selected", "refreshToken": "never-export", "expiresAt": 9999999999999}}).encode()
            selected = draft_local_run.credential_document(config)
            self.assertEqual(selected["CLAUDE_ACCESS_TOKEN"], "selected")
            self.assertNotIn("never-export", json.dumps(selected))
            self.assertEqual(run.call_count, 1)

    def recovery(self):
        return Recovery("http://gateway/v1", "testbed", "assigned", 100, self.root,
                        sleeper=Mock(), clock=lambda: 0)

    def rejection(self, info, headers=None):
        return HTTPError("http://gateway/v1/responses", 429, "error", headers or {},
                         io.BytesIO(json.dumps({"error": info}).encode()))

    def test_stop_wins_and_no_credentials_are_logged(self):
        recovery = self.recovery()
        recovery.opener.open = Mock(side_effect=self.rejection({
            "error_schema_version": 1, "code": "model_budget_exhausted", "run_action": "stop",
            "retryable": True, "message": "private prompt or credential"}))
        with self.assertRaises(AdapterFailure):
            recovery.call("responses", {"model": "assigned"})
        self.assertTrue(recovery.stop.is_set())
        self.assertEqual(recovery.opener.open.call_count, 1)
        self.assertNotIn("private", (self.root / "recovery-stop.json").read_text())
        self.assertNotIn("private", json.dumps(recovery.failure))
        with self.assertRaises(AdapterFailure):
            recovery.call("responses", {"model": "assigned"})
        self.assertEqual(recovery.opener.open.call_count, 1)

    def test_retry_after_and_no_initial_output_cap(self):
        recovery = self.recovery()
        response = io.BytesIO(b'{"status":"completed"}')
        response.headers = {"Content-Type": "application/json"}
        recovery.opener.open = Mock(side_effect=[
            self.rejection({"error_schema_version": 1, "run_action": "continue",
                            "retryable": True, "code": "provider_rate_limited"}, {"Retry-After": "20"}),
            response])
        recovery.call("responses", {"model": "assigned", "input": [{"encrypted": "opaque"}],
                                    "client_metadata": {"session_id": "local-telemetry"}})
        recovery.sleep.assert_called_once_with(20)
        sent = [json.loads(c.args[0].data) for c in recovery.opener.open.call_args_list]
        self.assertEqual(sent[0], sent[1])
        self.assertNotIn("max_output_tokens", sent[0])
        self.assertNotIn("client_metadata", sent[0])
        with self.assertRaises(AdapterFailure):
            self.recovery().pause({"Retry-After": "604800"}, 0)

    def test_corrects_only_explicit_undispatched_reservation_preserving_history(self):
        recovery = self.recovery()
        payload = {"model": "assigned", "max_tokens": 1000,
                   "messages": [{"signature": "opaque", "content": [{"type": "thinking"}]}]}
        info = {"action": "correct_request", "code": "model_token_reservation_rejected",
                "upstream_request_sent": False}
        fixed = recovery.correct(payload, info)
        self.assertEqual(fixed["max_tokens"], 500)
        self.assertEqual(fixed["messages"], payload["messages"])
        self.assertEqual(payload["max_tokens"], 1000)
        self.assertIsNone(recovery.correct(payload, {**info, "upstream_request_sent": True}))
        self.assertIsNone(recovery.correct({"model": "assigned"}, info))

    def test_partial_stream_is_not_replayed_or_delivered(self):
        for operation, data in [
            ("responses", b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'),
            ("messages", b'data: {"type":"content_block_delta","delta":{"text":"partial"}}\n\n')]:
            with self.subTest(operation=operation):
                recovery = self.recovery()
                response = io.BytesIO(data)
                response.headers = {"Content-Type": "text/event-stream"}
                recovery.opener.open = Mock(return_value=response)
                with self.assertRaisesRegex(AdapterFailure, "stream_missing_completion"):
                    recovery.call(operation, {"model": "assigned", "stream": True})
                self.assertEqual(recovery.opener.open.call_count, 1)
        recovery = self.recovery()
        recovery.validate_completion(b'data: {"type":"message_stop"}\n\n', 'text/event-stream', 'messages')

    def test_subscription_keeps_required_headers_on_retry(self):
        recovery = self.recovery()
        recovery.base_url = 'http://gateway/model/claude-subscription/v1'
        response = io.BytesIO(b'{"type":"message","stop_reason":"end_turn"}')
        response.headers = {"Content-Type": "application/json"}
        recovery.opener.open = Mock(side_effect=[
            self.rejection({"error_schema_version": 1, "run_action": "continue",
                            "retryable": True, "code": "provider_rate_limited"}),
            response])
        recovery.call('messages', {'model': 'assigned'}, {'anthropic-version': '2023-06-01'})
        for call in recovery.opener.open.call_args_list:
            self.assertIn('oauth-2025-04-20', call.args[0].get_header('Anthropic-beta'))
            self.assertEqual(call.args[0].get_header('Anthropic-version'), '2023-06-01')


if __name__ == "__main__":
    unittest.main()
