"""Consume Dungeness's public file contract without importing runtime internals."""
from __future__ import annotations

import json
from pathlib import Path

from openrsi_space.common import OpenRSIError


def missing_capabilities(root: Path, *required: str) -> list[str]:
    """Return required capabilities absent from an operator-selected runtime.

    An invalid declaration raises instead of reporting a capability as missing.
    """
    path = root / "runtime-contract.json"
    try:
        raw = path.read_text()
    except FileNotFoundError:
        # Only absence permits compatibility with older pins. An invalid or
        # incomplete declaration must never fall back to source-text detection.
        if path.is_symlink():
            raise OpenRSIError("Invalid Dungeness runtime-contract.json: dangling symlink.")
        from openrsi_space.integrations.dungeness.legacy import supports
        missing = [name for name in required if not supports(root, name)]
    except (OSError, UnicodeError) as error:
        raise OpenRSIError("Cannot read Dungeness runtime-contract.json.") from error
    else:
        try:
            document = json.loads(raw)
        except ValueError as error:
            raise OpenRSIError("Invalid Dungeness runtime-contract.json: expected JSON.") from error
        if (not isinstance(document, dict)
                or type(document.get("schema_version")) is not int
                or document["schema_version"] != 1
                or document.get("runtime") != "dungeness"):
            raise OpenRSIError("Unsupported Dungeness runtime contract; update OpenRSI or repin the runtime.")
        capabilities = document.get("capabilities")
        if (not isinstance(capabilities, list)
                or any(not isinstance(name, str) or not name for name in capabilities)
                or len(set(capabilities)) != len(capabilities)):
            raise OpenRSIError("Invalid Dungeness runtime capabilities.")
        missing = sorted(set(required) - set(capabilities))
    return missing


def require_capabilities(root: Path, *required: str) -> None:
    """Check an operator-selected pinned runtime, never a submitted harness."""
    missing = missing_capabilities(root, *required)
    if missing:
        if "bounded-model-admission-v1" in missing:
            raise OpenRSIError(
                "Dungeness lacks required native capabilities: " + ", ".join(missing) +
                ". Install the matching bounded-admission runtime release and repin it; "
                "the verifier and execution image must be upgraded together. Check "
                "`dungeness capabilities` before retrying. See "
                "https://github.com/Layr-Labs/openrsi-space/blob/main/docs/client-runtime-versions.md."
            )
        from openrsi_space.integrations.dungeness.managed_runtime import REVISION
        raise OpenRSIError(
            "Dungeness lacks required native capabilities: " + ", ".join(missing) +
            ". Install a compatible runtime and repin it. Start with a fresh checkout of this client's tested pin: "
            f"git clone https://github.com/Layr-Labs/dungeness.git ./dungeness-compatible && git -C ./dungeness-compatible checkout --detach {REVISION}. "
            "Check `dungeness capabilities` and `dungeness providers` in that checkout. "
            "Retry with --dungeness pointing to that checkout. "
            "See https://github.com/Layr-Labs/openrsi-space/blob/main/docs/client-runtime-versions.md "
            "for compatible runtime pins."
        )
