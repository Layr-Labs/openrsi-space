"""Local harness references. Registration never builds, runs or uploads source."""
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
import uuid

import jobs


def valid_name(name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 120 or name != name.strip()
            or any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in name)):
        raise ValueError("Harness name must be 1–120 characters without surrounding whitespace or control characters.")
    return name


def prepare_workspace(workspace, body):
    """Create only an empty development folder; retries select the same folder."""
    if set(body) != {"name", "request_id"}:
        raise ValueError("Supply name and request_id to prepare a harness workspace.")
    name = valid_name(body["name"])
    request_id = body["request_id"]
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise ValueError("request_id must be 32 lowercase hexadecimal characters.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "harness"
    leaf = f"{slug}-{request_id}"
    development = Path(workspace) / "harness-dev"
    development.mkdir(parents=True, exist_ok=True)
    folder = development / leaf
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("The harness workspace must be a regular directory.")
    return {"path": str(folder.resolve()), "ready_path": str((Path(workspace) / "harness" / leaf / "v1").resolve())}


def read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Expected a bounded regular harness file.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Harness file exceeds the registration limit.")
    return data


class HarnessRegistry:
    def __init__(self, state):
        self.path = Path(state) / "harnesses.json"

    def items(self):
        try:
            value = json.loads(read_regular(self.path, 4 * 1024 * 1024))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise ValueError("Cannot read the saved harness registry; preserve it and inspect the file.") from None
        if (not isinstance(value, dict) or value.get("version") != 1
                or not isinstance(value.get("items"), list)
                or any(not isinstance(item, dict) or not all(
                    isinstance(item.get(key), str) for key in ("id", "name", "path"))
                    for item in value["items"])):
            raise ValueError("Invalid harness registry; preserve it and inspect the file.")
        for item in value["items"]:
            # Older path-only registrations become a single v1 without rewriting disk.
            item.setdefault("versions", [{"version": "v1", "path": item["path"],
                                          "created_at": item.get("created_at")}])
            versions = item["versions"]
            if (not isinstance(versions, list) or not versions or any(
                    not isinstance(v, dict) or not isinstance(v.get("path"), str)
                    or not isinstance(v.get("version"), str)
                    or not re.fullmatch(r"v[1-9][0-9]*", v["version"]) for v in versions)
                    or len({v["version"] for v in versions}) != len(versions)
                    or len({v["path"] for v in versions}) != len(versions)
                    or item["path"] not in {v["path"] for v in versions}):
                raise ValueError("Invalid harness versions; preserve the registry and inspect the file.")
        return value["items"]

    def snapshot(self):
        try:
            return {"items": self.items()}
        except ValueError as error:
            return {"items": [], "error": str(error)}

    def register(self, body):
        if not {"name", "path"} <= set(body) or set(body) - {"name", "path", "harness_id", "version", "workspace_path"}:
            raise ValueError("Supply name, path and optionally harness_id, version and workspace_path.")
        name, raw_path = valid_name(body["name"]), body["path"]
        identity, version = body.get("harness_id"), body.get("version")
        if "harness_id" in body and (not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{32}", identity)):
            raise ValueError("harness_id must identify an existing registered harness.")
        if "version" in body and (not isinstance(version, str) or not re.fullmatch(r"v[1-9][0-9]*", version)):
            raise ValueError("Harness version must be v1, v2, v3, or another positive version number.")
        workspace_path = body.get("workspace_path")
        if "workspace_path" in body:
            if (not isinstance(workspace_path, str) or not Path(workspace_path).is_absolute()
                    or not Path(workspace_path).is_dir()):
                raise ValueError("workspace_path must be an existing absolute development folder.")
            workspace_path = str(Path(workspace_path).resolve(strict=True))
        if not isinstance(raw_path, str) or not Path(raw_path).is_absolute():
            raise ValueError("Harness path must be an absolute local folder path.")
        try:
            folder = Path(raw_path).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Harness path must be a folder containing harness.json.")
            manifest = json.loads(read_regular(folder / "harness.json", 64 * 1024))
        except (OSError, ValueError, RuntimeError):
            raise ValueError("Cannot read a valid harness.json from that local folder (maximum 64 KiB).") from None
        execution = manifest.get("execution") if isinstance(manifest, dict) else None
        if (not isinstance(manifest, dict) or manifest.get("kind") != "harness"
                or not isinstance(execution, dict) or execution.get("interface") != "openrsi-exec-v1"):
            raise ValueError("Use the Mac harness contract: kind harness with execution.interface openrsi-exec-v1.")
        entrypoint = execution.get("entrypoint")
        if (not isinstance(entrypoint, list) or not entrypoint
                or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in entrypoint)):
            raise ValueError("execution.entrypoint must be a nonempty array of command arguments.")
        dockerfile = execution.get("dockerfile")
        if (not isinstance(dockerfile, str) or not dockerfile or Path(dockerfile).is_absolute()
                or ".." in Path(dockerfile).parts):
            raise ValueError("execution.dockerfile must name a file inside the harness folder.")
        try:
            source = folder / dockerfile
            source.resolve(strict=True).relative_to(folder)
            read_regular(source, 1024 * 1024)
        except (OSError, ValueError, RuntimeError):
            raise ValueError("Cannot read the declared Dockerfile inside the harness folder (maximum 1 MiB).") from None
        items = self.items()
        owner = next((item for item in items if any(v["path"] == str(folder) for v in item["versions"])), None)
        item = next((item for item in items if item["id"] == identity), None) if identity else owner
        if identity and item is None:
            raise ValueError("Unknown harness_id. Register the first version without harness_id.")
        if owner and item["id"] != owner["id"]:
            raise ValueError("That folder is already registered to another harness.")
        if item is None and workspace_path:
            item = next((item for item in items if item.get("workspace_path") == workspace_path), None)
        created = item is None
        if created:
            item = {"id": uuid.uuid4().hex, "name": name, "path": str(folder),
                    "created_at": time.time(), "versions": []}
            items.append(item)
        previous = json.dumps(item, sort_keys=True)
        if workspace_path:
            if item.get("workspace_path") not in (None, workspace_path):
                raise ValueError("Keep the registered development folder when publishing another version.")
            if any(other["id"] != item["id"] and other.get("workspace_path") == workspace_path for other in items):
                raise ValueError("That development folder belongs to another harness.")
            item["workspace_path"] = workspace_path
        same_path = next((v for v in item["versions"] if v["path"] == str(folder)), None)
        if same_path and version not in (None, same_path["version"]):
            raise ValueError("Each version needs a separate source snapshot folder. Do not replace a registered version.")
        version = version or (same_path["version"] if same_path else
                              f"v{max((int(v['version'][1:]) for v in item['versions']), default=0) + 1}")
        same_version = next((v for v in item["versions"] if v["version"] == version), None)
        if same_version and same_version["path"] != str(folder):
            raise ValueError("That version is already registered. Use a new version and source snapshot folder.")
        if not same_path:
            if item["versions"] and int(version[1:]) <= max(int(v["version"][1:]) for v in item["versions"]):
                raise ValueError("New versions must follow the latest registered version.")
            item["versions"].append({"version": version, "path": str(folder), "created_at": time.time()})
            item["path"] = str(folder)
        item["name"] = name
        if not created and json.dumps(item, sort_keys=True) == previous:
            return item, False
        if not created:
            item["updated_at"] = time.time()
        document = {"version": 1, "items": items}
        if len(json.dumps(document).encode()) > 4 * 1024 * 1024:
            raise ValueError("Harness registry exceeds its 4 MiB limit.")
        jobs.write(self.path, document)
        return item, created
