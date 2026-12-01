"""Read package declarations from pinned Git trees."""

import base64
import binascii
import hashlib
import io
import json
import math
import os
import re

from runtime import CheckError, require


DIGEST_FIELDS = {
    "snapshot": "snapshot",
    "problem_sha256": "snapshot",
    "package_sha256": "archive",
    "archive_sha256": "archive",
    "package_archive_sha256": "archive",
}
TEST_PATHS = {"test", "tests", "__tests__", "testdata", "fixtures", "__fixtures__"}


def parse_json(data, source):
    def finite(value):
        number = float(value)
        require(math.isfinite(number), f"Non-finite number in {source}.")
        return number

    try:
        return json.loads(data, parse_float=finite, parse_constant=finite)
    except (ValueError, RecursionError) as error:
        raise CheckError(f"Invalid JSON in {source}: {error}") from None


def field(document, name, expected, source):
    value = document.get(name) if isinstance(document, dict) else None
    types = expected if isinstance(expected, tuple) else (expected,)
    require(type(value) in types, f"{source} has an invalid {name} field.")
    return value


def signed_document(envelope, source):
    encoded = field(envelope, "document", str, source)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise CheckError(f"Invalid signed package document in {source}: {error}") from None
    document = parse_json(raw, source)
    require(isinstance(document, dict), f"Signed package document in {source} must be an object.")
    return document, hashlib.sha256(raw).hexdigest()


def package_id(document):
    identity = next((document[k] for k in ("id", "slug", "task_id", "problem_id")
                     if isinstance(document.get(k), str)), None)
    release = document.get("release") or document.get("problem_release")
    # The verifier's approval record pairs top-level digests with this explicit task field.
    profile = document.get("run_profile")
    if not identity and isinstance(profile, dict) and isinstance(profile.get("inputs"), dict):
        identity = profile["inputs"].get("task_id")
    if isinstance(identity, str) and isinstance(release, str):
        return identity.replace("-", ".") + "/" + release
    return None


def objects(value, location=()):
    if isinstance(value, dict):
        yield location, value
        for key, child in value.items():
            yield from objects(child, (*location, key))
    elif isinstance(value, list):
        for number, child in enumerate(value):
            yield from objects(child, (*location, str(number)))


def package_envelope(value, path):
    if "signature" not in value or not isinstance(value.get("document"), str):
        return None
    try:
        payload, snapshot = signed_document(value, path)
    except CheckError:
        return None
    return (payload, snapshot) if payload.get("interface") == "openrsi-problem-v1" else None


def scan(document, package_keys, path):
    declarations, digests = [], {}
    attributed = set()
    pending = [objects(document)]
    while pending:
        for location, value in pending.pop():
            identity = package_id(value)
            if identity in package_keys:
                for key, meaning in DIGEST_FIELDS.items():
                    if key in value:
                        declarations.append((identity, meaning, value[key], path))
                        attributed.add((*location, key))
                archive = value.get("archive")
                if isinstance(archive, dict) and "sha256" in archive:
                    declarations.append((identity, "archive", archive["sha256"], path))
                    attributed.add((*location, "archive", "sha256"))

            envelope = package_envelope(value, path)
            if envelope:
                payload, snapshot = envelope
                package = package_id(payload)
                if package in package_keys:
                    declarations.append((package, "snapshot", snapshot, path))
                pending.append(objects(payload, (*location, "document (decoded)")))
            for key, item in value.items():
                if (key.lower().endswith(("sha256", "snapshot", "digest"))
                        and isinstance(item, str) and re.fullmatch(r"[0-9a-fA-F]{64}", item)):
                    digests[(*location, key)] = item
    unattributed = [{"file": path, "field": "/".join(location), "digest": digest}
                    for location, digest in digests.items() if location not in attributed]
    return declarations, unattributed


def json_blobs(git_bytes, repo, ref):
    tree = git_bytes(repo, "ls-tree", "-rz", ref)
    paths = {}
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        _, kind, sha = header.split()
        path = os.fsdecode(name)
        if (kind != b"blob" or not path.endswith(".json") or TEST_PATHS.intersection(path.lower().split("/"))
                or path.lower().endswith((".test.json", ".spec.json"))):
            continue
        paths.setdefault(sha, []).append(path)
    if not paths:
        return
    data = git_bytes(repo, "cat-file", "--batch", data=b"\n".join(paths) + b"\n")
    with io.BytesIO(data) as stream:
        for sha, names in paths.items():
            fields = stream.readline().split()
            require(len(fields) == 3 and fields[:2] == [sha, b"blob"], f"Could not read {names[0]} at {ref}.")
            size = int(fields[2])
            blob = stream.read(size)
            require(len(blob) == size and stream.read(1) == b"\n", f"Truncated Git blob for {names[0]} at {ref}.")
            for name in names:
                yield name, blob


def consumer_declarations(git_bytes, repo, ref, package_keys):
    declarations, unattributed, skipped = [], [], []
    for path, blob in json_blobs(git_bytes, repo, ref):
        try:
            document = parse_json(blob, path)
            found, other = scan(document, package_keys, path)
        except (CheckError, RecursionError):
            skipped.append(path)
            continue
        declarations.extend(found)
        unattributed.extend(other)
    return declarations, unattributed, skipped
