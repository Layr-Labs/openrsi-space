"""Read-only Quickstart checks. No sudo, enrollment, downloads, VM or model calls."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

from harness_registry import read_regular

INSTALL = "https://github.com/Layr-Labs/enchantment/blob/c95cbea4e603c8b22ff811d2bec12c1d66704001/docs/releases/dev-macos-arm64-2026-11-14.md"
SECURITY = "https://support.apple.com/en-euro/guide/mac-help/mchl768f7291/mac"
GIB = 1024 ** 3


def command(args):
    """Bound command time/output; discard raw output after extracting safe facts."""
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=output,
                                    stderr=output, timeout=8, env={**os.environ, "LC_ALL": "C"})
            output.seek(0)
            data = output.read(256 * 1024 + 1)
        return (result.returncode, data) if len(data) <= 256 * 1024 else (None, b"")
    except (OSError, subprocess.SubprocessError):
        return None, b""


def read_json(path):
    try:
        value = json.loads(read_regular(path, 1024 * 1024))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def network_helper(runner):
    """Match the host's bundled-helper contract; older apps keep their path."""
    app = Path(runner.get("app", "")).resolve()
    try:
        info = plistlib.loads(read_regular(app / "Contents/Info.plist", 1024 * 1024))
    except (FileNotFoundError, NotADirectoryError):
        info = {}
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    if not isinstance(info, dict):
        return None
    helper = app / "Contents/Helpers/gvproxy"
    capability = info.get("OpenRSINetworkHelper")
    if capability is not None or helper.exists() or helper.is_symlink():
        return (helper if capability == "bundled-gvproxy-v1" and helper.is_file()
                and helper.resolve() == helper and os.access(helper, os.X_OK) else None)
    legacy = runner.get("gvproxy")
    return Path(legacy) if isinstance(legacy, str) and legacy else None


def result(identity, label, status, detail, href=INSTALL):
    return {"id": identity, "label": label, "status": status, "detail": detail, "help_url": href}


def sip_status(code, raw):
    text = raw.decode(errors="replace").strip()
    if code == 0 and text == "System Integrity Protection status: enabled.":
        return "pass"
    if code == 0 and ("disabled" in text.lower() or "custom configuration" in text.lower()):
        return "fail"
    return "manual"


def full_security_status(code, raw):
    # Never infer Full Security from SIP, absent downgrade flags, or a failed read.
    if code != 0:
        return "manual"
    match = re.search(r"(?im)^\s*(?:Security Mode|Security Policy|Secure Boot)\s*:\s*"
                      r"(Full|Reduced|Permissive) Security\s*$", raw.decode(errors="replace"))
    return "manual" if not match else "pass" if match[1].lower() == "full" else "fail"


