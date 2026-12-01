"""Read generated help for old packages; new packages carry their own authoring guide."""
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=1)
def _legacy_guides():
    document = json.loads(Path(__file__).with_name("problem-guides.json").read_text())
    if document["schema_version"] != 1:
        raise ValueError("Unsupported problem guide snapshot.")
    return {(p["id"], p["release"], p["snapshot"]): p["authoring"] for p in document["packages"]}


def with_guides(problems):
    """Never apply an old release's author requirements to another package version."""
    guides = _legacy_guides()
    return [dict(p, **({"authoring": guides[key]} if key in guides and "authoring" not in p else {}))
            for p in problems
            for key in [(p.get("id"), p.get("release"), p.get("snapshot"))]]
