"""Persistent draft lifecycle, independent of Docker, accounts and the selected Mac VM."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
sys.path.insert(0, str(DASH))
from problem_registry import ProblemRegistry, source_identity


class ProjectsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "problem"
        self.source.mkdir()
        (self.source / "definition.json").write_text('{"title":"A new problem"}')
        self.state = self.root / "state"
        self.registry = ProblemRegistry(self.state, self.root, self.root / "tools")

    def register(self):
        return self.registry.register({"path": str(self.source)})[0]

    def report(self, project, *, passed=True, gaps=None):
        delivery = self.root / "delivery"
        delivery.mkdir()
        value = {"version": 2, "kind": "problem-check", "passed": passed,
                 "source_sha256": source_identity(self.source),
                 "runtime": {"backend": "docker"}, "compatibility": {"passed": passed},
                 "verification_gaps": gaps or []}
        (delivery / "report.json").write_text(json.dumps(value))
        self.registry.record_check({"project_id": project["id"], "check_id": "c" * 32,
                                    "directory": str(delivery)})
        return delivery

    def test_brief_survives_restart_and_agent_attaches_incomplete_folder(self):
        saved, created = self.registry.register({"request_id": "a" * 32, "brief": {"name": "Idea", "description": "A task"}})
        self.assertTrue(created)
        restored = ProblemRegistry(self.state, self.root)
        self.assertEqual(restored.snapshot()["items"][0]["brief"]["name"], "Idea")
        linked, created = restored.register({"project_id": saved["id"], "path": str(self.source)})
        self.assertFalse(created)
        self.assertEqual(linked["id"], saved["id"])
        self.assertEqual(linked["status"], "registered")
        self.assertEqual(linked["revisions"][0]["revision"], 1)
        self.assertEqual(restored.register({"path": str(self.source)})[0]["id"], saved["id"])

    def test_import_retry_does_not_restore_stale_browser_brief(self):
        original = {"request_id": "b" * 32, "brief": {"name": "Original"}}
        saved, _ = self.registry.register(original)
        self.registry.register({"project_id": saved["id"], "brief": {"name": "Edited"}})
        retried, created = self.registry.register(original)
        self.assertFalse(created)
        self.assertEqual(retried["brief"]["name"], "Edited")
        self.assertEqual(len(self.registry.items()), 1)

    def test_explicit_relocation_preserves_project_and_evidence_and_retries(self):
        project = self.register()
        self.report(project)
        target = self.root / "beta" / "problem"
        target.parent.mkdir()
        self.source.rename(target)
        body = {"project_id": project["id"], "path": str(target),
                "relocate_from": str(self.source)}
        with self.assertRaisesRegex(ValueError, "relocate_from"):
            self.registry.register({k: v for k, v in body.items() if k != "relocate_from"})
        for _ in range(2):
            moved, created = self.registry.register(body)
            self.assertFalse(created)
            self.assertEqual(moved["id"], project["id"])
            self.assertEqual(moved["path"], str(target))
            self.assertEqual(len(moved["checks"]), 1)
            self.assertEqual(len(moved["revisions"]), 1)
            self.assertEqual(len(moved["relocations"]), 1)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.registry.register({**body, "relocate_from": str(self.root / "wrong")})

    def test_relocation_cannot_replace_existing_source_or_another_project(self):
        project = self.register()
        target = self.root / "other"
        target.mkdir()
        (target / "definition.json").write_text('{"title":"Other"}')
        body = {"project_id": project["id"], "path": str(target),
                "relocate_from": str(self.source)}
        with self.assertRaisesRegex(ValueError, "Move the original"):
            self.registry.register(body)
        self.registry.register({"path": str(target)})
        self.source.rename(self.root / "moved")
        with self.assertRaisesRegex(ValueError, "already attached"):
            self.registry.register(body)

    def test_relocation_handoff_waits_for_active_work_and_keeps_project(self):
        project = self.register()
        items = self.registry.items()
        items[0]["runs"].append({"directory": str(self.root / "run"), "managed": True, "started_at": 0})
        self.registry.save(items)
        target = self.root / "relocated"
        self.source.rename(target)
        handoff = {"version": 1, "kind": "openrsi-problem-handoff", "request_id": "e" * 32,
                   "project_id": project["id"], "path": str(target), "relocate_from": str(self.source)}
        with patch("problem_registry.jobs.active", return_value=True):
            with self.assertRaisesRegex(ValueError, "active draft"):
                self.registry.import_handoff(handoff)
        with patch("problem_registry.jobs.active", return_value=False):
            result = self.registry.import_handoff(handoff)
        self.assertEqual(result["project_id"], project["id"])
        self.assertEqual(result["project"]["path"], str(target))
        self.assertEqual(len(result["project"]["runs"]), 1)

    def test_repeated_brief_reuses_one_draft_after_source_registration(self):
        brief = {"description": "https://example.com/challenge", "direction": "lower"}
        first, _ = self.registry.register({"request_id": "a" * 32, "brief": brief})
        self.registry.register({"project_id": first["id"], "path": str(self.source)})
        repeated, created = self.registry.register({"request_id": "b" * 32, "brief": brief})
        self.assertFalse(created)
        self.assertEqual(repeated["id"], first["id"])
        self.assertEqual(repeated["path"], str(self.source.resolve()))
        self.assertEqual(len(self.registry.items()), 1)
        changed, created = self.registry.register({"brief": {**brief, "rules": "Different scoring"}})
        self.assertTrue(created)
        self.assertNotEqual(changed["id"], first["id"])

    def test_current_source_required_but_publication_gaps_do_not_block_local_tests(self):
        project = self.register()
        self.report(project, gaps=["Redistribution review pending"])
        self.assertTrue(self.registry.snapshot()["items"][0]["runnable"])
        (self.source / "new.py").write_text("print(42)")
        view = self.registry.snapshot()["items"][0]
        self.assertEqual(view["status"], "outdated")
        self.assertFalse(view["runnable"])
        updated, _ = self.registry.register({"project_id": project["id"], "path": str(self.source)})
        self.assertEqual(len(updated["revisions"]), 2)
        self.assertEqual(len(updated["checks"]), 1)

    def test_failed_check_does_not_block_trying_registered_source(self):
        project = self.register()
        folder = self.report(project, passed=False)
        value = json.loads((folder / "report.json").read_text())
        value["error"] = "Unsupported capability: isolated-candidate-subprocess-v1"
        (folder / "report.json").write_text(json.dumps(value))
        view = self.registry.snapshot()["items"][0]
        self.assertTrue(view["runnable"])
        self.assertFalse(view["local_complete"])
        self.assertIn("isolated-candidate", view["checks"][0]["report"]["error"])

    def test_completion_requires_current_checks_and_repeated_valid_reference(self):
        project = self.register()
        delivery = self.report(project, gaps=["Publication review pending"])
        path = delivery / "report.json"
        report = json.loads(path.read_text())
        self.assertFalse(self.registry.snapshot()["items"][0]["local_complete"])
        attempt = {"status": "evaluated", "score": 0}
        report["checks"] = [{"name": "reference-harness", "passed": True,
                             "attempts": [attempt, attempt]}]
        path.write_text(json.dumps(report))
        self.assertTrue(self.registry.snapshot()["items"][0]["local_complete"])
        for attempts in ([attempt], [attempt, {"status": "evaluated", "score": 1}],
                         [{"status": "invalid", "score": 0}] * 2,
                         [{"status": "evaluated", "score": None}] * 2):
            report["checks"][0]["attempts"] = attempts
            path.write_text(json.dumps(report))
            self.assertFalse(self.registry.snapshot()["items"][0]["local_complete"])
        report["checks"][0]["attempts"] = [attempt, attempt]
        path.write_text(json.dumps(report))
        (self.source / "edited.txt").write_text("Changed source")
        self.assertFalse(self.registry.snapshot()["items"][0]["local_complete"])

    def test_early_failure_without_source_identity_is_not_claimed_outdated(self):
        project = self.register()
        folder = self.report(project, passed=False)
        value = json.loads((folder / "report.json").read_text())
        value.update(source_sha256=None, error="Evaluator adapter is incomplete")
        (folder / "report.json").write_text(json.dumps(value))
        view = self.registry.snapshot()["items"][0]
        self.assertEqual(view["status"], "failed")
        self.assertFalse(view["outdated"])
        self.assertTrue(view["runnable"])
        # A malformed passing report cannot claim evaluator checks are complete.
        value.update(passed=True, compatibility={"passed": True})
        (folder / "report.json").write_text(json.dumps(value))
        self.assertFalse(self.registry.snapshot()["items"][0]["local_complete"])

    def test_symlink_and_incomplete_drafts_are_saved_without_execution(self):
        (self.source / "secret").symlink_to(self.root / "outside")
        view = self.register()
        self.assertEqual(view["status"], "blocked")
        self.assertIsNotNone(view.get("source_error"))
        (self.source / "secret").unlink()
        self.assertEqual(self.registry.snapshot()["items"][0]["status"], "registered")

    def test_archive_keeps_evidence_and_can_be_restored(self):
        project = self.register()
        self.report(project)
        self.registry.register({"project_id": project["id"], "archived": True})
        self.assertEqual(self.registry.snapshot()["items"][0]["status"], "archived")
        with self.assertRaisesRegex(ValueError, "Restore"):
            self.registry.start({"project_id": project["id"], "request_id": "d" * 32})
        self.registry.register({"project_id": project["id"], "archived": False})
        self.assertEqual(len(self.registry.snapshot()["items"][0]["checks"]), 1)

    def test_jobs_are_idempotent_and_do_not_use_mac_run_path(self):
        project = self.register()
        scripts = self.registry.tools / "script"
        scripts.mkdir(parents=True)
        (scripts / "problem.py").write_text("")
        (scripts / "problem_check.py").write_text("")
        body = {"project_id": project["id"], "request_id": "d" * 32, "runtime": "docker"}
        with patch("problem_registry.jobs.start") as start:
            self.registry.start(body)
            self.registry.start(body)
            self.assertEqual(start.call_count, 1)
            self.assertIn("--no-register", start.call_args.args[1])
            self.assertIn("--local-only", start.call_args.args[1])
        with self.assertRaisesRegex(ValueError, "different settings"):
            self.registry.start({**body, "runtime": "selected"})

    def test_corrupt_registry_preserved_and_reported(self):
        self.registry.path.write_text("not json")
        self.assertIn("error", self.registry.snapshot())
        self.assertEqual(self.registry.path.read_text(), "not json")

    def test_handoff_import_is_repeatable_and_never_executes(self):
        body = {"version": 1, "kind": "openrsi-problem-handoff", "request_id": "f" * 32,
                "path": str(self.source), "deliveries": [str(self.root / "external-check")]}
        with patch("problem_registry.jobs.start", side_effect=AssertionError("Import cannot execute")):
            first = self.registry.import_handoff(body)
            second = self.registry.import_handoff(body)
        self.assertEqual(first["project_id"], second["project_id"])
        self.assertEqual(len(second["project"]["checks"]), 1)
        self.assertEqual(second["project"]["checks"][0]["state"], "awaiting_report")
        self.assertTrue(second["project"]["runnable"])
        self.assertFalse(second["project"]["local_complete"])
        with self.assertRaises(ValueError):
            self.registry.import_handoff({**body, "command": ["echo", "unsafe"]})

    def test_api_requires_auth_and_rejects_other_browser_origins(self):
        # Reuse HTTP request fixtures without starting a server or changing live state.
        spec = importlib.util.spec_from_file_location("dashboard_fixtures", Path(__file__).with_name("test_dashboard.py"))
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        test = fixture.DashboardTest()
        test.setUp()
        self.addCleanup(test.doCleanups)
        for headers, expected in (({"Authorization": ""}, 401), ({"Origin": "https://evil.example"}, 403)):
            code, _ = test.request("/api/problem-projects", {"brief": {"name": "Draft"}}, headers)
            self.assertEqual(code, expected)
        code, result = test.request("/api/problem-projects", {"request_id": "e" * 32, "brief": {"name": "Draft"}})
        self.assertEqual(code, 201)
        code, result = test.request("/api/problem-projects", method="GET")
        self.assertEqual(code, 200)
        self.assertEqual(result["items"][0]["brief"]["name"], "Draft")


if __name__ == "__main__":
    unittest.main()
