"""Download problem source from Git; discovery never executes repository code."""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from openrsi_space.common import OpenRSIError, read_json, write_json

REPOSITORY = "https://github.com/Layr-Labs/openrsi-problems.git"
SHA = re.compile(r"[0-9a-f]{40}")
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


def git(root, *args):
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(root), *args],
        capture_output=True, timeout=180)
    if result.returncode:
        raise OpenRSIError("Problem repository Git operation failed: " +
                           result.stderr.decode(errors="replace").strip())
    return result.stdout.decode().strip()


def source_digest(folder):
    hashes = []
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if any(part in {".git", ".venv", "__pycache__", ".DS_Store"} for part in relative.parts):
            continue
        if path.is_symlink():
            raise OpenRSIError("Problem source must not contain symbolic links.")
        if path.is_file():
            hashes.append({"path": relative.as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                           "executable": bool(path.stat().st_mode & 0o111)})
    hashes.sort(key=lambda item: item["path"])
    return hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def discover(checkout, *, repository=REPOSITORY, commit, include_beta=False):
    """One entry per source problem, irrespective of remote runtime availability."""
    if not SHA.fullmatch(commit):
        raise OpenRSIError("Problem discovery requires an exact repository commit.")
    entries, seen = [], set()
    for track in ("problems", "beta") if include_beta else ("problems",):
        directory = checkout / track
        if directory.is_symlink():
            raise OpenRSIError("Problem directories must not be symbolic links.")
        for definition in sorted(directory.glob("*/definition.json")):
            if definition.is_symlink() or definition.parent.is_symlink():
                raise OpenRSIError("Problem definitions must remain inside the repository.")
            if definition.stat().st_size > 256 * 1024:
                raise OpenRSIError("Problem definition exceeds 256 KiB.")
            data = read_json(definition)
            identity = data.get("id") if isinstance(data, dict) else None
            if (not isinstance(identity, str) or not ID.fullmatch(identity) or identity in seen
                    or any(not isinstance(data.get(key), str) or not data[key]
                           for key in ("release", "title", "description"))):
                raise OpenRSIError(f"Invalid or duplicate problem identity in {definition.relative_to(checkout)}.")
            seen.add(identity)
            entries.append({
                "id": identity, "release": data["release"], "title": data["title"],
                "description": data["description"], "track": "beta" if track == "beta" else "stable",
                "path": definition.parent.relative_to(checkout).as_posix(),
                "source_sha256": source_digest(definition.parent),
                "repository": {"url": repository, "commit": commit},
            })
    return {"version": 1, "repository": {"url": repository, "commit": commit}, "problems": entries}


def sync(state, *, ref="main", include_beta=False, repository=REPOSITORY):
    """Resolve a ref once and keep an immutable, checksummed source snapshot."""
    root = Path(state) / "problem-repository"
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _sync(root, ref=ref, include_beta=include_beta, repository=repository)


def _sync(root, *, ref, include_beta, repository):
    if not isinstance(ref, str) or not ref or ref.startswith("-") or any(c.isspace() for c in ref):
        raise OpenRSIError("Supply a Git branch, tag or commit.")
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=root) as scratch:
        scratch = Path(scratch)
        git(scratch, "init", "--quiet")
        git(scratch, "fetch", "--quiet", "--depth=1", "--no-tags", repository, ref)
        commit = git(scratch, "rev-parse", "FETCH_HEAD^{commit}")
        destination = root / commit
        if not destination.exists():
            archive = scratch / "source.tar"
            git(scratch, "archive", "--format=tar", "--output=" + str(archive), commit)
            snapshot = scratch / "snapshot"
            unpacked = snapshot / "source"
            unpacked.mkdir(parents=True)
            with tarfile.open(archive) as tar:
                size = 0
                for item in tar.getmembers():
                    parts = Path(item.name).parts
                    size += item.size
                    if (item.name.startswith("/") or ".." in parts or not parts
                            or not (item.isfile() or item.isdir()) or size > 512 * 1024**2):
                        raise OpenRSIError("Problem repository contains unsupported paths or exceeds 512 MiB.")
                tar.extractall(unpacked, filter="data")
            manifest = discover(unpacked, repository=repository, commit=commit, include_beta=include_beta)
            # The snapshot includes the shared authoring tools used by preparation.
            manifest["tree_sha256"] = source_digest(unpacked)
            write_json(snapshot / "manifest.json", manifest)
            os.rename(snapshot, destination)
        checkout = destination / "source"
        manifest = read_json(destination / "manifest.json")
        if manifest.get("tree_sha256") != source_digest(checkout):
            raise OpenRSIError("Cached problem repository changed; use a new state directory.")
        # Track selection is a view of the same immutable source snapshot.
        manifest = {**manifest, **discover(checkout, repository=repository, commit=commit,
                                          include_beta=include_beta)}
        temporary = root / "current.tmp"
        write_json(temporary, manifest)
        os.replace(temporary, root / "current.json")
    return {**manifest, "checkout": str(checkout.resolve())}


def installed(state):
    root = Path(state) / "problem-repository"
    manifest = read_json(root / "current.json")
    commit = manifest.get("repository", {}).get("commit")
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise OpenRSIError("Invalid problem source revision; run problem sync.")
    checkout = root / commit / "source"
    if source_digest(checkout) != manifest["tree_sha256"]:
        raise OpenRSIError("Cached problem repository changed; sync into a new state directory.")
    return {**manifest, "checkout": str(checkout.resolve())}


def pull(state, identity, output):
    catalog = installed(state)
    matches = [item for item in catalog["problems"] if item["id"] == identity]
    if len(matches) != 1:
        raise OpenRSIError("Unknown source problem; run problem sync and problem list.")
    if output.exists():
        raise OpenRSIError("Problem output already exists; choose a new directory.")
    item = matches[0]
    if (Path(item["path"]).is_absolute() or ".." in Path(item["path"]).parts
            or source_digest(Path(catalog["checkout"]) / item["path"]) != item["source_sha256"]):
        raise OpenRSIError("Problem source differs from its synced identity.")
    shutil.copytree(Path(catalog["checkout"]) / item["path"], output)
    return {**item, "workspace": str(output.resolve()), "tools": catalog["checkout"]}
