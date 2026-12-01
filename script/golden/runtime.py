"""Host processes and Docker resources owned by one golden run."""

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import uuid


class CheckError(Exception):
    pass


CAUGHT = (CheckError, OSError, subprocess.TimeoutExpired)
INTERRUPTS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@contextmanager
def ignore_interrupts():
    previous = {number: signal.signal(number, signal.SIG_IGN) for number in INTERRUPTS}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def require(condition, message):
    if not condition:
        raise CheckError(message)


def stop_command_group(child, failure):
    with ignore_interrupts():
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception as cleanup:
            failure.add_note(f"Could not stop command process group: {cleanup}")
        try:
            child.wait(timeout=5)
        except Exception as cleanup:
            failure.add_note(f"Could not reap command process: {cleanup}")


def command(*args, **kwargs):
    timeout = kwargs.pop("timeout", 60)
    if kwargs.get("start_new_session"):
        child = subprocess.Popen(args, text=True, errors="replace", stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, **kwargs)
        try:
            try:
                output, _ = child.communicate(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as failure:
                stop_command_group(child, failure)
                raise
            code = child.returncode
        finally:
            child.stdout.close()
    else:
        result = subprocess.run(args, text=True, errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, **kwargs)
        output, code = result.stdout, result.returncode
    if code:
        raise CheckError(f"{Path(args[0]).name} exited {code}: {output.strip()}")
    return output.strip()


def wait_for(check, seconds, description):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.2)
    raise CheckError(f"Timed out waiting for {description} ({seconds}s).")


def replace_once(path, before, after):
    text = path.read_text()
    require(text.count(before) == 1, f"Expected one occurrence of {before!r} in {path.name}.")
    path.write_text(text.replace(before, after))


