"""Read-only release checks and status, including first-launch VM preparation."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
import urllib.request

import jobs
from component_paths import ComponentPaths
from runtime_updates import (AppApprovalRequired, BOOTSTRAP, canonical, check_app, compatible, github_channel,
                             read, release_from, remember_release, extractor_required, release_components)

DAY = 86400


def select_release(directory, channel):
    old_raw = read(directory / "release.json") if (directory / "release.json").is_file() else read(BOOTSTRAP)
    old = release_from(old_raw)
    if channel:
        if not channel.startswith("https://"):
            raise ValueError("The runtime release channel must use HTTPS.")
        with urllib.request.urlopen(channel, timeout=30) as response:
            raw = response.read(128 * 1024 + 1)
    else:
        raw = github_channel()
    release = release_from(raw)
    if (release["sequence"] < old["sequence"] or
            (release["sequence"] == old["sequence"] and canonical(release) != canonical(old))):
        raise ValueError("Runtime release rollback or conflicting sequence rejected.")
    return raw, release


def installed_release(directory, manifest):
    """Resolve the installed VM, never label it with a newer available release."""
    matches = []
    for path in [BOOTSTRAP, directory / "release.json",
                 directory.parent / "mac-runtime/components/release.json",
                 *sorted((directory / "releases").glob("*.json"))]:
        try:
            release = release_from(read(path))
        except (ValueError, OSError):
            continue
        if all(manifest.get(key) == release[key] for key in
               ("os_image_hash", "runtime_sha256", "dsmack_revision")):
            matches.append(release)
    # A new signed approval can add an app while keeping the same VM bytes.
    return max(matches, key=lambda release: release["sequence"], default=None)


def extractor_status(runner, release, *, byte_export=False):
    if byte_export or (release and not extractor_required(release)):
        return {"required": False, "present": True, "compatible": True, "message": "",
                "configured_image": "", "expected_image": None, "digest": None}
    image = runner.get("extractor_image")
    expected = release["extractor"]["image"] if release else None
    status = {"configured_image": image, "expected_image": expected, "digest": None,
              "present": None, "compatible": None}
    if not image:
        return {**status, "present": False, "compatible": False if expected else None,
                "message": "Set the result extractor’s Docker image ID in Current versions."}
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format",
             '{"id":{{json .Id}},"architecture":{{json .Architecture}},"os":{{json .Os}}}', image],
            capture_output=True, text=True, timeout=3)
        if result.returncode:
            if "No such image" in result.stderr:
                return {**status, "present": False, "compatible": False if expected else None,
                        "needs_download": image == expected,
                        "message": "Result extractor is missing. Download and update the runtime below."
                        if image == expected else
                        "Result extractor is missing. Check its Docker image ID in Current versions."}
            raise ValueError("Docker unavailable")
        actual = json.loads(result.stdout)
        matches = (actual["id"] == expected and actual["architecture"] == "arm64"
                   and actual["os"] == "linux") if expected else None
        return {**status, "digest": actual["id"], "present": True, "compatible": matches,
                "message": "Result extractor does not match this VM. Select the matching Docker image "
                "in Current versions." if matches is False else
                "VM compatibility is unknown." if matches is None else ""}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {**status, "message": "Start Docker to check the installed result extractor."}


class RuntimeSetup:
    def __init__(self, updater, download=None):
        self.updater = updater
        self.download = download
        self.directory = updater.directory
        self.process = None
        self.paths = ComponentPaths(self.directory.parent, updater.mac)

    def status(self):
        record = jobs.read(self.directory / "check.json", {})
        active = jobs.active(self.directory / "check-job") or (
            self.process is not None and self.process.poll() is None)
        if record.get("state") == "checking" and not active:
            record = {**record, "state": "failed", "error": "Update check interrupted. Check again."}
        runner, config = {}, {}
        try:
            config = self.updater.mac.config()
            runner = jobs.read(Path(config["assets"]) / "runner.json", {})
        except (ValueError, OSError):
            pass
        selections = self.paths.selections() if not self.updater.mac.config_file.exists() else {}
        app = runner.get("app") or selections.get("app")
        version = build = None
        if app:
            try:
                with open(Path(app) / "Contents/Info.plist", "rb") as stream:
                    info = plistlib.load(stream)
                version = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion")
                build = info.get("CFBundleVersion")
            except (ValueError, OSError):
                pass
        release = jobs.read(self.directory / "selected.json") or release_from(read(BOOTSTRAP))
        assets = Path(config["assets"]) if config.get("assets") else (
            Path(selections["assets"]) if selections.get("assets") else None)
        # A fresh manager already has a VM before the user connects/enrolls Core.
        # Expose its verified location without creating or rewriting host config.
        if not assets and not self.updater.mac.config_file.exists() and self.download:
            downloaded = self.download.status()
            if downloaded["state"] == "ready":
                assets = Path(downloaded["assets"])
        manifest = jobs.read(assets / "manifest.json", {}) if assets else {}
        present = bool(assets and all((assets / name).is_file() for name in
                       ("manifest.json", "Image", "initramfs.cpio.gz", "rootfs.squashfs.verity")))
        current = installed_release(self.directory, manifest)
        pair = {"compatible": None, "message": "Finish first-time setup to check app and VM compatibility."}
        if present and not app:
            pair["message"] = "VM prepared. Connect the Mac app and finish enrollment before Quickstart."
        if present and app and config:
            if current:
                try:
                    check_app(runner, current)
                    pair = {"compatible": True, "message": "Mac app and VM are a compatible pair."}
                except AppApprovalRequired as error:
                    pair = {"compatible": False, "status": "approval_required", "message": str(error)}
                except ValueError:
                    pair = {"compatible": False, "message":
                            "Mac app and VM are out of sync. Follow System updates below "
                            "to install a matching app and runtime."}
                except (OSError, subprocess.SubprocessError):
                    pair["message"] = "Could not check the installed Mac app. Confirm its location in first-time setup."
            else:
                pair["message"] = "Installed VM compatibility is unknown. Check for updates below."
        return {"check": {**record, "active": bool(active)},
                "app": {"path": app, "version": version, "build": build,
                        "present": bool(app and (Path(app) / "Contents/Info.plist").is_file()),
                        "digest": next(iter(runner.get("cdhashes", [])), None)},
                "vm": {"version": current["label"] if current else None,
                       "release_id": current["id"] if current else None,
                       "digest": manifest.get("os_image_hash"), "present": present},
                "pair": pair,
                "component_paths": self.paths.status(),
                "extractor": extractor_status(runner, current or (release if not config else None),
                                             byte_export="byte-export-v1" in manifest.get("features", [])),
                "assets": str(assets) if assets else None,
                "runtime_present": present,
                "bytes": sum(release[k]["bytes"] for k in release_components(release))}

    def check(self, force=False):
        status = self.status()
        previous = status["check"]
        update = self.updater.status()
        if (previous["active"] or status["component_paths"]["active"] or update["active"] or update["state"] == "ready"
                or (self.download and self.download.status()["active"])
                or (not force and time.time() - previous.get("attempted_at", 0) < DAY)):
            return status
        try:
            config = self.updater.mac.config()
        except (OSError, ValueError):
            config = None
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        jobs.write(self.directory / "check-request.json", {
            "config": config, "channel": os.environ.get("OPENRSI_RUNTIME_CHANNEL")})
        jobs.write(self.directory / "check.json", {"state": "checking", "attempted_at": time.time()})
        try:
            self.process = jobs.start(self.directory / "check-job",
                [(config or {}).get("python", sys.executable), "-B", str(Path(__file__).resolve()),
                 str(self.directory)], self.updater.mac.workspace)
        except OSError:
            jobs.write(self.directory / "check.json", {"state": "failed", "attempted_at": time.time(),
                       "error": "Could not start update check."})
        return self.status()


def check_release(directory):
    directory = Path(directory)
    attempted = time.time()
    try:
        request = jobs.read(directory / "check-request.json")
        raw, release = select_release(directory, request["channel"])
        result = {"state": "available", "checked_at": time.time(), "release_id": release["id"],
                  "compatible": None}
        config = request.get("config")
        if config:
            try:
                compatible(config, release)
                current = json.loads(read(Path(config["assets"]) / "manifest.json"))
                if current.get("os_image_hash") not in [release["os_image_hash"], *release["replaces"]]:
                    raise ValueError("This release does not replace the installed VM.")
                result["compatible"] = True
                result["state"] = "current" if current.get("os_image_hash") == release["os_image_hash"] else "available"
            except AppApprovalRequired as error:
                result.update(state="approval_required", compatible=False, message=str(error))
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                result.update(state="attention", compatible=False, message=str(error))
        remember_release(directory, raw)
        temporary = directory / "release.tmp"
        temporary.write_bytes(raw)
        temporary.replace(directory / "release.json")
        jobs.write(directory / "selected.json", release)
        jobs.write(directory / "check.json", {**result, "attempted_at": attempted})
    except Exception as error:
        jobs.write(directory / "check.json", {"state": "failed", "attempted_at": attempted,
                   "error": str(error)[:500]})


if __name__ == "__main__":
    check_release(sys.argv[1])
