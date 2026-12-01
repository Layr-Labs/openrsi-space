"""Resolve the publisher's evaluator on classic and containerd Docker stores."""
import hashlib
import json
import re
import tarfile

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
REFERENCE_TYPE = "vnd.docker.reference.type"
REFERENCE_DIGEST = "vnd.docker.reference.digest"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
BLOB = re.compile(r"blobs/sha256/[0-9a-f]{64}\Z")
MAX_METADATA_FILE = 1024 * 1024
MAX_METADATA_TOTAL = 16 * MAX_METADATA_FILE


def metadata_members(archive):
    files, seen = {}, set()
    size = 0
    with tarfile.open(archive, "r|gz") as bundle:
        for member in bundle:
            name = member.name
            if name != "index.json" and not BLOB.fullmatch(name):
                continue
            if name in seen:
                raise ValueError("Duplicate OCI archive member.")
            seen.add(name)
            if not member.isfile() or member.issparse() or not 0 < member.size <= MAX_METADATA_FILE:
                continue
            with bundle.extractfile(member) as stream:
                data = stream.read()
            if not data.lstrip().startswith(b"{"):
                continue
            size += len(data)
            if size > MAX_METADATA_TOTAL:
                raise ValueError("OCI archive metadata exceeds the limit.")
            files[name] = data
    return files


def unique_keys(pairs):
    if len({key.lower() for key, _ in pairs}) != len(pairs):
        raise ValueError("Duplicate OCI metadata key.")
    return dict(pairs)


def metadata(files, media_type, descriptor=None):
    if descriptor is None:
        raw = files["index.json"]
    else:
        digest = descriptor["digest"]
        if descriptor["mediaType"] != media_type or not DIGEST.fullmatch(digest):
            raise ValueError("Unexpected OCI descriptor.")
        raw = files["blobs/sha256/" + digest.removeprefix("sha256:")]
        if (type(descriptor["size"]) is not int or descriptor["size"] != len(raw)
                or digest != "sha256:" + hashlib.sha256(raw).hexdigest()):
            raise ValueError("OCI metadata differs from its descriptor.")
    value = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(value, dict) or (media_type != OCI_CONFIG and (
            type(value.get("schemaVersion")) is not int or value["schemaVersion"] != 2
            or value.get("mediaType") != media_type)):
        raise ValueError("Unsupported OCI metadata.")
    return value


def loaded_image_id(archive, signed_config):
    try:
        files = metadata_members(archive)
        root, = metadata(files, OCI_INDEX)["manifests"]
        if root["mediaType"] == OCI_MANIFEST:
            runnable = root
            extras = []
        else:
            entries = metadata(files, OCI_INDEX, root)["manifests"]
            runnable, = (entry for entry in entries if entry["platform"]["os"] == "linux"
                         and entry["platform"]["architecture"] == "arm64")
            extras = [entry for entry in entries if entry is not runnable]
        if {REFERENCE_TYPE, REFERENCE_DIGEST} & runnable.get("annotations", {}).keys():
            raise ValueError("The evaluator must be runnable.")
        config = metadata(files, OCI_MANIFEST, runnable)["config"]
        for entry in extras:
            platform, annotations = entry["platform"], entry["annotations"]
            if (platform["os"] != "unknown" or platform["architecture"] != "unknown"
                    or annotations[REFERENCE_TYPE] != "attestation-manifest"
                    or annotations[REFERENCE_DIGEST] != runnable["digest"]):
                raise ValueError("Unexpected evaluator platform.")
            metadata(files, OCI_MANIFEST, entry)
        config_id = config["digest"]
        if config_id == signed_config:
            metadata(files, OCI_CONFIG, config)
    except (AttributeError, EOFError, KeyError, OSError, RecursionError, TypeError,
            ValueError, tarfile.TarError) as error:
        raise ValueError("The published evaluator has an invalid Docker image index.") from error
    if config_id != signed_config:
        raise ValueError("Evaluator image differs from the signed problem.")
    return root["digest"]


def load_evaluator(author, delivery, archive, signed_config):
    if delivery.exported_image_id(archive) != signed_config:
        raise ValueError("Evaluator image differs from the signed problem.")
    author.docker("load", "-i", str(archive), timeout=600)
    image_id = signed_config
    try:
        inspected = author.docker("image", "inspect", image_id)
    except author.CheckError:
        # Docker's containerd store can address the loaded index instead of the signed config.
        image_id = loaded_image_id(archive, signed_config)
        inspected = author.docker("image", "inspect", image_id)
    image, = json.loads(inspected)
    config = image.get("Config")
    if (image_id != signed_config and image.get("Id") != image_id
            or image.get("Os") != "linux" or image.get("Architecture") != "arm64"
            or not isinstance(config, dict) or config.get("Volumes")):
        raise ValueError("Publisher evaluator has an unsupported Docker configuration.")
    return image_id
