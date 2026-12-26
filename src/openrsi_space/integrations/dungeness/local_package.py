"""Local openrsi-problem-v1 package runs delegated strictly to `dungeness run-package`."""
from __future__ import annotations

from contextlib import nullcontext, redirect_stdout
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from openrsi_space.challenge.preparation import merge_runtime_resources, validate_runtime_override, write_yaml
from openrsi_space.common import OpenRSIError, canonical, now, read_json, write_json
from openrsi_space.contracts.accounting import evaluation_models, pricing_schedule
from openrsi_space.contracts.harness import IMAGE_RE as IMAGE_ID_RE, SOURCE_EXCLUDES, validate_execution
from openrsi_space.contracts.model_cutoffs import DEFAULT_DEV_EVAL_CAP, validate_dev_eval_cap
from openrsi_space.harnesses import executable
from openrsi_space.integrations.dungeness import diagnostics, local as legacy_local, managed_runtime
from openrsi_space.integrations.dungeness.runtime_contract import require_capabilities
from openrsi_space.job_control import check_cancelled
from openrsi_space.source_snapshot import capture, digest_captured_files

PACKAGE_RUNNER_CAPABILITY = "package-runner-v1"
PACKAGE_INTERACTIVE_CAPABILITY = "package-interactive-eval-v1"
SYSTEM_OVERHEAD_MIB = 2048
DEFAULT_INTERACTIVE_SUBMISSIONS_LIMIT = DEFAULT_DEV_EVAL_CAP

_GATEWAY_IGNORED = {".git", ".venv", "__pycache__", ".DS_Store"}
_ARCH_ALIASES = {"arm64": "arm64", "aarch64": "arm64", "linux/arm64": "arm64",
                 "amd64": "amd64", "x86_64": "amd64", "linux/amd64": "amd64"}
_DEFAULT_MODEL_ACCESS = {
    "mode": "offline", "primary_model": None, "allowed_models": [],
    "max_parallel_requests": 4, "model_request_timeout_seconds": None,
    "provider_env": None, "credentials_file": None, "codex_auth_file": None,
    "access_selection": None, "pricing_file": None, "openrouter_inference_only": False, "model_https_proxy": None,
}


def require_package_capabilities(dungeness_root: Path, *, interactive: bool = False) -> None:
    """Fail closed unless Dungeness's runtime-contract.json declares required capabilities."""
    root = Path(dungeness_root).expanduser().resolve()
    contract = root / "runtime-contract.json"
    if contract.is_symlink() or not contract.is_file():
        raise OpenRSIError(f"Dungeness checkout at {root} is missing runtime-contract.json; "
                           f"package runs require {PACKAGE_RUNNER_CAPABILITY} with no fallback.")
    caps = (PACKAGE_RUNNER_CAPABILITY, PACKAGE_INTERACTIVE_CAPABILITY) if interactive else (PACKAGE_RUNNER_CAPABILITY,)
    require_capabilities(root, *caps)


def resolve_tools_root(problem_dir: Path, explicit: Path | str | None = None) -> Path:
    """Locate an openrsi-problems checkout providing script/problem.py and publisher tools."""
    valid = lambda r: all((r / "script" / f).is_file() for f in ("problem.py", "problem_check.py", "check_contract.py"))
    if explicit is not None:
        root = Path(explicit).expanduser().resolve()
        if not valid(root):
            raise OpenRSIError(f"Invalid --openrsi-problems path {root}: missing script/problem*.py.")
        return root
    resolved = Path(problem_dir).expanduser().resolve()
    candidates = [resolved, *resolved.parents, *([Path(e).expanduser().resolve()] if (e := os.environ.get("OPENRSI_PROBLEMS")) else [])]
    if found := next((c for c in candidates if valid(c)), None):
        return found
    raise OpenRSIError("Could not locate openrsi-problems tools; pass --openrsi-problems PATH (or set OPENRSI_PROBLEMS).")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def compute_tools_sha256(tools_root: Path) -> str:
    """Compute deterministic tools_sha256 matching openrsi-problems/script/problem_delivery.py."""
    root = Path(tools_root).expanduser().resolve()
    publish_py = root / "tools/problem-publisher/publisher/publish.py"
    if not (root / "script/problem.py").is_file() or not publish_py.is_file():
        raise OpenRSIError(f"Incomplete openrsi-problems checkout at {root}.")
    paths = [*sorted((root / "script").glob("*.py")), *sorted((root / "tools/problem-publisher/shared").glob("*.py")), publish_py]
    return hashlib.sha256(canonical({p.relative_to(root).as_posix(): _file_sha256(p) for p in paths})).hexdigest()