class Docker:
    def __init__(self, image):
        self.binary = shutil.which("docker") or shutil.which("docker", path="/usr/local/bin")
        require(self.binary, "Docker CLI is missing.")
        context = os.environ.get("DOCKER_CONTEXT")
        endpoint = os.environ.get("DOCKER_HOST")
        if not endpoint:
            args = [context] if context else []
            endpoint = command(self.binary, "context", "inspect", *args,
                               "--format", "{{.Endpoints.docker.Host}}")
        require(endpoint.startswith("unix://"), "Select a local Docker Unix socket.")
        self.endpoint = "unix://" + str(Path(endpoint.removeprefix("unix://")).resolve())
        self.image = image
        self.env = {key: value for key, value in os.environ.items() if key != "DOCKER_CONTEXT"}

    def run(self, *args, **kwargs):
        return command(self.binary, "--host", self.endpoint, *args, env=self.env, **kwargs)

    def probe(self, scratch):
        prefix = "openrsi-golden-" + uuid.uuid4().hex + "-doctor"
        names = [prefix + "-owner", prefix + "-write"]
        host_user = f"{os.getuid()}:{os.getgid()}"
        mount = f"type=bind,src={scratch},dst=/probe"
        options = ["run", "--rm", "--pull", "never", "--platform", "linux/arm64",
                   "--network", "bridge", "--read-only", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges"]
        failure = None
        try:
            owner = self.run(
                *options, "--name", names[0], "--user", "0:0",
                "--mount", mount + ",readonly", self.image, "python", "-c",
                'from pathlib import Path; s = Path("/probe").stat(); print(f"{s.st_uid}:{s.st_gid}")',
            )
            result = self.run(
                *options, "--name", names[1], "--user", host_user,
                "--mount", mount, self.image, "python", "-c",
                # The gateway sets the directory mode before writing its usage record.
                'from pathlib import Path\n'
                'directory = Path("/probe")\n'
                'try:\n'
                '    step = "chmod usage directory"\n'
                '    directory.chmod(0o700)\n'
                '    step = "write usage record"\n'
                '    (directory / "write").write_text("golden doctor\\n")\n'
                'except PermissionError as error:\n    print(f"{error.errno}:{step}")\n'
                'else:\n    print("writable")',
            )
        except CAUGHT as error:
            cause = str(error).splitlines()[0]
            if "docker0" in str(error) or "failed to set up container networking" in str(error):
                failure = f"Docker default bridge cannot attach a container. {cause}"
            else:
                failure = f"Docker bridge and bind probe failed. {cause}"
        finally:
            with ignore_interrupts():
                for name in names:
                    try:
                        if name in self.run("ps", "-a", "--filter", f"name=^/{name}$",
                                            "--format", "{{.Names}}").splitlines():
                            self.run("rm", "-f", name)
                    except Exception as error:
                        cleanup = f"Could not clean up Docker probe {name}: {error}"
                        failure = f"{failure} {cleanup}" if failure else cleanup
        require(failure is None, failure)
        require(re.fullmatch(r"[0-9]+:[0-9]+", owner), "Docker did not report a bind owner.")
        code, _, failed_step = result.partition(":")
        require(result == "writable" or code in {str(errno.EACCES), str(errno.EPERM)} and failed_step,
                f"Docker did not report a bind write result: {result}.")
        return {"host_user": host_user, "bind_owner": owner, "host_writable": result == "writable",
                "errno": int(code) if failed_step else None, "failed_step": failed_step or None}

    def images(self):
        return set(self.run("image", "ls", "-a", "--no-trunc", "--format", "{{.ID}}").splitlines())

    def owned(self, owner, kind):
        filters = ["--filter", f"label=openrsi.golden={owner}"]
        if kind == "harness_images":
            filters += ["--filter", "label=openrsi.golden.kind=harness"]
            kind = "images"
        listing = {
            "containers": ["ps", "-aq"],
            "networks": ["network", "ls", "-q"],
            "images": ["image", "ls", "-a", "--no-trunc", "--format", "{{.Repository}} {{.Tag}} {{.ID}}"],
        }[kind]
        lines = self.run(*listing, *filters).splitlines()
        if kind != "images":
            return list(dict.fromkeys(lines))
        rows = [line.split() for line in lines]
        require(all(len(row) == 3 for row in rows), "Docker image listing has invalid fields.")
        tagged = {image for _, tag, image in rows if tag != "<none>"}
        # Keep Docker's newest-first order so legacy builder children go first.
        return list(dict.fromkeys(f"{repo}:{tag}" if tag != "<none>" else image
                                  for repo, tag, image in rows if tag != "<none>" or image not in tagged))

    def clean(self, owner):
        errors = []
        for kind, removal in (("containers", ["rm", "-f"]), ("networks", ["network", "rm"]),
                              ("images", ["image", "rm", "--no-prune"])):
            try:
                remaining = self.owned(owner, kind)
                while remaining:
                    pass_errors = []
                    for item in remaining:
                        try:
                            self.run(*removal, item)
                        except Exception as error:
                            pass_errors.append(f"Docker {kind}, remove {item}: {error}")
                    after = self.owned(owner, kind)
                    if kind != "images" or set(after) == set(remaining):
                        errors.extend(pass_errors)
                        if after:
                            errors.append(f"Docker {kind} still present: {', '.join(after)}")
                        break
                    remaining = after
            except Exception as error:
                errors.append(f"Docker {kind}, list for cleanup: {error}")
        return errors


def sandbox(socket_endpoint):
    socket_path = socket_endpoint.removeprefix("unix://")
    return ["/usr/bin/sandbox-exec", "-p",
            "(version 1) (allow default) (deny network-outbound) "
            '(allow network-outbound (remote ip "localhost:*")) '
            f"(allow network-outbound (remote unix-socket (literal {json.dumps(socket_path)})))"]


def owned_processes(root, manager_pid, known):
    processes = {}
    identities = {}
    owned = set()
    # On macOS, comm in the last wide column prints argv[0] without its arguments.
    for row in command("ps", "-axww", "-o", "uid=,pid=,ppid=,pgid=,state=,lstart=,comm=").splitlines():
        fields = row.split(maxsplit=10)
        if len(fields) != 11:
            continue
        uid, pid, parent, group = map(int, fields[:4])
        if uid != os.getuid() or pid == os.getpid() or fields[4].startswith("Z"):
            continue
        processes[pid] = (parent, group)
        identity = tuple(fields[5:10])
        identities[pid] = identity
        executable = Path(os.path.normpath(fields[10]))
        if group == manager_pid or executable.is_relative_to(root) or known.get(pid) == identity:
            owned.add(pid)
    parents = owned | ({manager_pid} if manager_pid else set())
    while True:
        children = {pid for pid, (parent, _) in processes.items() if parent in parents} - owned
        if not children:
            known.update((pid, identities[pid]) for pid in owned)
            return {pid: processes[pid][1] for pid in owned}
        owned.update(children)
        parents = children


def finish_processes(root, manager, cancel, graceful_errors, errors):
    manager_pid = manager.pid if manager else None
    known = {}

    def active():
        return owned_processes(root, manager_pid, known)

    def stop(sig):
        try:
            processes = active()
        except Exception as error:
            errors.append(f"Cannot list processes for {sig.name}: {error}")
            processes = {manager_pid: manager_pid} if manager else {}
        targets = [(os.kill, pid) for pid, group in processes.items() if group != manager_pid]
        if manager_pid in processes.values():
            targets.append((os.killpg, manager_pid))
        for send, target in targets:
            try:
                send(target, sig)
            except ProcessLookupError:
                pass
            except Exception as error:
                errors.append(f"Process {target}, {sig.name}: {error}")

    for action in (active, cancel, lambda: wait_for(
            lambda: all(group == manager_pid for group in active().values()), 10, "workspace workers to exit")):
        try:
            action()
        except Exception as error:
            graceful_errors.append(f"Graceful stop: {error}")
    try:
        stop(signal.SIGTERM)
        try:
            wait_for(lambda: not active(), 5, "owned processes to exit")
        except Exception:
            stop(signal.SIGKILL)
            try:
                wait_for(lambda: not active(), 5, "owned processes to exit")
            except Exception as error:
                errors.append(f"Forced stop: {error}")
    finally:
        if manager:
            try:
                manager.wait(timeout=5)
            except Exception as error:
                errors.append(f"Reap manager: {error}")
