"""Run public tests and check a fresh wheel without stale local build output."""
import argparse
import asyncio
from contextlib import redirect_stderr, redirect_stdout, suppress
from importlib import import_module
from pathlib import Path
import hashlib
import json
import os
import shutil
import signal
import site
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest

CHECK = Path(__file__).resolve()
ROOT = CHECK.parents[1]


def run(*args, cwd=ROOT, stdout=None):
    subprocess.run(args, cwd=cwd, stdout=stdout, check=True)


class WorkerProgress:
    def __init__(self, stream):
        self.stream = stream
        self.finished = False

    def write(self, text):
        if not self.finished:
            self.stream.write(text)

    def flush(self):
        self.stream.flush()

    def finish(self):
        self.finished = True


class WorkerResult(unittest.TextTestResult):
    def printErrors(self):
        self.stream.finish()


class ModuleLoader(unittest.TestLoader):
    def __init__(self):
        super().__init__()
        self.targets = {}
        self.serial = False
        self.last_fixture = None

    def loadTestsFromModule(self, module, *, pattern=None):
        suite = super().loadTestsFromModule(module, pattern=pattern)
        if getattr(module, "load_tests", None) is not None:
            self.serial = True
            return suite
        count = suite.countTestCases()
        if count:
            fixtures = [test.__class__.__module__ for group in suite for test in group]
            if fixtures[0] == self.last_fixture:
                self.serial = True
            self.last_fixture = fixtures[-1]
            self.targets[module.__name__] = count
        return suite


def test_runner(**options):
    return unittest.TextTestRunner(warnings=None if sys.warnoptions else "default", **options)


def run_worker(module, expected, report_path):
    if not sys.flags.safe_path:
        sys.path[0] = str(ROOT)
    # Discovery already emitted import output in serial order.
    with open(os.devnull, "w", encoding="utf-8") as output, redirect_stdout(output), redirect_stderr(output):
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(module)
    if loader.errors or suite.countTestCases() != int(expected):
        for error in loader.errors:
            print(error, file=sys.stderr)
        print(f"{module} did not load the expected {expected} tests.", file=sys.stderr)
        return 1
    runner = test_runner(stream=WorkerProgress(sys.stderr), resultclass=WorkerResult)
    result = runner.run(suite)
    report = {
        "tests_run": result.testsRun,
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": [result.getDescription(test) for test in result.unexpectedSuccesses],
        "failures": [(result.getDescription(test), trace) for test, trace in result.failures],
        "errors": [(result.getDescription(test), trace) for test, trace in result.errors],
    }
    Path(report_path).write_text(json.dumps(report), encoding="utf-8")
    return int(not result.wasSuccessful())


async def run_worker_process(*args, stdout=None, stderr=None):
    launch = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, *args, cwd=ROOT, stdout=stdout, stderr=stderr,
        process_group=0 if os.name == "posix" else None,
    ))
    process = None
    try:
        try:
            process = await asyncio.shield(launch)
        except asyncio.CancelledError:
            process = await launch
            raise
        return await process.wait()
    finally:
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError, PermissionError):
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (PermissionError, ProcessLookupError):
                        process.kill()
                else:
                    process.kill()
            await process.wait()


async def run_target(module, expected, report_path, slots):
    async with slots:
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            returncode = await run_worker_process(
                str(CHECK), "--_worker", module, str(expected), str(report_path),
                stdout=stdout, stderr=stderr,
            )
            stdout.seek(0)
            stderr.seek(0)
            return returncode, stdout.read(), stderr.read()


def read_report(report_path, returncode, expected):
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise ValueError("expected an object")
    for key in ("tests_run", "skipped", "expected_failures"):
        if type(report.get(key)) is not int or report[key] < 0:
            raise ValueError(f"invalid {key}")
    if report["tests_run"] > expected:
        raise ValueError("more tests ran than were discovered")
    if not isinstance(report.get("unexpected_successes"), list) or not all(
        isinstance(item, str) for item in report["unexpected_successes"]
    ):
        raise ValueError("invalid unexpected successes")
    for key in ("failures", "errors"):
        if not isinstance(report.get(key), list) or not all(
            isinstance(item, list) and len(item) == 2 and all(isinstance(part, str) for part in item)
            for item in report[key]
        ):
            raise ValueError(f"invalid {key}")
    if not (report["skipped"] or report["errors"]) and report["tests_run"] != expected:
        raise ValueError("fewer tests ran than were discovered")
    if returncode != int(bool(report["failures"] or report["errors"] or report["unexpected_successes"])):
        raise ValueError("result does not match worker exit code")
    return report


