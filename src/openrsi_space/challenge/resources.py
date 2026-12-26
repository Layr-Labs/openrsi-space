"""Format-neutral catalogs for immutable, operator-supplied task resources."""
import hashlib
import re

from openrsi_space.common import OpenRSIError, canonical

NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
MEDIA_TYPE = r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*"
INTERNAL_PROVENANCE_KEYS = frozenset({
    "provenance",
    "selection_provenance",
    "curated_at",
    "curator",
    "curation_notes",
    "source_collection",
    "required_paper",
    "previous_collection",
    "previous_catalog_sha256",
    "origin",
})


def _strip_provenance_value(value):
    if isinstance(value, dict):
        return {
            key: _strip_provenance_value(item)
            for key, item in value.items()
            if key not in INTERNAL_PROVENANCE_KEYS
        }
    if isinstance(value, list):
        return [_strip_provenance_value(item) for item in value]
    return value


def strip_internal_provenance(document: dict) -> dict:
    """Recursively remove operator-internal provenance fields before publishing task-visible JSON."""
    return _strip_provenance_value(document)


def write_resource_catalog(destination, library, resources, slug, release):
    """Validate local bytes and publish a catalog; this performs no downloads."""
    if (not isinstance(slug, str) or not re.fullmatch(NAME, slug)
            or not isinstance(release, str) or not re.fullmatch(NAME, release)):
        raise OpenRSIError("Invalid problem slug or release tag.")
    prefix = f"/{slug}/{release}"
    entries, attachments, ids, names = [], [], set(), set()
    for resource in resources:
        identity, name = resource.get("id", ""), resource.get("filename", "")
        if (not isinstance(identity, str) or not re.fullmatch(NAME, identity) or identity in ids
                or not isinstance(name, str) or not re.fullmatch(NAME, name) or name in names
                or name in {"resources.json", "description.json", "knowledge-base.json"}
                or not isinstance(resource.get("kind"), str) or not resource["kind"]
                or not isinstance(resource.get("title"), str) or not resource["title"]
                or not isinstance(resource.get("media_type"), str)
                or not re.fullmatch(MEDIA_TYPE, resource["media_type"])):
            raise OpenRSIError("Invalid or duplicate knowledge-base resource.")
        path = destination / name
        if (destination.is_symlink() or path.is_symlink() or not path.is_file()
                or type(resource.get("bytes")) is not int or not 0 < resource["bytes"] <= 32 * 1024 * 1024
                or path.stat().st_size != resource["bytes"]):
            raise OpenRSIError("Missing or changed knowledge-base resource.")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != resource.get("sha256"):
                raise OpenRSIError("Knowledge-base resource digest mismatch.")
        paths = [f"{prefix}/resources/{identity}", f"/{slug}/resources/{identity}"]
        public_resource = strip_internal_provenance(resource)
        entries.append({**public_resource, "url": "http://gateway:8080" + paths[0]})
        attachments.append({"name": name, "resource_id": identity, "paths": paths,
                            **{key: resource[key] for key in ("bytes", "sha256", "media_type")}})
        ids.add(identity)
        names.add(name)
    metadata = {
        key: value for key, value in strip_internal_provenance(library).items()
        if key not in {"papers", "resources", "count"}
    }
    raw = canonical({**metadata, "schema_version": 1, "id": library["id"], "title": library.get("title", library["id"]),
                     "release": release, "count": len(entries), "resources": entries})
    (destination / "resources.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    attachments.append({"name": "resources.json", "bytes": len(raw), "sha256": digest,
                        "media_type": "application/json",
                        "paths": [prefix + "/knowledge-base", f"/{slug}/knowledge-base"]})
    return {"id": library["id"], "count": len(entries), "sha256": digest,
            "url": "http://gateway:8080" + prefix + "/knowledge-base"}, attachments
