import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "script/verify.py"
SPEC = importlib.util.spec_from_file_location("verify_loop", SCRIPT)
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)


class VerifyLoopTests(unittest.TestCase):
    def test_scratch_path_is_redacted_whatever_json_would_escape(self):
        for scratch in ('/tmp/quo"te/openrsi-verify-x', "/tmp/back\\slash/openrsi-verify-x",
                        "/tmp/caf\u00e9 \u6f22/openrsi-verify-x", "/tmp/line\nbreak/openrsi-verify-x"):
            evidence = {"failure": f"Red: {scratch}/work is missing", f"{scratch}/key": None, "passed": False,
                        "commands": [{"argv": [f"{scratch}/venv/bin/python", "-I"], "exit": 1, "seconds": 0.1}]}
            with self.subTest(scratch=scratch):
                shown = verify.redact(evidence, scratch)
                self.assertEqual(shown, {
                    "failure": "Red: $SCRATCH/work is missing", "$SCRATCH/key": None, "passed": False,
                    "commands": [{"argv": ["$SCRATCH/venv/bin/python", "-I"], "exit": 1, "seconds": 0.1}]})
                self.assertNotIn("openrsi-verify-x", json.dumps(shown))
                # OSError.__str__ shows repr(filename): the backslash and the newline arrive escaped.
                missing = FileNotFoundError(2, "No such file or directory", f"{scratch}/work")
                self.assertEqual(verify.redact(str(missing), scratch),
                                 "[Errno 2] No such file or directory: '$SCRATCH/work'")

    def test_command_that_outlives_its_timeout_is_killed_and_fails(self):
        done = verify.run(sys.executable, "-c", "import time; time.sleep(60)", timeout=1)
        self.assertEqual((done.returncode, done.stdout), (124, ""))
        self.assertEqual(done.stderr, f"{sys.executable} did not finish in 1 seconds")
        self.assertEqual(verify.COMMANDS[-1]["exit"], 124)
        with self.assertRaisesRegex(verify.Red, "did not finish in 1 seconds"):
            verify.passed(done)

    def test_setup_failure_leaves_no_server(self):
        servers = []

        class Recorded(verify.ThreadingHTTPServer):
            def __init__(self, *args):
                super().__init__(*args)
                servers.append(self)

        with tempfile.TemporaryDirectory() as temporary, patch.object(verify, "ThreadingHTTPServer", Recorded):
            (Path(temporary) / "work").mkdir()
            with self.assertRaises(FileExistsError):
                verify.start(Path(temporary), {})
            self.assertEqual(servers, [])  # Scratch setup failed before any server existed.
            (Path(temporary) / "fresh").mkdir()
            threads = SimpleNamespace(Thread=Mock(side_effect=RuntimeError("can't start new thread")))
            with patch.object(verify, "threading", threads), self.assertRaises(RuntimeError):
                verify.start(Path(temporary) / "fresh", {})
        self.assertEqual([server.socket.fileno() for server in servers], [-1])

    def test_server_that_will_not_stop_still_loses_its_scratch_directory(self):
        server = Mock()

        def start(scratch, evidence):
            server.shutdown.side_effect = RuntimeError(f"stuck in {scratch}")
            return SimpleNamespace(server=server)

        unchanged = SimpleNamespace(returncode=0, stdout="")
        with tempfile.TemporaryDirectory() as temporary, contextlib.redirect_stderr(io.StringIO()), \
                patch.object(sys, "argv", ["verify.py"]), patch.dict(os.environ), \
                patch.object(verify, "ROOT", Path(temporary)), \
                patch.object(verify, "EVIDENCE", Path(temporary) / "evidence/evidence.json"), \
                patch.object(verify, "doctor", return_value=(("", ""), "uv")), \
                patch.object(verify, "git", return_value=unchanged), patch.object(verify, "verify"), \
                patch.object(verify, "start", start):
            # A TMPDIR that JSON has to escape: the path must be redacted before it is.
            odd = Path(temporary) / 'quo"te back\\slash caf\u00e9'
            odd.mkdir()
            with patch.object(verify.tempfile, "tempdir", str(odd)):
                self.assertEqual(verify.main(), 1)
            self.assertEqual(os.listdir(odd), [])
            server.server_close.assert_called_once_with()  # The socket is released though shutdown raised.
            evidence = json.loads((Path(temporary) / "evidence/evidence.json").read_text())
        self.assertEqual((evidence["passed"], evidence["failure"]), (False, "RuntimeError: stuck in $SCRATCH"))


if __name__ == "__main__":
    unittest.main()
