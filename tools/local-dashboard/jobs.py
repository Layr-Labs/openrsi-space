"""Small detached worker with a durable outcome and an advisory liveness lock."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def write(path, value):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        json.dump(value, stream)
    temporary.replace(path)


def active(directory):
    try:
        with open(Path(directory) / "worker.lock", "r") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def start(directory, command, cwd, *, request=None, env=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    write(directory / "job.json", {"command": command, "cwd": str(cwd),
                                  "env": env or {}, "request": request})
    return subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), str(directory)],
                            cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def work(directory):
    directory = Path(directory)
    os.umask(0o077)
    with open(directory / "worker.lock", "w") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.time()
        outcome = {"state": "failed", "started_at": started}
        try:
            spec = read(directory / "job.json")
            request = spec["request"]
            with open(directory / "input.json", "wb+") as source:
                if request is not None:
                    source.write(json.dumps(request).encode())
                source.seek(0)
                with open(directory / "output.log", "wb") as output:
                    # Mac stdout is the versioned response; stderr stays separate.
                    with open(directory / "error.log", "wb") as errors:
                        child = subprocess.Popen(spec["command"], cwd=spec["cwd"], stdin=source,
                                                 stdout=output, stderr=errors if request else subprocess.STDOUT,
                                                 env={**os.environ, **spec["env"]})
                        write(directory / "outcome.json", {"state": "running", "pid": child.pid,
                                                         "started_at": started})
                        code = child.wait()
            outcome.update(exit_code=code, state="done" if code == 0 else "failed")
            if request is not None:
                output = directory / "output.log"
                result = read(output) if output.stat().st_size <= 4 * 1024 * 1024 else None
                if not isinstance(result, dict):
                    raise ValueError("Host returned no bounded JSON response.")
                if result.get("id"):
                    outcome["run_id"] = result["id"]
                for key in ("run_ids", "completed_repeats", "total_repeats"):
                    if key in result:
                        outcome[key] = result[key]
                if result.get("error") or result.get("status") in ("failed", "cancelled", "interrupted"):
                    outcome.update(state="failed", error=result.get("error") or result["status"])
                if request["operation"] == "run":
                    if result.get("status") != "completed":
                        outcome.update(state="failed", error=result.get("error") or "Run did not complete.")
                    elif (request["params"].get("attestation") and result.get("official") is not True
                          and not (request["params"].get("submission_mode") == "manual"
                                   and result.get("verification") == "ready_to_submit")):
                        outcome.update(state="failed", error="Evaluation retained; verifier acceptance not confirmed.")
                if request["operation"] == "submit" and result.get("official") is not True:
                    outcome.update(state="failed", error=result.get("error") or "Submission was not confirmed.")
        except Exception as error:
            outcome.update(state="failed", error=str(error))
        outcome["finished_at"] = time.time()
        write(directory / "outcome.json", outcome)


if __name__ == "__main__":
    work(sys.argv[1])