def print_suite_errors(reports):
    output = sys.stderr
    separator1 = unittest.TextTestResult.separator1
    separator2 = unittest.TextTestResult.separator2
    counts = {}
    for key, label in (("errors", "ERROR"), ("failures", "FAIL")):
        details = [item for report in reports for item in report[key]]
        counts[key] = len(details)
        for test, trace in details:
            print(separator1, f"{label}: {test}", separator2, trace, sep="\n", file=output)
    unexpected = [test for report in reports for test in report["unexpected_successes"]]
    if unexpected:
        print(separator1, file=output)
        for test in unexpected:
            print(f"UNEXPECTED SUCCESS: {test}", file=output)
    counts["unexpected_successes"] = len(unexpected)
    return counts


def print_suite_result(reports, elapsed, broken):
    output = sys.stderr
    separator2 = unittest.TextTestResult.separator2
    print(file=output)
    counts = print_suite_errors(reports)
    run = sum(report["tests_run"] for report in reports)
    skipped = sum(report["skipped"] for report in reports)
    expected = sum(report["expected_failures"] for report in reports)
    failures, errors = counts["failures"], counts["errors"]
    unexpected = counts["unexpected_successes"]
    status = int(bool(broken or failures or errors or unexpected))
    result = "FAILED" if status else "OK"
    if not broken:
        status = test_exit_code(run, skipped, not status)
        if status and result == "OK":
            result = "NO TESTS RAN"
    plural = "" if run == 1 else "s"
    print(separator2, f"Ran {run} test{plural} in {elapsed:.3f}s", "", sep="\n", file=output)
    info = [f"{name}={count}" for name, count in (
        ("failures", failures), ("errors", errors), ("skipped", skipped),
        ("expected failures", expected), ("unexpected successes", unexpected),
    ) if count]
    print(f"{result} ({', '.join(info)})" if info else result, file=output, flush=True)
    return status


async def parallel_checks(targets, jobs, directory):
    slots = asyncio.Semaphore(jobs)
    started = time.perf_counter()
    paths = {module: directory / f"{index}.json" for index, module in enumerate(targets)}
    tasks = {
        module: asyncio.create_task(run_target(module, targets[module], paths[module], slots))
        for module in sorted(targets, key=targets.__getitem__, reverse=True)
    }
    reports = []
    try:
        for module in targets:
            try:
                returncode, stdout, stderr = await asyncio.shield(tasks[module])
            except OSError as error:
                print(f"Check worker for {module} could not run: {error}", file=sys.stderr)
                continue
            for stream, data in ((sys.stdout, stdout), (sys.stderr, stderr)):
                stream.flush()
                stream.buffer.write(data)
                stream.buffer.flush()
            try:
                reports.append(read_report(paths[module], returncode, targets[module]))
            except (OSError, ValueError) as error:
                print(f"Check worker for {module} exited with code {returncode} "
                      f"without a valid result: {error}", file=sys.stderr)
        return print_suite_result(reports, time.perf_counter() - started, len(reports) != len(tasks))
    finally:
        if asyncio.current_task().cancelling():
            unfinished = [module for module in targets if not tasks[module].done()]
            if unfinished:
                with suppress(OSError):
                    print(f"Unfinished check targets: {', '.join(unfinished)}", file=sys.stderr, flush=True)
        for task in tasks.values():
            task.cancel()
        reap = asyncio.gather(*tasks.values(), return_exceptions=True)
        cancelled = None
        while not reap.done():
            try:
                await asyncio.shield(reap)
            except asyncio.CancelledError as error:
                cancelled = error
        if cancelled is not None:
            raise cancelled


async def supervise_workers(check, *args):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    terminated_by = None

    def terminate(sig):
        nonlocal terminated_by
        if terminated_by is None:
            terminated_by = sig
            if not task.cancelling():
                task.cancel()

    handled_signals = {}
    try:
        if os.name == "posix":
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                previous = signal.getsignal(sig)
                if previous is not signal.SIG_IGN:
                    loop.add_signal_handler(sig, terminate, sig)
                    handled_signals[sig] = previous
        return await check(*args)
    except asyncio.CancelledError:
        if terminated_by is not None:
            return 128 + terminated_by
        raise
    finally:
        for sig, previous in handled_signals.items():
            loop.remove_signal_handler(sig)
            if previous is not None:
                signal.signal(sig, previous)


def test_exit_code(tests_run, skipped, successful):
    if sys.version_info >= (3, 13) and not successful:
        return 1
    if not tests_run and not skipped:
        return getattr(import_module("unittest.main"), "_NO_TESTS_EXITCODE", int(not successful))
    return int(not successful)