def load_problem_tools(tools_root: Path) -> dict[str, object]:
    """Load openrsi-problems authoring/contract modules from tools_root."""
    root = Path(tools_root).expanduser().resolve()
    script_dir = str(root / "script")
    prefix = f"_openrsi_pkg_tools_{hashlib.sha256(str(root).encode()).hexdigest()[:12]}_"
    inserted = script_dir not in sys.path
    if inserted:
        sys.path.insert(0, script_dir)
    try:
        modules: dict[str, object] = {}
        for name in ("check_contract", "problem", "problem_delivery", "problem_check", "local_execution"):
            path = root / "script" / f"{name}.py"
            if not path.is_file():
                raise OpenRSIError(f"Missing {path.relative_to(root)} in openrsi-problems checkout {root}.")
            spec = importlib.util.spec_from_file_location(prefix + name, path)
            if spec is None or spec.loader is None:
                raise OpenRSIError(f"Could not load {path}.")
            module = importlib.util.module_from_spec(spec)
            if name != "problem":
                sys.modules[name] = module
            spec.loader.exec_module(module)
            modules[name] = module
        return modules
    finally:
        if inserted and script_dir in sys.path:
            sys.path.remove(script_dir)


def compute_source_sha256(problem_dir: Path, tools_root: Path, *, author=None) -> str:
    """Compute deterministic source_sha256 matching openrsi-problems/script/problem.py."""
    author = author or load_problem_tools(tools_root)["problem"]
    try:
        return author.digest(author.source_files(Path(problem_dir).resolve()))
    except Exception as error:
        raise OpenRSIError(f"Cannot capture problem source at {problem_dir}: {error}") from error


def load_problem_metadata(problem_dir: Path, tools_root: Path) -> tuple[dict, dict, str, str, dict[str, object]]:
    """Load definition.json, parsed environment.json, source_sha256, and tools_sha256."""
    problem_path = Path(problem_dir).expanduser().resolve()
    if not problem_path.is_dir() or not (problem_path / "definition.json").is_file():
        raise OpenRSIError(f"Problem directory must contain definition.json: {problem_path}")
    tools = load_problem_tools(tools_root)
    author, check_contract = tools["problem"], tools["check_contract"]
    try:
        return (author.json_read(problem_path / "definition.json"), check_contract.environment(problem_path, author),
                compute_source_sha256(problem_path, tools_root, author=author), compute_tools_sha256(tools_root), tools)
    except OpenRSIError:
        raise
    except Exception as error:
        raise OpenRSIError(f"Invalid problem package at {problem_path}: {error}") from error


def resolve_package_limits(
    env: dict, *, runtime_override: dict | None = None, run_limits: dict | None = None,
) -> dict:
    """Resolve declared problem limits and optional runtime overrides verbatim (no clamping)."""
    if runtime_override is not None:
        runtime_override = validate_runtime_override(runtime_override)
    if run_limits is not None and not isinstance(run_limits, dict):
        raise OpenRSIError("run_limits must be an object.")
    limits, protected = env["limits"], env.get("protected_stages") or {}
    h = limits["harness"]
    workspace: dict[str, int] = {
        "cpus": h["cpus"], "memory_mib": h["memory_mib"], "storage_mib": 10240,
        **{k: h[k] for k in ("pids", "tmp_mib") if k in h},
    }
    merged = merge_runtime_resources(env.get("runtime"), runtime_override) or {}
    if isinstance(merged.get("workspace"), dict):
        workspace.update(merged["workspace"])
    if protected:
        slot_mem = limits["scorer"]["memory_mib"] + max(s["limits"]["memory_mib"] for s in protected.values())
        slot_cpus = limits["scorer"]["cpus"] + max(s["limits"]["cpus"] for s in protected.values())
    else:
        slot_mem = max(limits["candidate"]["memory_mib"], limits["scorer"]["memory_mib"])
        slot_cpus = max(limits["candidate"]["cpus"], limits["scorer"]["cpus"])
    eval_cfg = merged.get("evaluation") if isinstance(merged.get("evaluation"), dict) else {}
    eval_timeout = limits["candidate"]["timeout_seconds"] + limits["scorer"]["timeout_seconds"]
    env_run_limits = env.get("run_limits") if isinstance(env.get("run_limits"), dict) else {}
    raw_dev_cap = (
        run_limits["max_dev_evaluations"]
        if isinstance(run_limits, dict) and run_limits.get("max_dev_evaluations") is not None
        else env_run_limits.get("max_dev_evaluations")
    )
    submissions_limit = (
        validate_dev_eval_cap(raw_dev_cap, "run_limits.max_dev_evaluations")
        if raw_dev_cap is not None
        else DEFAULT_INTERACTIVE_SUBMISSIONS_LIMIT
    )
    return {
        "resources": {"workspace": workspace, "evaluator_slot": {"cpus": slot_cpus, "memory_mib": slot_mem}, "system_overhead_mib": SYSTEM_OVERHEAD_MIB},
        "final_evaluation_timeout_seconds": eval_timeout,
        "interactive_timeout_seconds": eval_timeout,
        "interactive_submissions_limit": submissions_limit,
        "max_parallel_evaluations": eval_cfg.get("max_parallel_evaluations", 1),
        "max_parallel_model_requests": eval_cfg.get("max_parallel_model_requests", 4),
    }


def _normalize_arch(raw: str) -> str:
    if arch := _ARCH_ALIASES.get(raw.strip().lower()):
        return arch
    raise OpenRSIError(f"Unsupported architecture: {raw!r}")


