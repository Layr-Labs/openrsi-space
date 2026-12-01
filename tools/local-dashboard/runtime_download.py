"""Prepare the newest signed compatible runtime on first setup."""
import os
from pathlib import Path
import shutil
import sys
import time

import jobs
from runtime_updates import (BOOTSTRAP, BUSY, ReleaseChannelUnavailable, canonical,
                             check_app, download_details, fetch_release_channel, read, release_from,
                             release_components, runtime_storage, stage_runtime, storage_paths)


BUNDLED_RUNTIME = Path(__file__).resolve().parents[2] / "bundled-runtime"


def selected_release(directory):
    saved = Path(directory) / "release.json"
    return release_from(read(saved if saved.is_file() else BOOTSTRAP))


def installed_app():
    for path in (Path("/Applications/OpenRSICoreDev.app"),
                 Path.home() / "Applications/OpenRSICoreDev.app"):
        if path.is_dir():
            return str(path)
    return None


def compatible_first_setup(release, bootstrap, app):
    # The bundled contract identifies the host capabilities this manager supports.
    if (release["host_api"] != bootstrap["host_api"]
            or release["dsmack_revision"] != bootstrap["dsmack_revision"]
            or not set(release["host_features"]) <= set(bootstrap["host_features"])
            or release.get("result_transport") != bootstrap.get("result_transport")
            or release["runner"]["app_id"] != bootstrap["runner"]["app_id"]):
        raise ValueError("The newest VM requires updated manager or host software.")
    if app:
        check_app({**release["runner"], "app": app}, release)
    elif not set(release["runner"]["cdhashes"]) & set(bootstrap["runner"]["cdhashes"]):
        raise ValueError("The newest VM requires a newer Mac app. Install it from Iru Self Service first.")


def choose_release(directory, channel, app):
    bootstrap = release_from(read(BOOTSTRAP))
    current = selected_release(directory)
    try:
        raw = fetch_release_channel(channel)
    except ReleaseChannelUnavailable:
        compatible_first_setup(current, bootstrap, app)
        return current, "Could not check for newer releases. Using the last verified compatible release."
    candidate = release_from(raw)
    # Reject bad evidence rather than disguising a trust failure as offline setup.
    for previous in (bootstrap, current):
        if (candidate["sequence"] < previous["sequence"] or
                (candidate["sequence"] == previous["sequence"] and canonical(candidate) != canonical(previous))):
            raise ValueError("Runtime release rollback or conflicting sequence rejected.")
    try:
        compatible_first_setup(candidate, bootstrap, app)
    except ValueError as error:
        compatible_first_setup(current, bootstrap, app)
        return current, str(error) + " Using the last verified compatible release; see System updates."
    temporary = Path(directory) / "release.tmp"
    temporary.write_bytes(raw)
    temporary.replace(Path(directory) / "release.json")
    return candidate, ""


def matching_bundle(bundle, release):
    if not bundle or not Path(bundle).is_dir():
        return None
    bundled = release_from(read(Path(bundle) / "mac-runtime-release.json"))
    if all(key in bundled and all(bundled[key][field] == release[key][field]
                                 for field in ("name", "bytes", "sha256"))
           for key in release_components(release)):
        return str(Path(bundle).resolve())
    return None


class RuntimeDownload:
    def __init__(self, state, workspace=None, bundle=None):
        # Preserve the old combined ZIP cache and all configured runtime paths.
        self.directory = Path(state) / "mac-runtime" / "components"
        self.storage = runtime_storage(workspace or state)
        self.bundle = Path(bundle) if bundle is not None else BUNDLED_RUNTIME
        self.process = None

    def status(self):
        release = selected_release(self.directory)
        record = jobs.read(self.directory / "progress.json", {"state": "missing"})
        active = jobs.active(self.directory / "job") or (
            self.process is not None and self.process.poll() is None)
        if record.get("state") in BUSY and not active:
            record = {"state": "failed", "error": "Download interrupted. Retry to reuse verified files."}
        if not active and record.get("release_id", release["id"]) != release["id"]:
            record = {"state": "missing"}
        if record.get("state") == "ready" and not Path(record.get("assets", ""), "manifest.json").is_file():
            record = {"state": "missing"}
        storage = jobs.read(self.directory / "request.json", {}).get("storage") if active or record.get("state") == "ready" else self.storage
        return {**record, "active": bool(active), "release_id": release["id"],
                "bundled": record.get("bundled", self.bundle.is_dir()),
                "available": release["label"], "directory": str(self.directory),
                **download_details(release, self.directory, record.get("assets"), storage)}

    def prepare_default(self, mac):
        """First-launch setup only. A configured host keeps its selected runtime."""
        if sys.platform != "darwin" or mac.config_file.exists():
            return
        try:
            self.start()
        except (OSError, ValueError) as error:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            jobs.write(self.directory / "progress.json", {
                "state": "failed", "error": str(error)[:500]})

    def start(self):
        current = self.status()
        if current["active"] or current["state"] == "ready":
            return current
        imported = str(self.bundle.resolve()) if self.bundle.is_dir() else None
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        jobs.write(self.directory / "request.json", {"storage": self.storage, "imported": imported,
                   "channel": os.environ.get("OPENRSI_RUNTIME_CHANNEL"), "app": installed_app()})
        jobs.write(self.directory / "progress.json", {"state": "checking", "release_id": current["release_id"]})
        try:
            self.process = jobs.start(self.directory / "job",
                [sys.executable, "-B", str(Path(__file__).resolve()), str(self.directory)], self.directory)
        except OSError:
            jobs.write(self.directory / "progress.json", {"state": "failed", "error": "Could not start download."})
            raise
        return self.status()


def download(directory):
    directory = Path(directory).resolve()
    os.umask(0o077)
    release = None
    notice = ""
    imported = None

    def progress(state, **fields):
        jobs.write(directory / "progress.json", {"state": state,
                   **({"release_id": release["id"], "bundled": bool(imported)} if release else {}),
                   **({"notice": notice} if notice else {}), **fields})

    try:
        request = jobs.read(directory / "request.json", {})
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        progress("checking")
        release, notice = choose_release(directory, request.get("channel"), request.get("app"))
        imported = matching_bundle(request.get("imported"), release)
        target, downloads = storage_paths(release, directory, request.get("storage"))
        local = imported or target.is_dir() or all(
            (downloads / release[key]["name"]).is_file() for key in release_components(release))
        if not local and not shutil.which("gh"):
            raise ValueError("Sign in with GitHub CLI to download the runtime from Layr-Labs/enchantment.")
        if not release.get("result_transport") and not shutil.which("docker"):
            raise ValueError("Install and start Docker to load the result extractor required by this older runtime.")
        assets = stage_runtime(release, directory, progress, imported=imported,
                               storage=request.get("storage"))
        progress("ready", assets=str(assets), pins=str(assets / "runtime-pins.json"),
                 downloaded_at=time.time())
    except Exception as error:
        progress("failed", error=str(error)[:500])
        raise


if __name__ == "__main__":
    download(sys.argv[1])
