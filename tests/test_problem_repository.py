"""Real Git downloads and offline discovery; no evaluator or model execution."""
import json
from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.common import OpenRSIError
from openrsi_space.challenge.repository import discover, installed, pull, sync


class ProblemRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet")
        for directory, identity in (("problems/stable", "stable"), ("beta/experimental", "experimental")):
            folder = self.repo / directory
            folder.mkdir(parents=True)
            (folder / "definition.json").write_text(json.dumps({
                "id": identity, "release": "v1", "title": identity, "description": "Example",
                "evaluator": {"score": ["must-not-execute"]}}))
            (folder / "build.sh").write_text("exit 99\n")
        self.commit()
        self.state = self.root / "state"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture")

    def sync(self, **kwargs):
        return sync(self.state, repository=str(self.repo), ref="HEAD", **kwargs)

    def test_sync_lists_both_tracks_and_pull_does_not_execute_builds(self):
        result = self.sync(include_beta=True)
        self.assertEqual({p["id"] for p in result["problems"]}, {"stable", "experimental"})
        self.assertEqual(result["repository"]["commit"], self.git("rev-parse", "HEAD"))
        output = self.root / "editable"
        copied = pull(self.state, "experimental", output)
        self.assertEqual(copied["track"], "beta")
        self.assertTrue((output / "build.sh").is_file())
        (output / "build.sh").write_text("edited")
        self.assertEqual(installed(self.state), result)
        with self.assertRaisesRegex(OpenRSIError, "already exists"):
            pull(self.state, "experimental", output)

    def test_stable_only_is_a_view_and_new_revision_preserves_old_snapshot(self):
        first = self.sync()
        self.assertEqual([p["id"] for p in first["problems"]], ["stable"])
        self.assertEqual(len(self.sync(include_beta=True)["problems"]), 2)
        self.assertEqual([p["id"] for p in self.sync()["problems"]], ["stable"])
        with self.assertRaisesRegex(OpenRSIError, "Unknown source problem"):
            pull(self.state, "experimental", self.root / "excluded")
        old = Path(first["checkout"])
        (self.repo / "problems/stable/new.txt").write_text("second revision")
        self.commit()
        second = self.sync()
        self.assertNotEqual(first["repository"]["commit"], second["repository"]["commit"])
        self.assertFalse((old / "problems/stable/new.txt").exists())
        self.assertTrue((Path(second["checkout"]) / "problems/stable/new.txt").exists())

    def test_modified_cached_bytes_or_executable_mode_cannot_be_reused(self):
        result = self.sync()
        path = Path(result["checkout"]) / "problems/stable/build.sh"
        path.chmod(path.stat().st_mode ^ 0o100)
        with self.assertRaisesRegex(OpenRSIError, "changed"):
            installed(self.state)
        with self.assertRaisesRegex(OpenRSIError, "changed"):
            self.sync()

    def test_duplicate_id_and_symlink_are_rejected(self):
        definition = self.repo / "beta/experimental/definition.json"
        data = json.loads(definition.read_text())
        data["id"] = "stable"
        definition.write_text(json.dumps(data))
        self.assertEqual([p["id"] for p in discover(self.repo, commit="a" * 40)["problems"]], ["stable"])
        with self.assertRaisesRegex(OpenRSIError, "duplicate"):
            discover(self.repo, commit="a" * 40, include_beta=True)
        data["id"] = "experimental"
        definition.write_text(json.dumps(data))
        (self.repo / "beta/experimental/link").symlink_to(self.repo / "problems/stable")
        self.commit()
        with self.assertRaisesRegex(OpenRSIError, "unsupported paths"):
            self.sync()

    def test_git_option_cannot_be_used_as_a_ref(self):
        with self.assertRaisesRegex(OpenRSIError, "branch, tag or commit"):
            sync(self.state, repository=str(self.repo), ref="--upload-pack=command")

    def test_cli_lists_and_shows_synced_beta_without_contacting_a_server(self):
        from openrsi_space.cli import main
        self.sync(include_beta=True)
        for command in (["list"], ["show", "experimental"]):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--state", str(self.state), "problem", *command]), 0)
            self.assertIn("experimental", output.getvalue())

    def test_cli_sync_requires_explicit_beta_opt_in_each_time(self):
        from openrsi_space.cli import main
        for flags, expected in (([], {"stable"}), (["--include-beta"], {"stable", "experimental"}),
                                ([], {"stable"})):
            with self.subTest(flags=flags), redirect_stdout(io.StringIO()) as output:
                with patch("openrsi_space.challenge.repository.sync",
                           side_effect=lambda state, **kwargs: sync(state, repository=str(self.repo), **kwargs)):
                    self.assertEqual(main(["--state", str(self.state), "problem", "sync", "--ref", "HEAD", *flags]), 0)
            self.assertEqual({p["id"] for p in json.loads(output.getvalue())["problems"]}, expected)

    def test_sync_cannot_change_an_existing_ecdsa_submission_contract(self):
        from harness_fixture import create_harness
        from openrsi_space.client.evaluations import request_body
        from openrsi_space.client.local_check import request_identity
        self.enterContext(patch.dict("os.environ", {"OPENRSI_STATE": str(self.state)}))
        harness = self.root / "harness"
        create_harness(harness)
        before = request_body(harness, "https://verifier.example.test")
        definition = self.repo / "problems/stable/definition.json"
        data = json.loads(definition.read_text())
        data.update(id="ecdsa.fail", release="v99")
        definition.write_text(json.dumps(data))
        self.commit()
        self.sync()
        self.assertEqual(installed(self.state)["problems"][0]["release"], "v99")
        after = request_body(harness, "https://verifier.example.test")
        self.assertEqual(after["problem_set"], before["problem_set"])
        self.assertEqual(request_identity(after), request_identity(before))
        self.assertEqual(after["problem_set"][0]["release"], "v1")