def resolve_target_architecture(env: dict, *, daemon_arch: str | None = None) -> str:
    """Resolve target architecture against the problem's declared architecture(s)."""
    declared = env["requirements"]["architecture"]
    if isinstance(declared, str):
        return _normalize_arch(declared)
    if not isinstance(declared, list) or not declared:
        raise OpenRSIError("Problem environment.json must declare a valid architecture.")
    if override := os.environ.get("DOCKER_DEFAULT_PLATFORM", "").strip():
        chosen = _normalize_arch(override)
        if chosen not in declared:
            raise OpenRSIError(f"DOCKER_DEFAULT_PLATFORM={override!r} not in declared architectures: {declared}.")
        return chosen
    if daemon_arch is None:
        try:
            daemon_arch = _normalize_arch(executable.docker_output(["info", "--format", "{{.Architecture}}"], timeout=15))
        except OpenRSIError:
            daemon_arch = None
    return daemon_arch if daemon_arch in declared else _normalize_arch(declared[0])


def _inspect_image_id(reference: str) -> str | None:
    try:
        image_id = executable.docker_output(["image", "inspect", reference, "--format", "{{.Id}}"], timeout=15)
    except OpenRSIError:
        return None
    return image_id if IMAGE_ID_RE.fullmatch(image_id) else None


def _require_image_id(reference: str, label: str) -> str:
    if image_id := _inspect_image_id(reference):
        return image_id
    raise OpenRSIError(f"{label} {reference!r} was not found in Docker or has an invalid ID.")


def _is_valid_linux_image(image_id: str, architecture: str) -> bool:
    info = json.loads(executable.docker_output(["image", "inspect", image_id], timeout=15))[0]
    return info.get("Os") == "linux" and info.get("Architecture") == architecture and not info.get("Config", {}).get("Volumes")


def gateway_context_sha256(dungeness_root: Path) -> str:
    """Compute a deterministic content SHA-256 of <dungeness>/services/gateway."""
    gateway_dir = Path(dungeness_root).expanduser().resolve() / "services/gateway"
    if not (gateway_dir / "Dockerfile").is_file():
        raise OpenRSIError(f"Missing gateway Dockerfile at {gateway_dir / 'Dockerfile'}.")
    entries: dict[str, str] = {}
    for directory, dirs, names in os.walk(gateway_dir, followlinks=False):
        parent = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in _GATEWAY_IGNORED)
        if any((parent / d).is_symlink() for d in dirs):
            raise OpenRSIError(f"Symlink directory not allowed in gateway context: {parent}")
        for name in sorted(n for n in names if n not in _GATEWAY_IGNORED):
            path = parent / name
            if path.is_symlink() or not path.is_file():
                raise OpenRSIError(f"Non-regular file not allowed in gateway context: {path}")
            entries[path.relative_to(gateway_dir).as_posix()] = _file_sha256(path)
    return hashlib.sha256(canonical(entries)).hexdigest()


def ensure_gateway_image(dungeness_root: Path, *, override: str | None = None, architecture: str | None = None) -> str:
    """Resolve --gateway-image override or auto-build and cache by content SHA-256."""
    if override is not None:
        return _require_image_id(override, "Gateway image override")
    root = Path(dungeness_root).expanduser().resolve()
    tag = f"openrsi-gateway-cache:{f'{architecture}-' if architecture else ''}{gateway_context_sha256(root)[:16]}"
    if cached := _inspect_image_id(tag):
        return cached
    print(f"Building cached Dungeness gateway image ({tag})…", file=sys.stderr, flush=True)
    cmd = ["build", "--tag", tag, *(["--platform", f"linux/{architecture}"] if architecture else []), str(root / "services/gateway")]
    executable.docker_output(cmd, timeout=600)
    return _require_image_id(tag, "Built gateway image")


