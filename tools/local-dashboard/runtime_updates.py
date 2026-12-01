"""VM-only updates. Release trust and app approval are separate from run verification."""
import base64
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import quote
import urllib.request

import jobs
def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

BOOTSTRAP = Path(__file__).with_name("runtime-releases") / "dev.json"
# Compatibility for the original byte-pinned release; new releases require signatures.
LEGACY_BOOTSTRAP_SHA256 = "421a14c1f28b090072f64b083e1f6868cce401a510a4db86ed775bbf8c3a73a1"
PUBLIC_KEY = "a417c33c4647bc47eb31193e1e139efc70417db2bffb6998f2317a59b8787cac"
DOMAIN = b"openrsi.mac-runtime-release.v1\0"
GIB = 1024 ** 3
BUSY = ("checking", "downloading", "extracting", "verifying", "loading")
CHANNEL_TAG = "dev-runtime-channel"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def read(path, maximum=128 * 1024):
    with open(path, "rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("Runtime metadata exceeds its size limit.")
    return data


BYTE_EXPORT = "openrsi.byte-export/1"


def extractor_required(release):
    return release.get("result_transport") != BYTE_EXPORT


def release_components(release):
    return ("vm", "pins", "extractor") if extractor_required(release) else ("vm", "pins")


def release_from(raw):
    """Authenticate signed releases, retaining only the exact legacy bootstrap exception."""
    if len(raw) > 128 * 1024:
        raise ValueError("Runtime metadata exceeds its size limit.")
    if hashlib.sha256(raw).hexdigest() == LEGACY_BOOTSTRAP_SHA256:
        value = json.loads(raw)
    else:
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            envelope = json.loads(raw)
            payload = base64.b64decode(envelope["payload"], validate=True)
            signature = bytes.fromhex(envelope["signature"])
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY)).verify(signature, DOMAIN + payload)
            value = json.loads(payload)
            if canonical(value) != payload:
                raise ValueError()
        except ImportError:
            raise ValueError("Runtime signature checks require the configured openrsi-space[mac] Python environment.") from None
        except Exception:
            raise ValueError("Runtime release signature is invalid or untrusted.") from None
    def require(condition):
        if not condition:
            raise ValueError("Unsupported runtime release metadata.")

    try:
        require(value["schema"] == 1 and type(value["sequence"]) is int and value["sequence"] >= 1)
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", value["id"]))
        require(isinstance(value["label"], str) and len(value["label"]) <= 120)
        for field in ("os_image_hash", "runtime_sha256", "publisher_public_key"):
            require(re.fullmatch(r"[0-9a-f]{64}", value[field]))
        require(re.fullmatch(r"[0-9a-f]{40}", value["dsmack_revision"]))
        require(value["host_api"] == 1 and isinstance(value["host_features"], list))
        require(all(isinstance(f, str) for f in value["host_features"]))
        require(isinstance(value["replaces"], list))
        require(all(re.fullmatch(r"[0-9a-f]{64}", h) for h in value["replaces"]))
        require(re.fullmatch(r"[A-Z0-9]{10}\.[a-zA-Z0-9.-]+", value["runner"]["app_id"]))
        require(value["runner"]["cdhashes"])
        require(all(re.fullmatch(r"[0-9a-f]{64}", h) for h in value["runner"]["cdhashes"]))
        require(value.get("result_transport") in (None, BYTE_EXPORT))
        if not extractor_required(value):
            require("extractor" not in value and "byte-export-v1" in value["host_features"])
        for component in release_components(value):
            item = value[component]
            require(item["repository"] == "Layr-Labs/enchantment")
            for key in ("name", "tag"):
                require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}", item[key]))
            require(type(item["bytes"]) is int and 0 < item["bytes"] <= 4 * GIB)
            require(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]))
        if extractor_required(value):
            require(re.fullmatch(r"sha256:[0-9a-f]{64}", value["extractor"]["image"]))
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}", value["vm"]["root"]))
        files = value["vm"]["files"]
        require(isinstance(files, dict) and 1 <= len(files) <= 128)
        require(len({name.casefold() for name in files}) == len(files))
        for name, item in files.items():
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}", name))
            require(name not in ("runner.json", "runtime-pins.json"))
            require(type(item["bytes"]) is int and 0 <= item["bytes"] <= 64 * GIB)
            require(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]))
        require(sum(v["bytes"] for v in files.values()) <= 64 * GIB)
        require({"manifest.json", "Image", "initramfs.cpio.gz", "rootfs.squashfs.verity"} <= set(files))
        if "distribution" in value:
            # Authenticate historical metadata unchanged; downloads use its signed
            # GitHub Release assets regardless of the retired registry descriptor.
            distribution = value["distribution"]
            require(distribution["type"] == "ghcr")
            for key, package in (("vm", "openrsi-vm"), ("extractor", "openrsi-result-extractor")):
                if key == "extractor" and not extractor_required(value):
                    require(key not in distribution)
                    continue
                source = distribution[key]
                require(source["repository"] == "ghcr.io/layr-labs/" + package)
                require(re.fullmatch(r"sha256:[0-9a-f]{64}", source["digest"]))
                require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}", source["tag"]))
                require(type(source["bytes"]) is int and 0 < source["bytes"] <= 4 * GIB)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Unsupported runtime release metadata.") from None
    return value