def check(mac):
    try:
        config = mac.config()
    except (OSError, ValueError):
        config = {}
    assets = Path(config["assets"]) if config else None
    runner = read_json(assets / "runner.json") if assets else {}
    image = read_json(assets / "manifest.json") if assets else {}
    is_mac = platform.system() == "Darwin"

    def hardware():
        code, raw = command(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"]) if is_mac else (1, b"")
        ok = is_mac and (raw.strip() == b"1" and code == 0 or platform.machine() == "arm64")
        return result("hardware", "Apple Silicon Mac", "pass" if ok else "fail",
                      "Apple Silicon detected." if ok else "This release requires an Apple Silicon Mac.")

    def os_version():
        version = platform.mac_ver()[0] if is_mac else ""
        ok = bool(re.fullmatch(r"\d+(?:\.\d+){0,2}", version)) and int(version.split(".")[0]) >= 27
        return result("os", "macOS 27 or later", "pass" if ok else "fail",
                      f"macOS {version}." if ok else f"macOS 27+ required; detected {version or platform.system()}.")

    def sip():
        status = sip_status(*command(["/usr/bin/csrutil", "status"])) if is_mac else "manual"
        detail = {"pass": "SIP is enabled.", "fail": "Enable full SIP protection before an attested run.",
                  "manual": "SIP status could not be read. Run csrutil status in Terminal."}[status]
        return result("sip", "System Integrity Protection", status, detail,
                      "https://support.apple.com/en-mide/102149")

    def full_security():
        code, raw = command(["/usr/sbin/diskutil", "info", "-plist", "/"]) if is_mac else (None, b"")
        try:
            volume = plistlib.loads(raw).get("APFSVolumeGroupID") if code == 0 else None
        except (ValueError, plistlib.InvalidFileException, AttributeError):
            volume = None
        status = "manual"
        if isinstance(volume, str) and re.fullmatch(r"[0-9A-Fa-f-]{36}", volume):
            # Target the current startup volume and never prompt for credentials.
            status = full_security_status(*command(["/usr/bin/bputil", "-d", "-v", volume]))
        detail = {"pass": "The current startup volume reports Full Security.",
                  "fail": "The current startup volume reports Reduced or Permissive Security. Full Security is required for our attested workflow; see the Recovery instructions.",
                  "manual": "Could not check Full Security automatically with ordinary user permissions. This does not mean it is disabled. See the Recovery instructions to inspect it, or complete Echo 42 to test App Attest and proof acceptance."}[status]
        return result("full-security", "Full Security", status, detail, SECURITY)

    def tools():
        missing = [name for name in ("uv", "git", "gh") if not shutil.which(name)]
        python = config.get("python", sys.executable)
        code, raw = command([python, "-c",
            "import sys, cryptography; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)); print(cryptography.__version__)"])
        parts = raw.decode(errors="replace").strip().splitlines()
        python_ok = (code == 0 and len(parts) == 2 and re.fullmatch(r"\d+\.\d+", parts[0])
                     and tuple(map(int, parts[0].split("."))) >= (3, 11) and parts[1] == "50.0.0")
        if not python_ok:
            missing.append("Python 3.11+ with cryptography 50.0.0 (openrsi-space[mac])")
        return result("tools", "Host tools", "fail" if missing else "pass",
                      "Install or configure: " + ", ".join(missing) if missing else
                      "uv, Git, GitHub CLI and the host Python dependencies are available. Repository access is checked when downloading.")

    def docker():
        executable = shutil.which("docker")
        code, raw = command([executable, "info", "--format", "{{.OSType}} {{.Architecture}}"]) if executable else (1, b"")
        ok = code == 0 and raw.strip() in (b"linux aarch64", b"linux arm64")
        return result("docker", "Docker for Linux ARM64", "pass" if ok else "fail",
                      "Docker is running with Linux ARM64 support." if ok else
                      "Install or start Docker with Linux ARM64 support, then check again.",
                      "https://docs.docker.com/desktop/setup/install/mac-install/")

    def memory():
        code, raw = command(["/usr/sbin/sysctl", "-n", "hw.memsize"]) if is_mac else (None, b"")
        if code != 0 or not raw.strip().isdigit():
            return result("memory", "Memory for the VM", "manual", "Could not read physical RAM. Allow 8 GiB for the VM plus macOS and Docker.")
        total = int(raw) / GIB
        ok = total - max(2, total / 4) >= 8
        return result("memory", "Memory for the VM", "pass" if ok else "fail",
                      f"{total:g} GiB physical RAM. " + ("Enough capacity for an 8-GiB VM and the host reserve; other apps also need memory."
                      if ok else "Insufficient capacity for the qualified 8-GiB VM plus the host reserve."))

    def vm():
        pins = read_json(Path(config.get("pins", str(Path(config.get("enchantment", ".")) / "runner/runtime-pins.json"))))
        digest = hashlib.sha256(json.dumps(pins, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        required = ("Image", "initramfs.cpio.gz", "rootfs.squashfs.verity", "disk-templates.json",
                    "image-manifest.json", "policy.json", "metadata.json", "admission.json", "sha256sum.txt")
        ok = (assets and image.get("purpose") == "openrsi.dsmack-runtime.v1"
              and "harness-build-v2" in image.get("features", []) and pins
              and image.get("runtime_sha256") == digest and all((assets / name).is_file() for name in required))
        return result("vm", "Configured VM and host", "pass" if ok else "fail",
                      "VM files are present and runtime pins match the host. Full image validation happens at launch."
                      if ok else "Download the matching VM and configure its compatible Enchantment host.")

    def signature():
        app = Path(runner.get("app", ""))
        if not runner.get("app") or not app.is_dir():
            return result("runner", "Mac app", "fail",
                          "Get OpenRSI Core (Dev) from Iru Self Service and connect OpenRSICoreDev.app to the host.")
        code, _ = command(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(app)])
        inspect, raw = command(["/usr/bin/codesign", "-d", "--verbose=4", str(app)])
        hashes = re.findall(rb"CandidateCDHashFull sha256=([0-9a-f]{64})", raw)
        ok = code == 0 and inspect == 0 and any(h.decode() in runner.get("cdhashes", []) for h in hashes)
        return result("runner", "Mac app", "pass" if ok else "manual" if code is None or inspect is None else "fail",
                      "App signature is valid and its digest matches the configuration." if ok else
                      "Could not confirm the signature and configured digest. Follow the release’s app verification steps.")

    def enrollment():
        folder = Path(runner.get("enrollment", ""))
        saved = read_json(folder / "result.json") if runner.get("enrollment") else {}
        ok = (saved.get("status") == "enrolled" and saved.get("app_id") == runner.get("app_id")
              and saved.get("cdhash_full") in runner.get("cdhashes", [])
              and all((folder / name).is_file() for name in ("keyId.txt", "attestation.cbor", "clientData.bin")))
        return result("enrollment", "Saved App Attest enrollment", "pass" if ok else "fail",
                      "Enrollment files match the configured runner. The Echo 42 run confirms this Mac can use its key."
                      if ok else "Enroll the signed runner on this Mac, or configure its matching existing enrollment.")

    def helpers():
        executable, image_id = shutil.which("docker"), runner.get("extractor_image")
        helper = network_helper(runner)
        manifest = read_json(assets / "manifest.json") if assets else {}
        if "byte-export-v1" in manifest.get("features", []):
            ok = helper is not None and helper.is_file() and os.access(helper, os.X_OK)
            return result("helpers", "Mac networking helper", "pass" if ok else "fail",
                          "Bundled helper is present; this VM transfers results directly to the app." if ok else
                          "Reinstall the Mac app to restore its bundled networking helper.")
        if not executable or not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            return result("helpers", "Result extractor and network helper", "fail", "Load the release’s extractor image and complete host configuration.")
        code, raw = command([executable, "image", "inspect", image_id, "--format", "{{.Architecture}}"])
        ok = code == 0 and raw.strip() == b"arm64" and helper is not None and helper.is_file() and os.access(helper, os.X_OK)
        return result("helpers", "Result extractor and network helper", "pass" if ok else "fail",
                      "The ARM64 result extractor and Mac networking helper are present."
                      if ok else "Load the matching result extractor and reconnect the Mac app. Reinstall the app if its bundled helper is missing.")

    def disk():
        destination = Path(config.get("state", str(mac.workspace)))
        while not destination.exists() and destination != destination.parent:
            destination = destination.parent
        free = shutil.disk_usage(destination).free / GIB
        templates = read_json(assets / "disk-templates.json").get("templates", {}) if assets else {}
        sizes = [templates.get(role, {}).get("size_bytes") for role in templates]
        if set(templates) not in ({"scratch"}, {"scratch", "result"}) or not all(type(size) is int and size > 0 for size in sizes):
            return result("disk", "Free disk space", "manual", f"{free:.1f} GiB available. Configure the VM to estimate its staging space.")
        disks = sum(sizes) / GIB
        system = (assets / "rootfs.squashfs.verity").stat().st_size / GIB
        minimum = disks * (1 if runner.get("disk_staging") == "clone-v1" else 2) + system + 2
        suggested = disks * 2 + system + 6
        status = "fail" if free < minimum else "pass" if free >= suggested else "manual"
        return result("disk", "Free disk space", status, f"{free:.1f} GiB available; {suggested:.1f} GiB is a conservative setup estimate. " +
                      ("Below the runtime’s minimum staging requirement." if status == "fail" else
                       "The launch checks exact workload size and APFS clone support."))

    tasks = [hardware, os_version, sip, full_security, tools, docker, memory, vm, signature, enrollment, helpers, disk]
    def safe(task):
        try:
            return task()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return result(task.__name__, task.__name__.replace("_", " ").title(), "manual",
                          "This check could not be completed. Review configuration and check again.")
    with ThreadPoolExecutor(max_workers=6) as pool:
        checks = list(pool.map(safe, tasks))
    return {"checked_at": time.time(), "checks": checks,
            "scope": "Local prerequisites and saved setup only. Downloads test network access; an accepted Echo 42 run confirms App Attest and verifier approval."}
