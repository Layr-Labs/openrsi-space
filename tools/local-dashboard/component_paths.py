"""Validate selected installed components before changing a Mac configuration."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import jobs
from runtime_updates import canonical, check_app, digest, extractor_present, read, verify_vm, extractor_required


class ComponentPaths:
    def __init__(self, state, mac):
        self.directory = Path(state) / "component-paths"
        self.mac = mac
        self.process = None

    def selections(self):
        return jobs.read(self.directory / "selections.json", {})

    def status(self):
        record = jobs.read(self.directory / "progress.json", {"state": "idle"})
        active = jobs.active(self.directory / "job") or (
            self.process is not None and self.process.poll() is None)
        if record.get("state") == "validating" and not active:
            record = {"state": "failed", "error": "Location check interrupted. Save again to retry."}
        return {**record, "active": bool(active)}

    def start(self, values):
        if set(values) != {"app", "assets", "extractor_image"}:
            raise ValueError("Provide the Mac app path, VM folder, and Docker image ID.")
        configured = self.mac.config_file.is_file()
        for key in ("app", "assets"):
            if not configured and key == "assets" and values[key] == "":
                continue
            if not isinstance(values[key], str) or not Path(values[key]).expanduser().is_absolute():
                raise ValueError("Choose an absolute path for " + key + ".")
        if not isinstance(values["extractor_image"], str) or (values["extractor_image"] and not re.fullmatch(r"sha256:[0-9a-f]{64}", values["extractor_image"])):
            raise ValueError("Use the full sha256 Docker image ID for the result extractor.")
        if self.status()["active"]:
            raise ValueError("Wait for the current location check to finish.")
        if not configured:
            # A first-time location is a preference, not enrollment or release approval.
            import plistlib
            app = Path(values["app"]).expanduser().resolve(strict=True)
            with (app / "Contents/Info.plist").open("rb") as stream:
                info = plistlib.load(stream)
            if info.get("CFBundleIdentifier") != "com.eigenlabs.openrsi.dev":
                raise ValueError("Choose OpenRSICoreDev.app.")
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            jobs.write(self.directory / "selections.json", {**values, "app": str(app)})
            jobs.write(self.directory / "progress.json", {
                "state": "saved", "message": "App location saved. Finish Mac enrollment before an attested run."})
            return self.status()
        if any(j["active"] or (j["state"] == "unknown" and not j["reviewed"]) for j in self.mac.job_records()):
            raise ValueError("Wait until Mac runs finish before changing locations.")
        config = self.mac.config()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        jobs.write(self.directory / "request.json", {
            "values": values, "config": config, "config_file": str(self.mac.config_file),
            "config_sha256": digest(self.mac.config_file),
            "runner_sha256": digest(Path(config["assets"]) / "runner.json")})
        jobs.write(self.directory / "progress.json", {"state": "validating"})
        try:
            self.process = jobs.start(self.directory / "job",
                [config["python"], "-B", str(Path(__file__).resolve()), str(self.directory)], self.mac.workspace)
        except OSError:
            jobs.write(self.directory / "progress.json", {"state": "failed", "error": "Could not check the selected locations."})
            raise
        return self.status()


def load_release(directory, manifest):
    from runtime_setup import installed_release
    return installed_release(directory, manifest)


def change_paths(directory):
    directory = Path(directory)
    os.umask(0o077)
    try:
        request = jobs.read(directory / "request.json")
        config, values = request["config"], request["values"]
        app = Path(values["app"]).expanduser().resolve(strict=True)
        assets = Path(values["assets"]).expanduser().resolve(strict=True)
        manifest = json.loads(read(assets / "manifest.json"))
        release = load_release(directory.parent / "runtime-updates", manifest)
        if release is None:
            raise ValueError("This VM is not a known approved release. Download matching components first.")
        # Full verification runs in a detached worker, not the HTTP request.
        verify_vm(assets, release)
        runner_path = Path(config["assets"]) / "runner.json"
        original = json.loads(read(runner_path))
        if original.get("app_id") != release["runner"]["app_id"]:
            raise ValueError("This app needs a different enrollment. Reconfigure and enroll the Mac host first.")
        runner = {**original, "app": str(app), "extractor_image": values["extractor_image"],
                  "cdhashes": release["runner"]["cdhashes"]}
        check_app(runner, release)
        if extractor_required(release):
            if values["extractor_image"] != release["extractor"]["image"] or not extractor_present(values["extractor_image"]):
                raise ValueError("Select the installed Docker image matching this VM release. Start Docker if needed.")
        else:
            runner.pop("extractor_image", None)
        pins = assets / "runtime-pins.json"
        if not pins.is_file():
            pins = Path(config.get("pins") or Path(config["enchantment"]) / "runner/runtime-pins.json")
        if hashlib.sha256(canonical(json.loads(read(pins)))).hexdigest() != release["runtime_sha256"]:
            raise ValueError("The runtime pins do not match the selected VM.")
        destination = assets / "runner.json"
        same_folder = assets == Path(config["assets"]).resolve()
        if not same_folder and destination.exists() and json.loads(read(destination)) != runner:
            raise ValueError("That VM folder already has different app settings. Choose a freshly prepared VM folder.")
        with open(Path(config["state"]) / ".active-run.lock", "a") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("A Mac run is active. Save these locations after it finishes.") from None
            if (digest(request["config_file"]) != request["config_sha256"]
                    or digest(runner_path) != request["runner_sha256"]):
                raise ValueError("Configuration changed during validation. Reload and try again.")
            jobs.write(directory / "previous.json", {"config": config, "runner": original})
            jobs.write(destination, runner)
            jobs.write(request["config_file"], {**config, "assets": str(assets), "pins": str(pins)})
        checks = directory.parent / "runtime-updates"
        checks.mkdir(exist_ok=True)
        jobs.write(checks / "check.json", {"state": "unchecked", "attempted_at": 0})
        jobs.write(directory / "progress.json", {"state": "saved", "message": "Locations saved."})
    except Exception as error:
        jobs.write(directory / "progress.json", {"state": "failed", "error": str(error)[:500]})


if __name__ == "__main__":
    change_paths(sys.argv[1])