def command(args, *, request=None, timeout=30):
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(args, input=request, stdout=output, stderr=subprocess.STDOUT,
                                timeout=timeout)
        output.seek(0)
        data = output.read(128 * 1024 + 1)
    if result.returncode or len(data) > 128 * 1024:
        raise ValueError(f"{Path(args[0]).name} could not complete the runtime check.")
    return data


class ReleaseChannelUnavailable(ValueError):
    """The channel could not be fetched; signed cached releases remain usable."""


def github_channel():
    """Fetch only the small manifest; its bytes still require release authentication."""
    with tempfile.TemporaryDirectory(prefix="openrsi-release-check-") as temporary:
        try:
            command(["gh", "release", "download", CHANNEL_TAG, "--repo", "Layr-Labs/enchantment",
                     "--pattern", "mac-runtime-release.json", "--dir", temporary], timeout=30)
            return read(Path(temporary) / "mac-runtime-release.json")
        except (ValueError, OSError, subprocess.SubprocessError):
            raise ReleaseChannelUnavailable("Could not check GitHub for runtime updates. Check your connection and GitHub sign-in, then retry.") from None


def fetch_release_channel(channel=None):
    if not channel:
        return github_channel()
    if not channel.startswith("https://"):
        raise ValueError("The runtime release channel must use HTTPS.")
    try:
        with urllib.request.urlopen(channel, timeout=30) as response:
            return response.read(128 * 1024 + 1)
    except OSError:
        raise ReleaseChannelUnavailable("Could not reach the runtime release channel.") from None


class AppApprovalRequired(ValueError):
    """Valid configured app, but not included in the signed release's allowlist."""

    def __init__(self):
        super().__init__(
            "The Mac app signature is valid, but this build is not listed in the published "
            "runtime release. OpenRSI needs to update its release approval.")


def check_app(runner, release):
    team, bundle = release["runner"]["app_id"].split(".", 1)
    app = runner["app"]
    requirement = (f'=identifier "{bundle}" and anchor apple generic and '
                   f'certificate leaf[subject.OU] = "{team}" and '
                   'certificate leaf[field.1.2.840.113635.100.6.1.13] exists')
    command(["codesign", "--verify", "--strict", "--deep", "-R", requirement, app])
    text = command(["codesign", "-d", "--verbose=4", app]).decode()
    hashes = re.findall(r"^CandidateCDHashFull sha256=([0-9a-f]{64})$", text, re.M)
    if (runner.get("app_id") != release["runner"]["app_id"] or len(hashes) != 1
            or hashes[0] not in runner.get("cdhashes", [])):
        raise ValueError("This runtime needs a different approved Mac app. Update the app separately; nothing was switched.")
    if not extractor_required(release):
        import plistlib
        info = plistlib.loads(read(Path(app) / "Contents/Info.plist"))
        if BYTE_EXPORT not in info.get("OpenRSIResultTransports", []):
            raise ValueError("This VM requires the Mac app with byte-transfer support. Update OpenRSI Core first.")
    if hashes[0] not in release["runner"]["cdhashes"]:
        raise AppApprovalRequired()


