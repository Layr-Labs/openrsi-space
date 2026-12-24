"""Pure-leaf schema and structural temporal cutoff checks for closed-API and open-weight models.

Mirrors anomalyco/models.dev (MIT) model metadata field names, Epoch AI flat provenance,
and microsoft/SWE-bench-Live (MIT) / SWE-rebench (MIT) structural temporal decoupling.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime
import re

from openrsi_space.common import OpenRSIError

DEFAULT_DEV_EVAL_CAP = 200
MAX_DEV_EVAL_CAP = 1000

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}", re.ASCII)
_UTC_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", re.ASCII)


def validate_dev_eval_cap(value, label: str = "max_dev_evaluations") -> int:
    """Validate an integer dev-evaluation cap in [0, MAX_DEV_EVAL_CAP]."""
    if type(value) is not int or not (0 <= value <= MAX_DEV_EVAL_CAP):
        raise OpenRSIError(f"{label} must be an integer between 0 and {MAX_DEV_EVAL_CAP}.")
    return value


def _parse_iso_date(value, label: str) -> date:
    if isinstance(value, str) and _DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise OpenRSIError(f"{label} must be a valid YYYY-MM-DD date.")


def _end_of_knowledge(value, label: str) -> date:
    if isinstance(value, str) and _DATE_RE.fullmatch(value):
        return _parse_iso_date(value, label)
    if isinstance(value, str) and _MONTH_RE.fullmatch(value):
        year, month = int(value[:4]), int(value[5:7])
        if 1 <= month <= 12:
            try:
                return date(year, month, calendar.monthrange(year, month)[1])
            except ValueError:
                pass
    raise OpenRSIError(f"{label} must be a valid YYYY-MM or YYYY-MM-DD date.")


def _parse_utc_date(value, label: str) -> date:
    if isinstance(value, str) and _UTC_RE.fullmatch(value):
        try:
            return datetime.fromisoformat(value[:-1]).date()
        except ValueError:
            pass
    raise OpenRSIError(f"{label} must be a valid ISO-8601 UTC timestamp ending in 'Z'.")


def _str(value, label: str, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise OpenRSIError(f"{label} must be a non-empty string.")
    return value.strip()


def validate_model_cutoff_entry(raw: dict) -> dict:
    """Validate and normalize one models.dev-aligned model cutoff fact row."""
    if not isinstance(raw, dict):
        raise OpenRSIError("Model cutoff entry must be a JSON object.")

    model_id = _str(raw.get("id"), "id", required=True)
    provider = _str(raw.get("provider"), f"{model_id}.provider", required=True)
    name = _str(raw.get("name"), f"{model_id}.name")
    family = _str(raw.get("family"), f"{model_id}.family")

    open_weights = raw.get("open_weights")
    if type(open_weights) is not bool:
        raise OpenRSIError(f"{model_id}: open_weights must be a boolean.")
    model_kind = "open_weights" if open_weights else "closed_api"
    if raw.get("model_kind") is not None and raw["model_kind"] != model_kind:
        raise OpenRSIError(f"{model_id}: model_kind must be {model_kind!r} when open_weights={open_weights}.")

    knowledge, release_date, last_updated = raw.get("knowledge"), raw.get("release_date"), raw.get("last_updated")
    knowledge_end = _end_of_knowledge(knowledge, f"{model_id}.knowledge") if knowledge is not None else None
    release_obj = _parse_iso_date(release_date, f"{model_id}.release_date") if release_date is not None else None
    if last_updated is not None:
        _parse_iso_date(last_updated, f"{model_id}.last_updated")

    weights_utc = raw.get("weights_last_commit_utc")
    if weights_utc is not None:
        _parse_utc_date(weights_utc, f"{model_id}.weights_last_commit_utc")
    raw_pinned = raw.get("snapshot_pinned")
    if raw_pinned is not None and type(raw_pinned) is not bool:
        raise OpenRSIError(f"{model_id}: snapshot_pinned must be a boolean.")
    snapshot_pinned = (weights_utc is not None) if raw_pinned is None else raw_pinned

    ptw = raw.get("post_training_window_days")
    if ptw is not None and (type(ptw) is not int or ptw < 0):
        raise OpenRSIError(f"{model_id}: post_training_window_days must be a non-negative integer.")
    if ptw is None and knowledge_end is not None and release_obj is not None:
        ptw = max(0, (release_obj - knowledge_end).days)

    source_url = raw.get("source_url")
    if source_url is not None and (
        not isinstance(source_url, str)
        or not source_url.startswith(("http://", "https://"))
        or any(ch.isspace() for ch in source_url)
        or not source_url.split("://", 1)[1]
    ):
        raise OpenRSIError(f"{model_id}: source_url must be an HTTP(S) URL.")

    return {
        "id": model_id, "provider": provider, "name": name, "family": family,
        "open_weights": open_weights, "knowledge": knowledge, "release_date": release_date,
        "last_updated": last_updated, "model_kind": model_kind, "snapshot_pinned": snapshot_pinned,
        "post_training_window_days": ptw, "weights_last_commit_utc": weights_utc, "source_url": source_url,
    }


def validate_cutoff_registry(raw: dict) -> dict:
    """Validate a top-level models-cutoffs.json document."""
    if (not isinstance(raw, dict) or type(raw.get("schema_version")) is not int
            or raw["schema_version"] != 1 or not isinstance(raw.get("models"), list)):
        raise OpenRSIError("Model cutoff registry must be a JSON object with schema_version 1 and a models list.")
    seen: set[str] = set()
    normalized: list[dict] = []
    for item in raw["models"]:
        entry = validate_model_cutoff_entry(item)
        if entry["id"] in seen:
            raise OpenRSIError(f"Duplicate model id in cutoff registry: {entry['id']}")
        seen.add(entry["id"])
        normalized.append(entry)
    return {"schema_version": 1, "models": normalized}


def check_model_cutoff(entry: dict, cutoff_date: str) -> dict:
    """Evaluate model eligibility against `cutoff_date` via structural temporal decoupling."""
    norm = validate_model_cutoff_entry(entry)
    cutoff = _parse_iso_date(cutoff_date, "cutoff_date")
    reasons: list[str] = []
    warnings: list[str] = []

    def _result(eligible: bool, status: str, freeze_date: str | None, freeze_source: str | None) -> dict:
        return {
            "id": norm["id"], "model_kind": norm["model_kind"], "cutoff_date": cutoff_date,
            "eligible": eligible, "status": status, "freeze_date": freeze_date, "freeze_source": freeze_source,
            "knowledge": norm["knowledge"], "release_date": norm["release_date"],
            "post_training_window_days": norm["post_training_window_days"],
            "snapshot_pinned": norm["snapshot_pinned"], "reasons": reasons, "warnings": warnings,
        }

    if norm["weights_last_commit_utc"] is not None:
        freeze_obj = _parse_utc_date(norm["weights_last_commit_utc"], "weights_last_commit_utc")
        freeze_date = freeze_obj.isoformat()
        if freeze_obj < cutoff:
            return _result(True, "pre_cutoff", freeze_date, "weights_last_commit_utc")
        reasons.append(f"weights_last_commit_utc date {freeze_date} is on or after cutoff {cutoff_date}")
        return _result(False, "post_cutoff", freeze_date, "weights_last_commit_utc")

    if norm["release_date"] is not None:
        release_obj = _parse_iso_date(norm["release_date"], "release_date")
        freeze_date = release_obj.isoformat()
        if not norm["snapshot_pinned"]:
            warnings.append("floating alias (snapshot_pinned=false): record provider model/fingerprint per run")
        if release_obj < cutoff:
            return _result(True, "pre_cutoff", freeze_date, "release_date")
        knowledge_end = _end_of_knowledge(norm["knowledge"], "knowledge") if norm["knowledge"] is not None else None
        if knowledge_end is not None and knowledge_end < cutoff <= release_obj:
            reasons.append(
                f"knowledge ({norm['knowledge']}) precedes cutoff {cutoff_date}, but release_date "
                f"({norm['release_date']}) is on or after cutoff (post-training SFT/RL window of "
                f"{norm['post_training_window_days']} days straddles cutoff; treat as unverified or "
                f"evaluate on a fresh breakthrough dated after {norm['release_date']})"
            )
            return _result(False, "straddling_release", freeze_date, "release_date")
        if knowledge_end is not None:
            reasons.append(
                f"knowledge ({norm['knowledge']}) and release_date ({norm['release_date']}) "
                f"are on or after cutoff {cutoff_date}"
            )
        else:
            reasons.append(f"release_date ({norm['release_date']}) is on or after cutoff {cutoff_date}")
        return _result(False, "post_cutoff", freeze_date, "release_date")

    reasons.append("missing both weights_last_commit_utc and release_date")
    return _result(False, "unknown", None, None)