def run_tests(jobs, startup_pythonpath):
    limit = jobs if jobs is not None else max(1, os.cpu_count() or 1)
    if limit == 1:
        return asyncio.run(supervise_workers(run_worker_process, "-m", "unittest", "discover", "-s", "tests"))
    index = 0 if sys.flags.safe_path else 1
    if not sys.flags.safe_path:
        sys.path[0] = str(ROOT)
    caller_only = set()
    if startup_pythonpath:
        stdlib = Path(sysconfig.get_path("stdlib"))
        stdlib_zip = stdlib.with_name(f"python{sys.version_info.major}{sys.version_info.minor}.zip")
        interpreter_paths = [
            stdlib, stdlib_zip, sysconfig.get_config_var("DESTSHARED"),
            *(sysconfig.get_path(name) for name in ("platstdlib", "purelib", "platlib")),
            *site.getsitepackages(),
        ]
        if site.ENABLE_USER_SITE:
            interpreter_paths.append(site.getusersitepackages())
        # Python may already have deduplicated caller and interpreter entries.
        caller_only = startup_pythonpath - {os.path.realpath(path) for path in interpreter_paths if path}
    repo_paths = [str(ROOT / name) for name in ("src", "tests")]
    sys.path[index:] = repo_paths + [
        path for path in sys.path[index:]
        if path not in repo_paths and (not caller_only or os.path.realpath(path) not in caller_only)
    ]
    loader = ModuleLoader()
    suite = loader.discover("tests")
    if loader.serial or loader.errors or not loader.targets or (
        sum(loader.targets.values()) != suite.countTestCases()
    ):
        result = test_runner().run(suite)
        return test_exit_code(result.testsRun, len(result.skipped), result.wasSuccessful())
    with tempfile.TemporaryDirectory(prefix="openrsi-test-") as directory:
        return asyncio.run(supervise_workers(
            parallel_checks, loader.targets, min(len(loader.targets), limit), Path(directory)))


def positive_jobs(value):
    try:
        if value.isascii() and value.isdecimal() and (jobs := int(value)) > 0:
            return jobs
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("jobs must be a positive integer")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=positive_jobs, default=os.environ.get("OPENRSI_CHECK_JOBS"))
    parser.add_argument("--unittest", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    previous_pythonpath = os.environ.get("PYTHONPATH")
    startup_pythonpath = set()
    if previous_pythonpath and not sys.flags.ignore_environment:
        startup_pythonpath = {os.path.realpath(path) for path in previous_pythonpath.split(os.pathsep)}
    os.chdir(ROOT)
    if not args.unittest:
        run(sys.executable, "src/openrsi_space/build_backend.py")
    os.environ["PYTHONPATH"] = os.pathsep.join(str(ROOT / name) for name in ("src", "tests"))
    try:
        status = run_tests(args.jobs, startup_pythonpath)
    finally:
        if previous_pythonpath is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = previous_pythonpath
    if status or args.unittest:
        return status
    with tempfile.TemporaryDirectory(prefix="openrsi-check-") as temporary:
        work = Path(temporary)
        source = work / "source"
        source.mkdir()
        shutil.copy2(ROOT / "pyproject.toml", source / "pyproject.toml")
        shutil.copytree(ROOT / "src", source / "src", ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.pyo", "*.egg-info"))
        package = source / "src/openrsi_space"
        hashes = {str(path.relative_to(package)): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in package.rglob("*") if path.is_file()}
        manifest = work / "package-hashes.json"
        manifest.write_text(json.dumps(hashes))
        # Production exports only tracked src/ and pyproject.toml. Exercise that
        # shape without generated problem files, then install via an sdist.
        lock = json.loads((package / "problem-sources.json").read_text())
        for problem in lock["problems"]:
            shutil.rmtree(package / "problem-set" / problem["destination"])
        run("uv", "build", "--out-dir", str(work / "dist"), cwd=source)
        wheels = list((work / "dist").glob("*.whl"))
        if len(wheels) != 1:
            raise RuntimeError("Expected exactly one built wheel")
        requirements = work / "requirements.txt"
        run("uv", "export", "--locked", "--no-emit-project", "--output-file", str(requirements), stdout=subprocess.DEVNULL)
        virtualenv = work / "venv"
        run("uv", "venv", "--python", sys.executable, str(virtualenv))
        python = virtualenv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        run("uv", "pip", "install", "--python", str(python), "-r", str(requirements), str(wheels[0]))
        # -I excludes both PYTHONPATH and the check script's directory.
        run(str(python), "-I", str(ROOT / "script/check_installed.py"), str(manifest), cwd=work)
    print("Public tests and installed-wheel checks passed.", flush=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--_worker"]:
        raise SystemExit(run_worker(*sys.argv[2:]))
    raise SystemExit(main())