def remember_release(directory, raw):
    """Retain authenticated version labels for VMs after the channel moves on."""
    history = directory / "releases"
    history.mkdir(exist_ok=True)
    for candidate in (directory / "release.json", BOOTSTRAP):
        if candidate.is_file():
            previous = read(candidate)
            release_from(previous)
            (history / (hashlib.sha256(previous).hexdigest() + ".json")).write_bytes(previous)
    release_from(raw)
    (history / (hashlib.sha256(raw).hexdigest() + ".json")).write_bytes(raw)


def compatible(config, release):
    root = Path(config["enchantment"])
    lock_path = root / "runtime/dsmack/lock.json"
    if not lock_path.is_file():
        lock_path = root / "tools/dsmack/lock.json"
    lock = json.loads(read(lock_path))
    info = json.loads(command([config["python"], "-B", str(root / "runner/host.py")],
                             request=canonical({"version": 1, "operation": "info", "config": config})))
    if (info.get("version") != release["host_api"] or info.get("requires_swift_frontend") is not False
            or not set(release["host_features"]) <= set(info.get("features", []))
            or lock["revision"] != release["dsmack_revision"]):
        raise ValueError("Update the Enchantment host adapter before using this runtime.")
    source = json.loads(read(config["source"]))
    if source.get("public_key") != release["publisher_public_key"]:
        raise ValueError("The runtime and configured problem publisher use different trust keys.")
    runner = json.loads(read(Path(config["assets"]) / "runner.json"))
    check_app(runner, release)
    return runner


def fetch_component(component, directory, imported=None):
    destination = Path(directory) / component["name"]
    if not destination.exists():
        with tempfile.TemporaryDirectory(prefix="download-", dir=directory) as temporary:
            staged = Path(temporary) / component["name"]
            if imported:
                source = Path(imported) / component["name"]
                if source.is_symlink() or not source.is_file():
                    raise ValueError("The downloaded release is missing " + component["name"])
                shutil.copyfile(source, staged)
            else:
                try:
                    command(["gh", "release", "download", component["tag"], "--repo", component["repository"],
                             "--pattern", component["name"], "--dir", temporary], timeout=2400)
                except (ValueError, OSError, subprocess.SubprocessError):
                    raise ValueError("Runtime download failed. Check GitHub access and retry, or use a downloaded release.") from None
            verify_file(staged, component)
            staged.replace(destination)
    verify_file(destination, component)
    return destination


def verify_file(path, expected):
    if path.is_symlink() or path.stat().st_size != expected["bytes"] or digest(path) != expected["sha256"]:
        raise ValueError("Runtime checksum mismatch: " + path.name)


def preserve_holes(target, holes):
    """APFS can allocate skipped write ranges; deallocate verified zero ranges."""
    if sys.platform != "darwin" or not holes:
        return
    target.flush()
    block = os.fstatvfs(target.fileno()).f_frsize
    for start, end in holes:
        start = (start + block - 1) // block * block
        end = end // block * block
        if end <= start:
            continue
        try:
            # Darwin F_PUNCHHOLE, fpunchhole_t: flags, reserved, offset, length.
            fcntl.fcntl(target.fileno(), 99, struct.pack("=IIqq", 0, 0, start, end - start))
        except OSError as error:
            if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                return  # Filesystems without hole punching still retain exact bytes.
            raise


def extract_vm(archive, destination, vm):
    """Extract only inventoried regular files; keep zero-filled disk templates sparse."""
    destination.mkdir()
    seen = set()
    with tarfile.open(archive, "r|gz") as bundle:
        for entry in bundle:
            if entry.name == vm["root"] and entry.isdir():
                continue
            prefix, separator, name = entry.name.partition("/")
            expected = vm["files"].get(name)
            if (prefix != vm["root"] or not separator or expected is None or name in seen
                    or not entry.isfile() or entry.size != expected["bytes"]):
                raise ValueError("Unexpected file in the runtime archive.")
            seen.add(name)
            path = destination / name
            hasher = hashlib.sha256()
            # extractfile expands GNU/PAX sparse holes as zeros in streaming mode.
            # Hash the complete logical file, and preserve holes in the output.
            with bundle.extractfile(entry) as source, open(path, "xb") as target:
                remaining = entry.size
                holes = []
                while remaining:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("Incomplete runtime archive.")
                    hasher.update(chunk)
                    if not chunk.strip(b"\0"):
                        start = entry.size - remaining
                        if holes and holes[-1][1] == start:
                            holes[-1][1] += len(chunk)
                        else:
                            holes.append([start, start + len(chunk)])
                        target.seek(len(chunk), 1)
                    else:
                        target.write(chunk)
                    remaining -= len(chunk)
                target.truncate(entry.size)
                preserve_holes(target, holes)
            if hasher.hexdigest() != expected["sha256"]:
                raise ValueError("Unpacked VM checksum mismatch: " + name)
    if seen != set(vm["files"]):
        raise ValueError("Runtime archive is missing required files.")


