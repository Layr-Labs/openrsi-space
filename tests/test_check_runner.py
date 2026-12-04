import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from textwrap import dedent
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch


CHECK = Path(__file__).resolve().parents[1] / "script/check.py"
SPEC = importlib.util.spec_from_file_location("check_runner", CHECK)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


class CheckRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "script").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "tmp").mkdir()
        self.check = self.root / "script/check.py"
        shutil.copy2(CHECK, self.check)
        self.env = {
            **os.environ, "TMPDIR": str(self.root / "tmp"),
            "PYTHONPATH": str(self.root / "tests"), "PYTHON_COLORS": "0",
            "OPENRSI_CHECK_JOBS": "2",
        }

    def write_test(self, name, source):
        (self.root / "tests" / f"test_{name}.py").write_text(dedent(source))

    def run_python(self, *args, env=None, cwd=None):
        return subprocess.run([sys.executable, *args], cwd=cwd or self.root, env=env or self.env,
                              capture_output=True, text=True, timeout=30)

    def run_check(self, *args, **kwargs):
        return self.run_python(str(self.check), "--unittest", *args, **kwargs)

    def serial(self):
        return self.run_python("-m", "unittest", "discover", "-s", "tests")

    def normalized(self, stderr):
        return re.sub(r"(Ran \d+ tests? in )\d+\.\d+s", r"\1<elapsed>", stderr)

    def assert_parity(self):
        serial = self.serial()
        for args in (("--jobs", "1"), ()):
            with self.subTest(args=args):
                actual = self.run_check(*args)
                self.assertEqual(actual.returncode, serial.returncode, actual.stderr)
                self.assertEqual(actual.stdout, serial.stdout)
                self.assertEqual(self.normalized(actual.stderr), self.normalized(serial.stderr))

    def test_counts_and_diagnostic_order_match_unittest(self):
        self.env.pop("PYTHONUNBUFFERED", None)
        for name in ("a", "b"):
            self.write_test(name, f"""
                import sys
                import time
                import unittest

                print("Importing " + {name!r})

                class Cases(unittest.TestCase):
                    def test_fail(self):
                        time.sleep({0.1 if name == 'a' else 0})
                        print("Testing " + {name!r})
                        self.fail({name!r})

                    def test_error(self):
                        print("Custom stderr " + {name!r}, file=sys.stderr)
                        raise RuntimeError({name!r})

                    @unittest.skip("skip")
                    def test_skip(self):
                        pass

                    @unittest.expectedFailure
                    def test_expected_fail(self):
                        self.fail()

                    @unittest.expectedFailure
                    def test_unexpected_success(self):
                        pass
            """)
        self.assert_parity()

    def test_redirected_stderr_keeps_unittest_progress(self):
        self.write_test("redirect", """
            from contextlib import redirect_stderr
            from io import StringIO
            import unittest

            class SetupRedirect(unittest.TestCase):
                def setUp(self):
                    captured = StringIO()
                    self.addCleanup(lambda: print(repr(captured.getvalue())))
                    self.enterContext(redirect_stderr(captured))

                def test_failure(self):
                    self.fail("redirected by setUp")

            class SubtestRedirect(unittest.TestCase):
                def test_error(self):
                    captured = StringIO()
                    with redirect_stderr(captured), self.subTest():
                        raise RuntimeError("redirected around subTest")
                    print(repr(captured.getvalue()))
        """)
        self.assert_parity()

    def test_repo_modules_are_used_without_caller_pythonpath(self):
        source = self.root / "src"
        stale = self.root / "tmp" / "stale"
        for directory in (source, stale):
            directory.mkdir()
            (directory / "example_module.py").write_text(f"ORIGIN = {directory.name!r}\n")
        (stale / "caller_only_module.py").touch()
        (stale / "yaml.py").write_text("raise RuntimeError('caller copy of PyYAML')\n")
        self.write_test("imports", """
            import unittest
            from example_module import ORIGIN
            from yaml import safe_load

            with unittest.TestCase().assertRaises(ModuleNotFoundError):
                import caller_only_module

            class Cases(unittest.TestCase):
                def test_origin(self):
                    self.assertEqual(ORIGIN, "src")
                    self.assertEqual(safe_load("key: value"), {"key": "value"})
        """)
        pythonpath = os.pathsep.join([stale.name, sysconfig.get_path("stdlib"), sysconfig.get_path("purelib")])
        for flags, safe_path in (((), ""), (("-P",), ""), (("-P",), "1")):
            with self.subTest(flags=flags, safe_path=safe_path):
                env = {**self.env, "PYTHONPATH": pythonpath, "PYTHONSAFEPATH": safe_path}
                args = ("-B", *flags, str(self.check), "--unittest")
                serial = self.run_python(*args, "--jobs", "1", env=env, cwd=stale.parent)
                parallel = self.run_python(*args, env=env, cwd=stale.parent)
                self.assertEqual(serial.returncode, 0, serial.stderr)
                self.assertEqual(parallel.returncode, serial.returncode, parallel.stderr)
                self.assertEqual(parallel.stdout, serial.stdout)
                self.assertEqual(self.normalized(parallel.stderr), self.normalized(serial.stderr))

    def test_module_fixture_skip_and_error_counts_match_unittest(self):
        for name, error in (("a", "unittest.SkipTest"), ("b", "RuntimeError")):
            self.write_test(name, f"""
                import unittest

                def setUpModule():
                    raise {error}("fixture")

                class Cases(unittest.TestCase):
                    def test_never_runs(self):
                        pass
            """)
        self.assert_parity()

    def test_empty_discovery_matches_unittest_exit_code(self):
        self.assert_parity()

    def test_module_fixture_error_matches_unittest_exit_code(self):
        self.write_test("fixture", """
            import unittest

            def setUpModule():
                raise RuntimeError("fixture")

            class Cases(unittest.TestCase):
                def test_never_runs(self):
                    pass
        """)
        self.assert_parity()

    def test_serial_fallback_keeps_custom_suites_and_shared_fixtures(self):
        self.write_test("custom", """
            import unittest

            class Cases(unittest.TestCase):
                def test_context(self):
                    self.assertFalse(__import__("sys").argv[1:2] == ["--_worker"])

            def load_tests(loader, tests, pattern):
                assert pattern == "test*.py"
                return unittest.TestSuite([Cases("test_context")])
        """)
        self.assert_parity()
        self.write_test("custom", """
            import unittest

            def setUpModule():
                print("fixture setup")

            class Cases(unittest.TestCase):
                def test_context(self):
                    pass
        """)
        self.write_test("imported", "from test_custom import Cases")
        self.assert_parity()

    def test_workers_overlap_and_replay_stdout_in_discovery_order(self):
        for name, other in (("a", "b"), ("b", "a")):
            self.write_test(name, f"""
                from pathlib import Path
                import time
                import unittest

                class Cases(unittest.TestCase):
                    def test_overlap(self):
                        Path({name!r}).touch()
                        deadline = time.monotonic() + 10
                        while not Path({other!r}).exists():
                            if time.monotonic() > deadline:
                                self.fail("modules did not overlap")
                            time.sleep(0.01)
                        if {name!r} == "a":
                            while not Path("finished-b").exists():
                                if time.monotonic() > deadline:
                                    self.fail("module b did not finish first")
                                time.sleep(0.01)
                        print({name!r})
                        Path("finished-" + {name!r}).touch()
            """)
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "a\nb\n")
        self.assertIn("Ran 2 tests", result.stderr)
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    def test_worker_exit_with_forged_stdout_fails_closed(self):
        for code in (0, 17):
            with self.subTest(code=code):
                self.write_test("crash", f"""
                    import os
                    import unittest

                    class Cases(unittest.TestCase):
                        def test_crash(self):
                            print('{{"tests_run": 1, "successful": true}}', flush=True)
                            os._exit({code})
                """)
                result = self.run_check()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"test_crash exited with code {code} without a valid result", result.stderr)
                self.assertTrue(result.stderr.endswith("FAILED\n"))

    def test_invalid_reports_fail_closed(self):
        valid = {
            "tests_run": 1, "skipped": 0, "expected_failures": 0,
            "failures": [], "errors": [], "unexpected_successes": [],
        }
        path = self.root / "0.json"
        for report, code in (
            ("{", 0), ("[]", 0), (json.dumps({**valid, "tests_run": True}), 0),
            (json.dumps({**valid, "errors": [["description"]]}), 0),
            (json.dumps({**valid, "tests_run": 0}), 0), (json.dumps(valid), 1),
        ):
            with self.subTest(report=report, code=code):
                path.write_text(report)
                with self.assertRaises(ValueError):
                    runner.read_report(path, code, 1)

    def test_jobs_validation_and_cli_override(self):
        for value in ("", "0", "-1", "no", "2.5", " 2", "٢", "9" * 5000):
            with self.subTest(value=value[:10]):
                from_env = self.run_check(env={**self.env, "OPENRSI_CHECK_JOBS": value})
                self.assertEqual(from_env.returncode, 2)
                self.assertEqual(self.run_check(f"--jobs={value}").returncode, 2)
        result = self.run_check("--jobs", "1", env={**self.env, "OPENRSI_CHECK_JOBS": "invalid"})
        self.assertEqual(result.returncode, self.serial().returncode, result.stderr)

    def waiting_workers(self, command):
        for name in ("a", "b"):
            self.write_test(name, f"""
                import os
                from pathlib import Path
                import time
                import unittest

                class Cases(unittest.TestCase):
                    def test_wait(self):
                        path = Path({name!r})
                        path.with_suffix(".tmp").write_text(f"{{os.getpid()}} {{os.getpgrp()}}")
                        path.with_suffix(".tmp").rename(path)
                        deadline = time.monotonic() + 20
                        while not Path("release").exists():
                            if time.monotonic() > deadline:
                                self.fail("worker did not receive release")
                            time.sleep(0.01)
            """)
        process = subprocess.Popen([sys.executable, *command], cwd=self.root, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def reap():
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise

        self.addCleanup(reap)
        self.addCleanup((self.root / "release").touch)
        pids = []
        for name in ("a", "b"):
            path = self.root / name
            deadline = time.monotonic() + 10
            while not path.exists():
                self.assertIsNone(process.poll(), "runner exited before starting workers")
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            pid, pgid = map(int, path.read_text().split())
            self.assertEqual(pid, pgid)
            pids.append(pid)
        return process, pids

    @unittest.skipUnless(os.name == "posix", "POSIX process groups")
    def test_signal_reaps_all_workers_even_with_duplicate_signals(self):
        process, pids = self.waiting_workers([str(self.check), "--unittest"])
        for sig in (signal.SIGTERM, signal.SIGTERM, signal.SIGTERM):
            process.send_signal(sig)
        _, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 128 + signal.SIGTERM, stderr)
        self.assertIn("Unfinished check targets: test_a, test_b", stderr)
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX signal dispositions")
    def test_inherited_sig_ign_is_respected(self):
        wrapper = (
            "import os, signal, sys; signal.signal(signal.SIGHUP, signal.SIG_IGN); "
            "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
        )
        process, _ = self.waiting_workers(["-c", wrapper, str(self.check), "--unittest"])
        process.send_signal(signal.SIGHUP)
        (self.root / "release").touch()
        _, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr)

    @unittest.skipUnless(os.name == "posix", "POSIX process groups")
    def test_permission_error_falls_back_to_kill_and_wait(self):
        async def exercise():
            waiting = asyncio.Event()
            killed = asyncio.Event()

            async def wait():
                waiting.set()
                await killed.wait()

            process = Mock(pid=123, returncode=None, wait=AsyncMock(side_effect=wait))
            process.kill.side_effect = killed.set
            with patch.object(asyncio, "create_subprocess_exec", return_value=process) as launch, \
                    patch.object(os, "killpg", side_effect=PermissionError) as killpg:
                task = asyncio.create_task(runner.run_target(
                    "test_fixture", 1, self.root / "0.json", asyncio.Semaphore(1)))
                await asyncio.wait_for(waiting.wait(), timeout=5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=5)
            self.assertEqual(launch.call_args.kwargs["process_group"], 0)
            killpg.assert_called_once_with(123, signal.SIGKILL)
            process.kill.assert_called_once_with()
            self.assertEqual(process.wait.await_count, 2)

        asyncio.run(exercise())