def ensure_evaluator_image(
    problem_dir: Path, tools_root: Path, *, architecture: str,
    source_sha256: str | None = None, override: str | None = None,
    cache_dir: Path | None = None, tools: dict[str, object] | None = None,
) -> str:
    """Reuse an explicit/cached evaluator image or build it cleanly preserving local/dependency-cache."""
    if override is not None:
        return _require_image_id(override, "Evaluator image override")
    problem_path, tools_path = Path(problem_dir).expanduser().resolve(), Path(tools_root).expanduser().resolve()
    loaded = tools or load_problem_tools(tools_path)
    author, check_contract = loaded["problem"], loaded["check_contract"]
    problem_check, local_execution = loaded["problem_check"], loaded["local_execution"]
    src_hash = source_sha256 or compute_source_sha256(problem_path, tools_path, author=author)
    tag = f"openrsi-evaluator-cache:{architecture}-{src_hash[:16]}"
    if cached := _inspect_image_id(tag):
        return cached

    dep_cache = Path(cache_dir).resolve() if cache_dir else (tools_path / "local/dependency-cache")
    print(f"Building problem evaluator image ({tag})…", file=sys.stderr, flush=True)
    engine = None
    try:
        with tempfile.TemporaryDirectory(prefix="openrsi-eval-build-") as temporary:
            snapshot, build_out = Path(temporary) / "source", Path(temporary) / "build-out"
            build_out.mkdir()
            with redirect_stdout(sys.stderr):
                _, checks_spec, identity = local_execution.registered_source(author, problem_path, snapshot, src_hash)
                if identity != src_hash:
                    raise OpenRSIError("Problem source changed while building the evaluator image.")
                env = check_contract.environment(snapshot, author)
                env["requirements"]["architecture"] = architecture
                engine = problem_check.DockerChecks(author, env, build_out)
                evaluator_id = local_execution.build(author, engine, snapshot, checks_spec, cache=dep_cache, reference=False)["evaluator"]
            if not isinstance(evaluator_id, str) or not IMAGE_ID_RE.fullmatch(evaluator_id):
                raise OpenRSIError("Evaluator build did not return an immutable image digest.")
            executable.docker_output(["tag", evaluator_id, tag], timeout=30)
            return evaluator_id
    except OpenRSIError:
        raise
    except Exception as error:
        raise OpenRSIError(f"Failed to build evaluator image for {problem_path}: {error}") from error
    finally:
        if engine is not None:
            try: engine.close()
            except Exception: pass


def capture_harness_package(harness_dir: Path) -> tuple[dict, dict[str, bytes]]:
    """Capture an openrsi-exec-v1 harness safely (full schema_version: 1 or minimal stock/reference)."""
    folder = Path(harness_dir).expanduser().resolve()
    files = capture(folder, exclude=SOURCE_EXCLUDES, harness=True)
    raw_manifest = files.get("harness.json")
    if raw_manifest is None:
        raise OpenRSIError(f"Harness directory must contain harness.json: {folder}")
    try:
        document = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise OpenRSIError(f"Invalid harness.json in {folder}: {error}") from None
    if not isinstance(document, dict) or document.get("kind") != "harness":
        raise OpenRSIError("Harness path must contain a valid harness.json package.")
    if "schema_version" in document and (type(document["schema_version"]) is not int or document["schema_version"] != 1):
        raise OpenRSIError("Unsupported harness.json schema_version; expected 1.")
    execution = document.get("execution")
    validate_execution(execution)
    if execution["dockerfile"] not in files:
        raise OpenRSIError(f"Harness build recipe {execution['dockerfile']!r} is missing from {folder}.")
    harness_id = document.get("id") if isinstance(document.get("id"), str) and document["id"].strip() else folder.name
    return {"kind": "harness", "id": harness_id, "version": digest_captured_files(files, exclude=SOURCE_EXCLUDES),
            "document": document, "files": sorted(files)}, files