def verify_vm(directory, release):
    for name, expected in release["vm"]["files"].items():
        verify_file(directory / name, expected)
    manifest = json.loads(read(directory / "manifest.json"))
    for key in ("os_image_hash", "runtime_sha256", "dsmack_revision"):
        if manifest.get(key) != release[key]:
            raise ValueError("VM measurement differs from the approved runtime release.")
    if (manifest.get("problem_publisher") != release["publisher_public_key"]
            or manifest.get("purpose") != "openrsi.dsmack-runtime.v1"
            or manifest.get("official") is not False or "harness-build-v2" not in manifest.get("features", [])):
        raise ValueError("Unsupported VM manifest.")
    if ("byte-export-v1" in manifest.get("features", [])) != (not extractor_required(release)):
        raise ValueError("VM result transport differs from its signed release.")


def extractor_present(image):
    try:
        result = json.loads(command(["docker", "image", "inspect", image]))[0]
        return result["Id"] == image and result["Architecture"] == "arm64" and result["Os"] == "linux"
    except (ValueError, OSError, subprocess.SubprocessError, KeyError):
        return False


def runtime_storage(workspace):
    return {"runtime": str(Path(workspace) / "runtime"), "downloads": str(Path(workspace) / "downloads")}


def storage_paths(release, directory, storage=None):
    if storage:
        return Path(storage["runtime"]) / release["id"], Path(storage["downloads"]) / release["id"]
    # Detached workers started before the layout change keep their original paths.
    return directory / release["id"], directory / (release["id"] + "-downloads")


def prepare_extractor(release, directory, progress, imported=None, storage=None):
    if not extractor_required(release):
        return
    if not extractor_present(release["extractor"]["image"]):
        _, downloads = storage_paths(release, directory, storage)
        downloads.mkdir(parents=True, exist_ok=True)
        progress("downloading")
        extractor = fetch_component(release["extractor"], downloads, imported)
        progress("loading")
        command(["docker", "load", "--input", str(extractor)], timeout=600)
        if not extractor_present(release["extractor"]["image"]):
            raise ValueError("Docker did not load the expected ARM64 result extractor.")


def download_details(release, directory, assets=None, storage=None):
    target, downloads = storage_paths(release, directory, storage)
    commands = {}
    archive_commands = [
        shlex.join(["mkdir", "-p", str(downloads)]),
        shlex.join(["gh", "release", "download", CHANNEL_TAG, "--repo", "Layr-Labs/enchantment",
                    "--pattern", "mac-runtime-release.json", "--dir", str(downloads), "--skip-existing"])]
    for key in release_components(release):
        item = release[key]
        archive_commands.append(shlex.join([
            "gh", "release", "download", item["tag"], "--repo", item["repository"],
            "--pattern", item["name"], "--dir", str(downloads), "--skip-existing"]))
    # Validate the archive before Docker loads it; these hashes came from signed metadata.
    checksums = "".join(release[key]["sha256"] + "  " + release[key]["name"] + "\n"
                        for key in release_components(release))
    checksum_command = "(cd " + shlex.quote(str(downloads)) + " && printf %s " + shlex.quote(checksums) + " | shasum -a 256 -c -)"
    if extractor_required(release):
        checksum_command += " && " + shlex.join(["docker", "load", "--input", str(downloads / release["extractor"]["name"])])
    archive_commands.append(checksum_command)
    commands["github-releases"] = "\n".join(archive_commands)
    sources = []
    for key, label in (("vm", "Linux VM and sandbox"), ("extractor", "Result extractor"), ("pins", "Runtime metadata")):
        if key not in release_components(release):
            continue
        component = release[key]
        sources.append({"key": key, "label": label, "name": component["name"],
                        "digest": "sha256:" + component["sha256"],
                        "bytes": component["bytes"], "url":
            f'https://github.com/{quote(component["repository"], safe="/")}/releases/download/'
            f'{quote(component["tag"], safe="")}/{quote(component["name"], safe="")}'})
        if key == "vm":
            sources[-1]["unpacked_bytes"] = sum(item["bytes"] for item in component["files"].values())
    return {"result_transport": release.get("result_transport"), "download_sources": sources, "download_commands": commands, "distribution": "github-releases",
            "bytes": sum(source["bytes"] for source in sources),
            "download_directory": str(downloads),
            "install_directory": str(assets or target)}


