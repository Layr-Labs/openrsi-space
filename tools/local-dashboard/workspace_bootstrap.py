"""Create a usable local workspace without running a harness or changing user files."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import jobs
import starter_harnesses

STARTERS = Path(__file__).with_name("starter-problems.json")
STARTERS_SHA256 = "c12df3b87c82df4cedbcaf112a2449bd57656a9b6a577a65dad335586ec4f23a"


def starters():
    # These publisher-signed envelopes ship with the reviewed manager source.
    # Pin their bytes so stdlib-only startup cannot accept substituted metadata.
    # The Mac host independently verifies their signatures before execution.
    raw = STARTERS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != STARTERS_SHA256:
        raise ValueError("Starter problem metadata differs from this manager release.")
    return json.loads(raw)


def document(envelope):
    raw = base64.b64decode(envelope["document"], validate=True)
    return hashlib.sha256(raw).hexdigest(), json.loads(raw)


def write_new(path, value):
    try:
        with Path(path).open("x") as stream:
            json.dump(value, stream, indent=2)
    except FileExistsError:
        pass


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class WorkspaceBootstrap:
    def __init__(self, workspace, state, mac, registry):
        self.workspace, self.state = Path(workspace), Path(state)
        self.mac, self.registry = mac, registry
        self.target = self.workspace
        self.packages = []
        self.source = None
        self.thread = None
        self.lock = threading.RLock()
        self.progress = {"state": "pending", "message": "Preparing starter workspace…"}

    def status(self):
        with self.lock:
            return dict(self.progress)

    def prepare(self):
        for name in ("harness-dev", "harness", "runs", "problems", "mac-requests"):
            (self.workspace / name).mkdir(parents=True, exist_ok=True)
        self.state.mkdir(parents=True, exist_ok=True)
        self.mac.profiles_dir.mkdir(parents=True, exist_ok=True)
        template = Path(__file__).resolve().parents[2] / "harness/return-42"
        harness = self.workspace / "harness/return-42"
        if not harness.exists():
            with tempfile.TemporaryDirectory(prefix=".starter-", dir=harness.parent) as temporary:
                staged = Path(temporary) / "return-42"
                shutil.copytree(template, staged, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                staged.rename(harness)
        # Existing folders, names, and request settings are user-owned.
        if not any(Path(item["path"]) == harness for item in self.registry.items()):
            self.registry.register({"name": "Return 42", "path": str(harness)})
        write_new(self.mac.profiles_dir / "return-42.json", {
            "harness": str(harness), "harness_name": "Return 42", "problem": "echo.42", "release": "v1",
            "offline": True, "model": {"provider": "openai", "name": "gpt-6-astra", "reasoning_effort": "medium"},
            "max_tokens": None, "max_elapsed_ms": 60000, "max_cost_microusd": 1000000})
        starter_harnesses.prepare(self.workspace, self.registry)
        defaults = starters()
        if self.mac.config_file.exists():
            config = self.mac.config()
            self.target = Path(config["state"])
            self.source = jobs.read(config["source"])
        else:
            source_file = self.state / "problem-source.json"
            write_new(source_file, defaults["source"])
            self.source = jobs.read(source_file)
        if self.source != defaults["source"]:
            self.packages = []
            self.progress = {"state": "skipped", "message": "Starter problems skipped: this workspace uses a different publisher."}
            return
        for name in ("runs", "problems"):
            (self.target / name).mkdir(parents=True, exist_ok=True)
        catalog_path = self.target / "catalog-packages.json"
        catalog = jobs.read(catalog_path) if catalog_path.exists() else {"version": 1, "packages": []}
        if not isinstance(catalog, dict) or catalog.get("version") != 1 or not isinstance(catalog.get("packages"), list):
            raise ValueError("Existing problem catalog is invalid; it was not replaced.")
        identities = {}
        for envelope in catalog["packages"]:
            _, item = document(envelope)
            identities[(item["id"], item["release"])] = envelope
        changed = not catalog_path.exists()
        self.packages = []
        for envelope in defaults["packages"]:
            _, item = document(envelope)
            identity = (item["id"], item["release"])
            if identity in identities and identities[identity] != envelope:
                continue
            self.packages.append(envelope)
            if identity not in identities:
                catalog["packages"].append(envelope)
                changed = True
        if changed:
            jobs.write(catalog_path, catalog)
        self.progress = {"state": "pending", "message": "Preparing starter problems…"}

    def problems(self):
        return [{**{key: value[key] for key in ("id", "release", "title", "description")},
                 "snapshot": snapshot, "compatible": True,
                 "downloaded": self.downloaded(envelope)}
                for envelope in self.packages for snapshot, value in [document(envelope)]]

    def downloaded(self, envelope):
        snapshot, value = document(envelope)
        directory = self.target / "problems" / snapshot
        try:
            return ((directory / "package.tar").stat().st_size == value["archive"]["bytes"]
                    and jobs.read(directory / "download.json") == envelope)
        except OSError:
            return False

    def download(self, envelope):
        snapshot, value = document(envelope)
        destination = self.target / "problems" / snapshot
        if self.downloaded(envelope):
            return
        if destination.exists():
            raise ValueError(f"Existing {value['title']} download is incomplete; it was not overwritten.")
        archive = value["archive"]
        url = urllib.parse.urljoin(self.source["url"], archive["sha256"] + ".tar")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects())
        with tempfile.TemporaryDirectory(prefix=".starter-", dir=destination.parent) as temporary:
            staged = Path(temporary) / "package"
            staged.mkdir()
            digest, count = hashlib.sha256(), 0
            deadline = time.monotonic() + 1800
            with opener.open(url, timeout=30) as response, (staged / "package.tar").open("xb") as output:
                if response.status != 200:
                    raise ValueError("Problem download did not return HTTP 200.")
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    if count > archive["bytes"] or time.monotonic() > deadline:
                        raise ValueError("Problem download exceeded its size or time limit.")
                    digest.update(chunk)
                    output.write(chunk)
            if count != archive["bytes"] or digest.hexdigest() != archive["sha256"]:
                raise ValueError("Problem download failed its publisher digest check.")
            jobs.write(staged / "download.json", envelope)
            try:
                staged.rename(destination)
            except OSError:
                if not self.downloaded(envelope):
                    raise

    def populate(self):
        try:
            for envelope in self.packages:
                if self.downloaded(envelope):
                    continue
                _, item = document(envelope)
                with self.lock:
                    self.progress = {"state": "downloading", "message": f"Downloading {item['title']} {item['release']}…"}
                self.download(envelope)
            with self.lock:
                self.progress = {"state": "ready", "message": "Starter harness and problems are ready."}
        except (OSError, ValueError) as error:
            with self.lock:
                self.progress = {"state": "failed", "message": "Starter download stopped. Retry when connected.",
                                 "error": str(error)}

    def start(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return self.status()
            try:
                self.prepare()
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.progress = {"state": "failed", "message": "Could not prepare the starter workspace.",
                                 "error": str(error)}
                return self.status()
            if self.progress["state"] == "skipped":
                return self.status()
            self.thread = threading.Thread(target=self.populate, daemon=True)
            self.thread.start()
            return self.status()