def _write_captured_files(files: dict[str, bytes], target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for rel, raw in files.items():
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        dest.chmod(0o644)
    for item in target.rglob("*"):
        if item.is_dir():
            item.chmod(0o755)


def build_harness_image(
    harness_dir: Path, *, architecture: str, timeout: int = 1200,
    captured: tuple[dict, dict[str, bytes]] | None = None,
) -> tuple[str, list[str], dict]:
    """Build or reuse a content-addressed Linux image for an openrsi-exec-v1 harness."""
    snapshot, files = captured if captured is not None else capture_harness_package(harness_dir)
    execution = snapshot["document"]["execution"]
    entrypoint = list(execution["entrypoint"])
    tag = f"openrsi-package-harness-cache:{architecture}-{snapshot['version'][:16]}"
    if (cached := _inspect_image_id(tag)) and _is_valid_linux_image(cached, architecture):
        return cached, entrypoint, snapshot

    print(f"Building harness image ({tag})…", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(prefix="openrsi-harness-build-") as temporary:
        context = Path(temporary)
        _write_captured_files(files, context)
        executable.docker_output([
            "build", "--platform", f"linux/{architecture}", "--network", "default",
            "--label", f"openrsi.source={snapshot['version']}", "--tag", tag,
            "--file", str(context / execution["dockerfile"]), str(context),
        ], timeout=timeout)
    image_id = _require_image_id(tag, "Built harness image")
    if not _is_valid_linux_image(image_id, architecture):
        raise OpenRSIError(f"Harness image must be Linux {architecture} without VOLUME declarations.")
    return image_id, entrypoint, snapshot


def build_package_spec(
    *, run_id: str, problem_dir: Path, tools_root: Path, source_sha256: str, tools_sha256: str,
    evaluator_image: str, gateway_image: str | None, architecture: str,
    harness_dir: Path, harness_image: str, harness_entrypoint: list[str] | None,
    env: dict, output_dir: Path, max_seconds: int, max_model_credits: int | float,
    max_model_tokens: int | None = None, interactive_evaluation: bool = False,
    interactive_submissions_limit: int | None = None, run_limits: dict | None = None,
    runtime_override: dict | None = None, model_access: dict | None = None,
    final_scorer_env: dict[str, str] | None = None,
) -> dict:
    """Build the frozen `dungeness run-package` v1 spec JSON without rewriting limits."""
    resolved = resolve_package_limits(env, runtime_override=runtime_override, run_limits=run_limits)
    submissions_limit = (
        validate_dev_eval_cap(interactive_submissions_limit, "run_limits.max_dev_evaluations")
        if interactive_submissions_limit is not None
        else resolved["interactive_submissions_limit"]
    )
    access_block = {**_DEFAULT_MODEL_ACCESS, "max_parallel_requests": resolved["max_parallel_model_requests"], **(model_access or {})}
    access_block["allowed_models"] = list(access_block["allowed_models"] or [])
    access_block["openrouter_inference_only"] = bool(access_block["openrouter_inference_only"])
    needs_gateway = access_block["mode"] == "live" or bool(interactive_evaluation)
    if needs_gateway and (not isinstance(gateway_image, str) or not IMAGE_ID_RE.fullmatch(gateway_image)):
        raise OpenRSIError("gateway_image (sha256 digest) is required for live or interactive package runs.")
    return {
        "schema_version": 1, "run_id": run_id,
        "package": {
            "source": str(Path(problem_dir).resolve()), "tools": str(Path(tools_root).resolve()),
            "source_sha256": source_sha256, "tools_sha256": tools_sha256,
            "evaluator_image": evaluator_image, "gateway_image": gateway_image if needs_gateway else None,
            "architecture": architecture,
        },
        "harness": {
            "source_dir": str(Path(harness_dir).resolve()), "image": harness_image,
            "entrypoint": list(harness_entrypoint) if harness_entrypoint is not None else None,
        },
        "resources": resolved["resources"],
        "limits": {
            "max_seconds": max_seconds, "max_model_credits": max_model_credits,
            "max_model_tokens": max_model_tokens,
            "final_evaluation_timeout_seconds": resolved["final_evaluation_timeout_seconds"],
        },
        "interactive_evaluation": {
            "enabled": bool(interactive_evaluation), "mode": "score",
            "max_parallel": resolved["max_parallel_evaluations"], "max_waiters": 16,
            "submissions_limit": submissions_limit, "timeout_seconds": resolved["interactive_timeout_seconds"],
            "max_source_bytes": 32 * 1024 * 1024,
        },
        "model_access": access_block, "final_scorer_env": dict(final_scorer_env or {}),
        "output": str(Path(output_dir).resolve()),
    }


def execute_run_package(
    dungeness_root: Path, spec_path: Path, *,
    output_dir: Path | None = None, validate_only: bool = False, capture_output: bool = False,
) -> tuple[int, str, str]:
    """Invoke `dungeness run-package <spec.json>` as the sole container execution plane."""
    root = Path(dungeness_root).expanduser().resolve()
    command = [sys.executable, str(root / "dungeness"), "run-package", str(Path(spec_path).resolve()),
               *(["--validate-only"] if validate_only else [])]
    capture_io = validate_only or capture_output
    env_keys = ("PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_DEFAULT_PLATFORM", "TERM")
    check_cancelled()
    process = subprocess.Popen(
        command, cwd=root, env={k: os.environ[k] for k in env_keys if k in os.environ},
        stdout=subprocess.PIPE if capture_io else None, stderr=subprocess.PIPE if capture_io else None,
        text=capture_io, start_new_session=True,
    )
    try:
        next_progress = time.monotonic() + 15
        while True:
            check_cancelled()
            try:
                if capture_io:
                    stdout, stderr = process.communicate(timeout=0.25)
                    return process.returncode, stdout, stderr
                return process.wait(timeout=0.25), "", ""
            except subprocess.TimeoutExpired:
                if capture_io or output_dir is None or time.monotonic() < next_progress:
                    continue
                next_progress = time.monotonic() + 15
                summary_path = Path(output_dir) / "usage/summary.json"
                usage = diagnostics.document(summary_path).get("usage", {})
                count, spend = usage.get("model_requests", 0), usage.get("model_cost_usd", usage.get("normalized_usd"))
                legacy_local._print_runtime_output(
                    f"Local package run: {count if type(count) is int else 0} model requests; "
                    f"usage USD equivalent: {spend if type(spend) in (int, float) else 'pending'}. Live accounting: {summary_path}",
                    sys.stderr,
                )
    except BaseException:
        if process.poll() is None:
            legacy_local._stop_runtime(process)
        raise


def valid_usage_dict(usage: object) -> dict | None:
    if not isinstance(usage, dict):
        return None
    costs = [usage[k] for k in ("normalized_usd", "model_usd", "budget_usd") if usage.get(k) is not None]
    if not costs or any(type(v) not in (int, float) or not 0 <= v < math.inf for v in costs):
        return None
    if "model_requests" in usage and (type(usage["model_requests"]) is not int or usage["model_requests"] < 0):
        return None
    return usage


def read_package_outputs(output_dir: Path) -> dict:
    """Read fixed output files emitted by `dungeness run-package`."""
    out = Path(output_dir)
    result_doc, record_doc = diagnostics.document(out / "result.json"), diagnostics.document(out / "record.json")
    summary_doc, harness_doc = diagnostics.document(out / "usage/summary.json"), diagnostics.document(out / "harness.json")
    evaluation = result_doc.get("evaluation") if isinstance(result_doc.get("evaluation"), dict) else None
    final_verification: dict = {"status": "not_retained"}
    if evaluation is not None:
        ev_status, score, rpath = evaluation.get("status"), evaluation.get("score"), str(out / "result.json")
        if ev_status == "evaluated" and type(score) in (int, float) and math.isfinite(score) and score >= 0:
            final_verification = {"status": "valid", "score": score, "path": rpath,
                                  **({"metrics": evaluation["metrics"]} if isinstance(evaluation.get("metrics"), dict) else {})}
        elif ev_status == "invalid":
            final_verification = {"status": "invalid", "path": rpath,
                                  **({"reason": evaluation["reason"]} if isinstance(evaluation.get("reason"), str) else {})}
        else:
            final_verification = {"status": "unknown", "path": rpath}
    record_data = record_doc.get("data") if isinstance(record_doc.get("data"), dict) else {}
    record_eval = record_data.get("evaluation") if isinstance(record_data.get("evaluation"), dict) else {}
    summary_eval = summary_doc.get("evaluation") if isinstance(summary_doc.get("evaluation"), dict) else None
    eval_fallback = (
        {"evaluation": {"submissions_used": record_eval.get("interactive_submissions_used"),
                        "best_score": record_eval.get("interactive_best_score")}}
        if not summary_eval and record_eval else {}
    )
    return {
        "result": result_doc, "evaluation": evaluation, "final_verification": final_verification,
        "record": record_doc, "record_status": record_data.get("status"),
        "usage": valid_usage_dict(summary_doc.get("usage") or record_data.get("usage")),
        "harness": harness_doc, "candidate_evaluations": diagnostics.candidate_summary(eval_fallback, summary_doc),
        "runtime": result_doc.get("runtime") if isinstance(result_doc.get("runtime"), dict) else None,
        "verification_gaps": result_doc.get("verification_gaps") if isinstance(result_doc.get("verification_gaps"), list) else [],
    }


def _resolve_cli_evaluation(args, harness_path: Path, env: dict):
    model_or_cred = ("provider", "model", "reasoning_effort", "budget",
                     "codex_auth_file", "grok_auth_file", "provider_token_env", "provider_access_file")
    offline = bool(getattr(args, "offline", False)) or (
        not any(getattr(args, name, None) is not None for name in model_or_cred)
        and not (harness_path / "evaluation.json").is_file()
    )
    if offline:
        max_seconds = args.max_seconds if getattr(args, "max_seconds", None) is not None else env["limits"]["harness"]["timeout_seconds"]
        max_credits: int | float = args.budget if getattr(args, "budget", None) is not None else 0
        summary = {"model": {"provider": "none", "name": "none"}, "max_model_credits": max_credits,
                   "limits": {"max_seconds": max_seconds, "max_model_tokens": None}}
        return True, None, [], summary, max_seconds, max_credits, None
    from openrsi_space.client.configuration import evaluation_config
    from openrsi_space.credentials import require_active_models

    overrides = {k: getattr(args, k) for k in ("provider", "model", "reasoning_effort", "budget", "max_tokens", "max_seconds")
                 if getattr(args, k, None) is not None}
    if getattr(args, "no_token_limit", False):
        overrides["max_tokens"] = None
    evaluation = evaluation_config(harness_path / "evaluation.json", overrides, check_pricing=False)
    models = evaluation_models(evaluation)
    require_active_models(models)
    legacy_local.validate_credential_locations(args)
    return False, evaluation, models, evaluation, evaluation["limits"]["max_seconds"], evaluation["max_model_credits"], evaluation["limits"].get("max_model_tokens")


def run_cli(args, state: Path) -> int:
    """Execute `openrsi-space local run --problem-dir PATH ...` via `dungeness run-package`."""
    harness_path, problem_dir = Path(args.package).expanduser().resolve(), Path(args.problem_dir).expanduser().resolve()
    interactive, prepare_only = bool(getattr(args, "interactive_evaluation", False)), bool(getattr(args, "prepare_only", False))
    if state.resolve().is_relative_to(harness_path) and state.resolve().relative_to(harness_path).parts[:1] not in ((".openrsi",), (".catalyst",)):
        raise OpenRSIError("Keep --state outside the harness source directory.")

    tools_root = resolve_tools_root(problem_dir, getattr(args, "openrsi_problems", None))
    definition, env, src_hash, tls_hash, tools = load_problem_metadata(problem_dir, tools_root)
    offline, evaluation, models, eval_summary, max_seconds, max_credits, max_tokens = _resolve_cli_evaluation(args, harness_path, env)
    track_id = getattr(args, "track", None)
    if track_id is not None:
        from openrsi_space.client.evaluations import validate_track_id
        validate_track_id(track_id)

    local_only = bool(getattr(args, "local_only", False))
    track_file = getattr(args, "track_file", None)
    runtime_file = getattr(args, "runtime_file", None)
    if track_file is not None and runtime_file is not None:
        raise OpenRSIError("Use either --track-file or --runtime-file, not both.")
    if track_id is not None and track_file is None and (offline or local_only):
        raise OpenRSIError(
            "--track requires hosted catalog verification; pass --track-file for --offline or --local-only runs."
        )

    local_run_limits: dict | None = None
    verified_track_id: str | None = None
    if track_file is not None:
        track_settings = legacy_local.load_track_document(
            Path(track_file), {"id": definition["id"], "release": definition["release"]}, evaluation=evaluation,
        )
        if track_id is not None and "id" in track_settings and track_settings["id"] is not None:
            file_track_id = track_settings["id"]
            if not isinstance(file_track_id, str) or not file_track_id.strip():
                raise OpenRSIError("Track file id must be a non-empty string.")
            if file_track_id != track_id:
                raise OpenRSIError(f"--track {track_id!r} does not match track file id {file_track_id!r}.")
            verified_track_id = track_id
        runtime_override = track_settings["runtime"]
        local_run_limits = track_settings["run_limits"]
    else:
        runtime_override = legacy_local.resolve_local_runtime_override(
            {"id": definition["id"], "release": definition["release"]}, evaluation, runtime_file=runtime_file,
        )

    max_dev_evaluations: int | None = None
    if isinstance(local_run_limits, dict) and "max_dev_evaluations" in local_run_limits:
        max_dev_evaluations = local_run_limits["max_dev_evaluations"]

    pricing = None
    if not offline:
        pricing = read_json(Path(args.pricing)) if getattr(args, "pricing", None) else pricing_schedule()
        run_funded_preflight = not local_only and (
            not prepare_only or (track_id is not None and track_file is None)
        )
        if run_funded_preflight:
            from openrsi_space.client import model_preflight
            _, _, hosted_track = model_preflight.check_funded_package(
                definition["id"],
                release=definition["release"],
                source_sha256=src_hash,
                tools_sha256=tls_hash,
                track_id=track_id,
                evaluation=evaluation,
            )
            if track_id is not None:
                verified_track_id = track_id
            hosted_cap = model_preflight.track_max_dev_evaluations(hosted_track)
            if hosted_cap is not None:
                if max_dev_evaluations is None:
                    max_dev_evaluations = hosted_cap
                elif max_dev_evaluations > hosted_cap:
                    raise OpenRSIError(
                        f"Track {track_id} permits at most {hosted_cap} dev evaluations "
                        f"(requested {max_dev_evaluations})."
                    )
            if not prepare_only:
                model_preflight.check(models, pricing)

    dungeness_root = managed_runtime.resolve(getattr(args, "dungeness", None))
    require_package_capabilities(dungeness_root, interactive=interactive)
    dungeness_commit = managed_runtime.checkout_revision(dungeness_root)

    access = None
    if not prepare_only and not offline:
        if not shutil.which("docker"):
            raise OpenRSIError("Install Docker before starting a local package run.")
        access = legacy_local.credential_input(args, {m["provider"] for m in models})
        print(f"LOCAL MODEL ACCESS: This local package run uses YOUR model account on this machine, "
              f"with a {max_credits:g} normalized-credit cap. No credentials are sent to OpenRSI or Yukon.",
              file=sys.stderr, flush=True)

    try:
        architecture = resolve_target_architecture(env)
        captured_harness = capture_harness_package(harness_path)
        harness_image, harness_entrypoint, harness_snapshot = build_harness_image(
            harness_path, architecture=architecture, captured=captured_harness,
        )
        evaluator_image = ensure_evaluator_image(
            problem_dir, tools_root, architecture=architecture, source_sha256=src_hash,
            override=getattr(args, "evaluator_image", None), tools=tools,
        )
        gateway_image = (ensure_gateway_image(dungeness_root, override=getattr(args, "gateway_image", None), architecture=architecture)
                         if (not offline or interactive) else None)

        run_id = "local-" + uuid.uuid4().hex[:16]
        folder, output_dir = state / "local" / run_id, state / "local" / run_id / "output"
        folder.mkdir(parents=True)
        _write_captured_files(captured_harness[1], folder / "inputs/harness")

        pricing_file = None
        if not offline:
            pricing_file = folder / "pricing.yaml"
            write_yaml(pricing_file, {"schema_version": 1, "type": "policy", "namespace": "system/dungeness",
                                      "id": "model-pricing", "entries": pricing["entries"]})

        model_access = None if offline else {
            "mode": "live",
            "primary_model": {"provider": models[0]["provider"], "name": models[0]["name"],
                              "reasoning_effort": models[0].get("reasoning_effort") or "none"},
            "allowed_models": [[m["provider"], m["name"]] for m in models],
            "pricing_file": str(pricing_file) if pricing_file else None,
            "openrouter_inference_only": any(m["provider"] == "openrouter" for m in models) and os.environ.get("TESTBED_OPENROUTER_INFERENCE_ONLY") == "1",
        }
        spec = build_package_spec(
            run_id=run_id, problem_dir=problem_dir, tools_root=tools_root,
            source_sha256=src_hash, tools_sha256=tls_hash, evaluator_image=evaluator_image,
            gateway_image=gateway_image, architecture=architecture, harness_dir=folder / "inputs/harness",
            harness_image=harness_image, harness_entrypoint=harness_entrypoint, env=env, output_dir=output_dir,
            max_seconds=max_seconds, max_model_credits=max_credits, max_model_tokens=max_tokens,
            interactive_evaluation=interactive, interactive_submissions_limit=max_dev_evaluations,
            runtime_override=runtime_override, model_access=model_access,
        )
        for key in ("provider_env", "credentials_file", "codex_auth_file"):
            spec["model_access"][key] = None
        spec_path, run_json_path = folder / "spec.json", folder / "run.json"
        write_json(spec_path, spec)

        metadata: dict = {
            "id": run_id, "status": "prepared", "created_at": now(),
            "evidence": "local-development", "official": False, "local_evidence_eligible": False,
            "runner": "dungeness-run-package", "dungeness_commit": dungeness_commit,
            "problem": {"id": definition["id"], "version": src_hash},
            "problem_identity": {"release": definition["release"], "source_sha256": src_hash, "tools_sha256": tls_hash},
            "harness": {"id": harness_snapshot["id"], "version": harness_snapshot["version"],
                        **({"title": harness_snapshot["document"]["title"]} if isinstance(harness_snapshot["document"].get("title"), str) else {})},
            "evaluation": eval_summary, "interactive_evaluation": interactive,
            "spec_path": str(spec_path), "record_path": str(output_dir / "record.json"),
            "result_path": str(output_dir / "result.json"), "output": str(output_dir), "artifacts": str(folder),
            **({"track_id": verified_track_id} if verified_track_id is not None else {}),
            **({"runtime_override": runtime_override} if runtime_override is not None else {}),
        }
        write_json(run_json_path, metadata)

        if prepare_only:
            code, stdout, stderr = execute_run_package(dungeness_root, spec_path, validate_only=True, capture_output=True)
            if code != 0:
                detail = (stderr or stdout).strip()
                raise OpenRSIError(f"Dungeness spec validation failed (exit {code})" + (f": {detail}" if detail else "."))
            print(json.dumps(metadata, indent=2))
            return 0

        metadata["status"] = "running"
        write_json(run_json_path, {**metadata, "pid": os.getpid()})
        try:
            try:
                cred_ctx = legacy_local.temporary_environment(access) if access is not None else nullcontext(None)
                with legacy_local._trap_stop_signals(), cred_ctx as staged:
                    if staged is not None:
                        env_file, staged_env = staged
                        runtime_access = {**spec["model_access"], "provider_env": str(env_file),
                                          **({"codex_auth_file": staged_env["DUNGENESS_CODEX_AUTH_FILE"]} if "DUNGENESS_CODEX_AUTH_FILE" in staged_env else {})}
                        runtime_spec_path = env_file.parent / f"spec-{run_id}.json"
                        write_json(runtime_spec_path, {**spec, "model_access": runtime_access})
                        runtime_spec_path.chmod(0o600)
                    else:
                        runtime_spec_path = spec_path
                    code, _, _ = execute_run_package(dungeness_root, runtime_spec_path, output_dir=output_dir)
                metadata.update(status="completed" if code == 0 else "failed", exit_code=code, runtime_exit_code=code)
            except KeyboardInterrupt as error:
                code = error.code if isinstance(error, legacy_local._RunInterrupted) else 130
                metadata.update(status="cancelled", exit_code=code)

            outputs = read_package_outputs(output_dir)
            if not offline and outputs["record_status"] == "completed":
                from openrsi_space.client.local_check import check_recorded_calls
                try:
                    check_recorded_calls(output_dir / "record.json", outputs["record"]["data"], models)
                except (OSError, ValueError, KeyError, TypeError, OpenRSIError):
                    pass  # Keep the run and its diagnostics even when exchanges are incomplete.
                else:
                    metadata["local_evidence_eligible"] = True
            metadata.update(
                finished_at=now(), final_verification=outputs["final_verification"],
                candidate_evaluations=outputs["candidate_evaluations"],
                **({"usage": outputs["usage"]} if outputs["usage"] is not None else
                   ({"usage": {"model_usd": 0, "normalized_usd": 0, "model_requests": 0}} if offline else {})),
                **({"runtime_record_status": outputs["record_status"]} if outputs["record_status"] is not None else {}),
                **({"agent_exit_code": outputs["harness"].get("exit_code")} if outputs["harness"] else {}),
                **({"harness_timed_out": True} if outputs["harness"].get("timed_out") else {}),
            )
            if code == 0 and outputs["record_status"] not in (None, "completed"):
                metadata.update(status="failed", exit_code=1)
                code = 1
        except BaseException:
            metadata["status"] = "failed"
            metadata.setdefault("finished_at", now())
            raise
        finally:
            write_json(run_json_path, metadata)

        legacy_local._print_runtime_output(json.dumps(metadata, indent=2), sys.stdout)
        return code
    finally:
        if access is not None:
            access.clear()
