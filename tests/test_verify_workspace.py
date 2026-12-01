import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import signal
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch


script = Path(__file__).resolve().parents[1] / "script/verify-workspace.py"
spec = importlib.util.spec_from_file_location("verify_workspace", script)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


class VerifyWorkspaceTests(unittest.TestCase):
    def test_harness_tag_matches_classic_and_buildkit_logs(self):
        tag = "openrsi-local-" + "a" * 32 + ":latest"
        for line in (
            f"Successfully tagged {tag}",
            f"#12 naming to docker.io/library/{tag} done",
            f"#12 naming to docker.io/library/{tag} 0.0s",
            f"#12 naming to docker.io/library/{tag} 0.0s done",
        ):
            with self.subTest(line=line):
                self.assertEqual(re.findall(verify.HARNESS_TAG, f"Build output\n{line}\n", re.M), [tag])

    def test_reports_assertion_rejects_a_failure_without_the_marker(self):
        log = "AssertionError [ERR_ASSERTION]: A different check failed\nmake: *** [check] Error 1"
        self.assertFalse(verify.reports_assertion(log, "The Docker leg leaked harness images"))

    def test_docker_cleanup_only_removes_containers_from_this_workspace(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory) / "scratch"
            evidence = {"docker_cleanup": [], "cleanup_errors": []}
            env = {}
            listings = ("beta yukon-commons-beta\nmail yukon-commons-beta-mail\n"
                        "neighbor other-workspace\nowned disposable-workspace")

            def inspect(argv, _env):
                sources = {"beta": workspace.with_name("commons-beta"),
                           "mail": workspace.with_name("commons-mail"),
                           "neighbor": workspace.with_name("scratch-other"),
                           "owned": workspace / "echo42-run"}
                return CompletedProcess(argv, 0, json.dumps([
                    {"Type": "bind", "Source": str(sources[argv[-1]])},
                ]), stderr="")

            with patch.object(verify, "run", side_effect=inspect), patch.object(
                verify, "capture", side_effect=[listings, ""]
            ) as capture:
                self.assertEqual(verify.cleanup_docker(workspace, env, evidence), ["disposable-workspace"])

            self.assertEqual(capture.call_args_list, [
                call(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], env),
                call(["docker", "rm", "-f", "owned"], env),
            ])
            self.assertEqual(evidence, {"docker_cleanup": ["owned"], "cleanup_errors": []})

    def test_signal_group_refuses_own_process_group(self):
        with patch.object(os, "killpg") as kill:
            with self.assertRaisesRegex(verify.VerificationError, "wrapper's process group"):
                verify.signal_group(os.getpgrp(), signal.SIGTERM, {})
            kill.assert_not_called()

    def test_sanitize_redacts_home_and_username_paths(self):
        username = pwd.getpwuid(os.getuid()).pw_name
        self.assertEqual(verify.sanitize(str(Path.home() / "run.log")), "<home>/run.log")
        self.assertEqual(verify.sanitize(f"/external/{username}/run.log"), "/external/[user]/run.log")
