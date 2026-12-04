"""Canonical source preparation uses real Git and never runs problem code."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.build_backend import prepare
from openrsi_space.challenge.repository import source_digest
from openrsi_space.common import OpenRSIError


class ProblemBuildTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "canonical"
        self.source = self.repo / "problems/example/content/problem"
        self.source.mkdir(parents=True)
        (self.source / "description.md").write_text("Pinned statement\n")
        (self.source / "score.py").write_text("raise RuntimeError('Do not execute during build')\n")
        (self.source.parent.parent / "definition.json").write_text(json.dumps({
            "id": "example", "release": "v1", "title": "Example", "description": "Fixture"}))
        self.git("init", "--quiet")
        self.commit()
        self.client = self.root / "client"
        (self.client / "src/openrsi_space").mkdir(parents=True)
        self.lock = {
            "repository": str(self.repo), "commit": self.git("rev-parse", "HEAD"),
            "problems": [{"source": "problems/example/content/problem", "destination": "example",
                          "sha256": source_digest(self.source)}],
        }
        self.write_lock()
        self.target = self.client / "src/openrsi_space/problem-set/example"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture")

    def write_lock(self):
        (self.client / "src/openrsi_space/problem-sources.json").write_text(json.dumps(self.lock))

    def test_fetches_exact_revision_and_reuses_verified_content_offline(self):
        (self.source / "description.md").write_text("Later statement\n")
        self.commit()
        prepare(self.client)
        self.assertEqual((self.target / "description.md").read_text(), "Pinned statement\n")
        self.assertEqual(source_digest(self.target), self.lock["problems"][0]["sha256"])
        with patch("openrsi_space.build_backend.sync", side_effect=AssertionError("Unexpected fetch")):
            prepare(self.client)

    def test_wrong_checksum_does_not_install_content(self):
        self.lock["problems"][0]["sha256"] = "0" * 64
        self.write_lock()
        with self.assertRaisesRegex(OpenRSIError, "pinned checksum"):
            prepare(self.client)
        self.assertFalse(self.target.exists())

    def test_modified_content_is_rejected_and_preserved(self):
        prepare(self.client)
        path = self.target / "description.md"
        path.write_text("Local edit\n")
        with patch("openrsi_space.build_backend.sync", side_effect=AssertionError("Unexpected fetch")), \
                self.assertRaisesRegex(OpenRSIError, "Preserve any edits"):
            prepare(self.client)
        self.assertEqual(path.read_text(), "Local edit\n")

    def test_symlinks_and_floating_revisions_are_rejected(self):
        self.target.parent.mkdir(parents=True)
        self.target.symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(OpenRSIError, "symbolic"):
            prepare(self.client)
        self.lock["commit"] = "main"
        self.write_lock()
        with self.assertRaisesRegex(OpenRSIError, "exact source commit"):
            prepare(self.client)
