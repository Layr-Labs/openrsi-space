#!/usr/bin/env python3
"""Build a manager download with its signed, compatible VM release included.

Only committed source is packaged. Runtime bytes are checked against the signed
manifest shipped in that exact source revision. No app, enrollment or user data
is included.
"""
import argparse
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/local-dashboard"))
from runtime_updates import fetch_component, release_components, release_from


PREFIX = "openrsi-space-dev"
MANIFEST = "tools/local-dashboard/runtime-releases/dev.json"


def build_bundle(repository, output, cache):
    repository, output, cache = Path(repository), Path(output), Path(cache)
    if output.exists():
        raise ValueError("Choose a new output filename; an existing bundle will not be replaced.")
    source = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], cwd=repository)
    with tarfile.open(fileobj=io.BytesIO(source)) as archive:
        raw = archive.extractfile(MANIFEST).read()
        release = release_from(raw)
    cache = cache / release["id"]
    cache.mkdir(parents=True, exist_ok=True)
    components = [fetch_component(release[key], cache) for key in release_components(release)]
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclude ignored/untracked workspaces and secrets by using git archive,
    # never a recursive archive of the checkout.
    with tempfile.TemporaryDirectory(prefix="manager-bundle-", dir=output.parent) as temporary:
        staged = Path(temporary) / "bundle.tar.gz"
        with tarfile.open(staged, "w:gz") as bundle, tarfile.open(fileobj=io.BytesIO(source)) as archive:
            for member in archive:
                data = archive.extractfile(member) if member.isfile() else None
                member.name = PREFIX + "/" + member.name
                bundle.addfile(member, data)
                if data:
                    data.close()
            for path in components:
                bundle.add(path, arcname=f"{PREFIX}/bundled-runtime/{path.name}", recursive=False)
            info = tarfile.TarInfo(f"{PREFIX}/bundled-runtime/mac-runtime-release.json")
            info.size, info.mode = len(raw), 0o644
            bundle.addfile(info, io.BytesIO(raw))
        # Exclusive creation, including if another packager finished meanwhile.
        os.link(staged, output)
    return release["id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=ROOT / "local-data/bundle-cache")
    args = parser.parse_args()
    try:
        release = build_bundle(ROOT, args.output.resolve(), args.cache.resolve())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + "\n")
    print(f"Manager + {release}: {args.output.resolve()}")


if __name__ == "__main__":
    main()