def stage_runtime(release, directory, progress, imported=None, storage=None):
    """Prepare verified runtime files without downloading or changing the Mac app."""
    target, downloads = storage_paths(release, directory, storage)
    target.parent.mkdir(parents=True, exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        required = sum(v["bytes"] for v in release["vm"]["files"].values()) + 2 * GIB
        if shutil.disk_usage(target.parent).free < required:
            raise ValueError(f"Free {required / GIB:.1f} GiB to stage this runtime while keeping the previous VM.")
        progress("downloading")
        archive = fetch_component(release["vm"], downloads, imported)
        pins = fetch_component(release["pins"], downloads, imported)
        with tempfile.TemporaryDirectory(prefix="stage-", dir=target.parent) as temporary:
            stage = Path(temporary) / "vm"
            progress("extracting")
            extract_vm(archive, stage, release["vm"])
            shutil.copyfile(pins, stage / "runtime-pins.json")
            if hashlib.sha256(canonical(json.loads(read(pins)))).hexdigest() != release["runtime_sha256"]:
                raise ValueError("Runtime pins do not match the VM.")
            verify_vm(stage, release)
            stage.rename(target)
    else:
        progress("verifying")
        verify_vm(target, release)
        verify_file(target / "runtime-pins.json", release["pins"])
    prepare_extractor(release, directory, progress, imported, storage)
    return target


class RuntimeUpdate:
    def __init__(self, state, mac):
        self.directory = Path(state) / "runtime-updates"
        self.mac = mac
        self.storage = runtime_storage(mac.workspace)
        self.process = None

    def status(self):
        record = jobs.read(self.directory / "progress.json", {"state": "idle"})
        active = jobs.active(self.directory / "job") or (self.process is not None and self.process.poll() is None)
        if record.get("state") in BUSY and not active:
            record = {"state": "failed", "error": "Runtime update interrupted. Retry to reuse verified downloads."}
        # The worker verifies signatures with the configured Mac Python environment.
        # This projection is for display only; update() always authenticates the source.
        release = jobs.read(self.directory / "selected.json") or release_from(read(BOOTSTRAP))
        try:
            config = self.mac.config()
            current = json.loads(read(Path(config["assets"]) / "manifest.json"))
            installed = current.get("os_image_hash") == release["os_image_hash"]
        except (OSError, ValueError):
            installed = False
        return {**record, "active": bool(active), "available": release["label"],
                "release_id": release["id"], "installed": installed,
                **download_details(release, self.directory, config["assets"] if installed else None,
                                   jobs.read(self.directory / "request.json", {}).get("storage")
                                   if active or record.get("state") == "ready" else self.storage),
                "configured": self.mac.config_file.is_file(),
                "channel": os.environ.get("OPENRSI_RUNTIME_CHANNEL") or "github"}

    def start(self, imported=None):
        status = self.status()
        if status["active"] or status["state"] == "ready":
            return status
        config = self.mac.config()
        if imported is not None and (not isinstance(imported, str) or not Path(imported).is_absolute()
                                     or not Path(imported).is_dir()):
            raise ValueError("Choose an absolute folder containing the downloaded runtime release.")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        jobs.write(self.directory / "request.json", {"config": config,
                   "config_sha256": digest(self.mac.config_file), "imported": imported,
                   "channel": os.environ.get("OPENRSI_RUNTIME_CHANNEL"), "storage": self.storage})
        jobs.write(self.directory / "progress.json", {"state": "checking"})
        try:
            self.process = jobs.start(self.directory / "job",
                [config["python"], "-B", str(Path(__file__).resolve()), str(self.directory)], self.mac.workspace)
        except OSError:
            jobs.write(self.directory / "progress.json", {"state": "failed", "error": "Could not start runtime update."})
            raise
        return self.status()

    def activate(self):
        """Called under the dashboard lock; never alter an active job's config or VM."""
        record = jobs.read(self.directory / "progress.json", {})
        if record.get("state") != "ready":
            return False
        if any(j["active"] or (j["state"] == "unknown" and not j["reviewed"]) for j in self.mac.job_records()):
            return False
        config = self.mac.config()
        pending = jobs.read(self.directory / "pending.json")
        # Reconcile a crash after the atomic configuration switch.
        if config == pending["next_config"]:
            jobs.write(self.directory / "progress.json", {"state": "installed", "installed_at": time.time()})
            return True
        if digest(self.mac.config_file) != pending["config_sha256"]:
            jobs.write(self.directory / "progress.json", {"state": "failed",
                       "error": "Mac configuration changed during the update. Retry using the new configuration."})
            return False
        lease_path = Path(config["state"]) / ".active-run.lock"
        with open(lease_path, "a") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            if digest(Path(config["assets"]) / "runner.json") != pending["runner_sha256"]:
                raise ValueError("Runner configuration changed. Retry the runtime update.")
            # The previous VM and its runner.json remain untouched.
            jobs.write(self.directory / "previous-config.json", config)
            jobs.write(self.mac.config_file, pending["next_config"])
            jobs.write(self.directory / "progress.json", {"state": "installed", "installed_at": time.time()})
            return True


def update(directory):
    directory = Path(directory).resolve()
    os.umask(0o077)

    def progress(state, **fields):
        jobs.write(directory / "progress.json", {"state": state, **fields})

    try:
        request = jobs.read(directory / "request.json")
        config, imported = request["config"], request["imported"]
        # Accepted sequence is local bookkeeping, not authority for a new download.
        # It survives manager upgrades that replace the bundled release/pin.
        old = release_from(read(directory / "release.json")) if (directory / "release.json").is_file() else release_from(read(BOOTSTRAP))
        if imported:
            raw = read(Path(imported) / "mac-runtime-release.json")
        elif request["channel"]:
            url = request["channel"]
            if not url.startswith("https://"):
                raise ValueError("The runtime release channel must use HTTPS.")
            # A redirect cannot establish trust: the payload still needs the pinned signature.
            with urllib.request.urlopen(url, timeout=30) as response:
                raw = response.read(128 * 1024 + 1)
        else:
            raw = github_channel()
        release = release_from(raw)
        if (release["sequence"] < old["sequence"] or
                (release["sequence"] == old["sequence"] and canonical(release) != canonical(old))):
            raise ValueError("Runtime release rollback or conflicting sequence rejected.")
        current = json.loads(read(Path(config["assets"]) / "manifest.json"))
        if current.get("os_image_hash") not in [release["os_image_hash"], *release["replaces"]]:
            raise ValueError("This release does not replace the installed VM. Keep the current runtime.")
        runner = compatible(config, release)
        remember_release(directory, raw)
        temporary = directory / "release.tmp"
        temporary.write_bytes(raw)
        temporary.replace(directory / "release.json")
        jobs.write(directory / "selected.json", release)
        if current["os_image_hash"] == release["os_image_hash"]:
            pins_path = config.get("pins") or str(Path(config["enchantment"]) / "runner/runtime-pins.json")
            if hashlib.sha256(canonical(json.loads(read(pins_path)))).hexdigest() != release["runtime_sha256"]:
                raise ValueError("Installed VM matches, but its configured runtime pins do not. Repair the host configuration.")
            if extractor_required(release) and runner.get("extractor_image") != release["extractor"]["image"]:
                raise ValueError("Installed VM matches, but the configured extractor differs. Repair the runner configuration.")
            prepare_extractor(release, directory, progress, imported, request.get("storage"))
            progress("installed", checked_at=time.time())
            return
        runner_sha256 = digest(Path(config["assets"]) / "runner.json")
        target = stage_runtime(release, directory, progress, imported, request.get("storage"))
        if extractor_required(release):
            runner["extractor_image"] = release["extractor"]["image"]
        else:
            runner.pop("extractor_image", None)
        jobs.write(target / "runner.json", runner)
        next_config = {**config, "assets": str(target), "pins": str(target / "runtime-pins.json")}
        jobs.write(directory / "pending.json", {"next_config": next_config,
                   "config_sha256": request["config_sha256"], "runner_sha256": runner_sha256})
        progress("ready", directory=str(target))
    except Exception as error:
        progress("failed", error=str(error)[:500])
        raise


if __name__ == "__main__":
    update(sys.argv[1])
