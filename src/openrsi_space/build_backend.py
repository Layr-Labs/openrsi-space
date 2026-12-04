"""Include verified canonical problem sources in wheels, sdists and editable installs."""
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from openrsi_space.challenge.repository import SHA, source_digest, sync
from openrsi_space.common import OpenRSIError, safe_relative


def prepare(root=ROOT):
    """Fetch only during a source build; installed clients never need this step."""
    lock = json.loads((root / "src/openrsi_space/problem-sources.json").read_text())
    if not SHA.fullmatch(lock["commit"]):
        raise OpenRSIError("Problem builds require an exact source commit.")
    parent = root / "src/openrsi_space/problem-set"
    parent.mkdir(parents=True, exist_ok=True)
    for problem in lock["problems"]:
        target = parent / safe_relative(problem["destination"])
        if target.is_symlink():
            raise OpenRSIError("Generated problem sources must not be symbolic links.")
        if target.exists():
            if source_digest(target) != problem["sha256"]:
                raise OpenRSIError(
                    f"Generated problem sources changed: {target}. Preserve any edits in "
                    "openrsi-problems, then remove this generated directory and rebuild.")
            continue
        with tempfile.TemporaryDirectory(prefix=".problem-fetch-", dir=parent) as directory:
            scratch = Path(directory)
            snapshot = sync(scratch, repository=lock["repository"], ref=lock["commit"])
            if snapshot["repository"]["commit"] != lock["commit"]:
                raise OpenRSIError("Problem repository returned a different source commit.")
            source = Path(snapshot["checkout"]) / safe_relative(problem["source"])
            if not source.is_dir() or source_digest(source) != problem["sha256"]:
                raise OpenRSIError("Canonical problem sources do not match the pinned checksum.")
            # Copy only the pinned content, never execute code from the repository.
            shutil.copytree(source, scratch / "content")
            (scratch / "content").rename(target)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    prepare()
    return __getattr__("build_wheel")(wheel_directory, config_settings, metadata_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    prepare()
    return __getattr__("build_editable")(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None):
    prepare()
    return __getattr__("build_sdist")(sdist_directory, config_settings)


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(name)
    from setuptools import build_meta
    return getattr(build_meta, name)


if __name__ == "__main__":
    prepare()
