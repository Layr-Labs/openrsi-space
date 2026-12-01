"""User-facing Mac commands over Enchantment's versioned Python host API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from openrsi_space.common import OpenRSIError, canonical, read_json


def absolute(value):
    return str(Path(value).expanduser().resolve())


def call(config, operation, params=None):
    entry = Path(config["enchantment"]) / "runner/host.py"
    if not entry.is_file():
        raise OpenRSIError("Select an Enchantment checkout with runner/host.py; no Swift app is required.")
    request = canonical({"version": 1, "operation": operation, "config": config, "params": params or {}})
    if len(request) > 128 * 1024:
        raise OpenRSIError("Mac request exceeds 128 KiB.")
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen([config["python"], "-B", str(entry)], stdin=subprocess.PIPE, stdout=output)
        try:
            process.communicate(request)
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=35)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise OpenRSIError("Cancellation requested. Inspect the saved Mac run before retrying.") from None
        output.seek(0)
        raw = output.read(4 * 1024 * 1024 + 1)
    if not raw or len(raw) > 4 * 1024 * 1024:
        raise OpenRSIError("Enchantment returned no bounded response. Check the checkout and install openrsi-space[mac].")
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError):
        raise OpenRSIError("Enchantment returned an invalid response.") from None
    if process.returncode and not (isinstance(result, dict) and result.get("id")):
        raise OpenRSIError(result.get("error", "Mac operation failed.") if isinstance(result, dict) else "Mac operation failed.")
    return result, process.returncode


def save_config(path, config):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".config-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(config) + b"\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run(args, state):
    directory = state / "mac"
    path = directory / "config.json"
    if args.operation == "configure":
        root = Path(args.enchantment).expanduser().resolve()
        config = {"enchantment": str(root),
                  "python": str(Path(args.python or sys.executable).expanduser().absolute()),
                  "state": str(directory), "source": absolute(args.problem_source),
                  "assets": absolute(args.assets), "pins": str(root / "runner/runtime-pins.json")}
        for filename in (config["source"], config["pins"], str(Path(config["assets"]) / "manifest.json")):
            if not Path(filename).is_file():
                raise OpenRSIError("Missing Mac configuration file: " + filename)
        info, _ = call(config, "info")
        if info.get("version") != 1 or info.get("requires_swift_frontend") is not False:
            raise OpenRSIError("Unsupported Enchantment host API.")
        save_config(path, config)
        print(json.dumps({"configured": True, "configuration": str(path), **info}, indent=2))
        return 0
    if not path.is_file():
        raise OpenRSIError("Run openrsi-space mac configure first.")
    config = read_json(path)
    if args.operation in {"enroll", "use-runner"}:
        script = str(Path(config["enchantment"]) / "scripts/dsmack.py")
        app = absolute(args.app)
        enrollment = absolute(args.out if args.operation == "enroll" else args.enrollment)
        if args.operation == "enroll":
            result = subprocess.run([config["python"], "-B", script, "enroll", "--app", app, "--out", enrollment])
            if result.returncode:
                return result.returncode
        metadata = read_json(Path(enrollment) / "result.json")
        if metadata.get("status") != "enrolled":
            raise OpenRSIError("Enrollment has not succeeded.")
        # The existing helper verifies the actual signature/profile and matching enrollment.
        return subprocess.run([config["python"], "-B", script, "configure", "--assets", config["assets"],
                               "--app", app, "--enrollment", enrollment, "--app-id", metadata["app_id"],
                               "--cdhash", metadata["cdhash_full"]]).returncode
    params = {}
    if args.operation == "pull":
        params = {"problem": args.problem, "release": args.release}
    elif args.operation in {"show", "cancel"}:
        params = {"id": args.id}
    elif args.operation == "run":
        if args.request:
            if args.harness:
                raise OpenRSIError("Choose a harness argument or --request, not both.")
            params = read_json(Path(args.request).expanduser())
            if not isinstance(params, dict):
                raise OpenRSIError("Expected a JSON run specification.")
            selected = ("problem", "release", "provider", "model", "reasoning_effort", "max_tokens",
                        "budget", "max_seconds", "credentials_file", "codex_auth_file",
                        "verifier_url", "verifier_token_file", "vcpus", "memory_mib", "harness_name", "run_name")
            if args.offline or any(getattr(args, key, None) is not None for key in selected):
                raise OpenRSIError("Put run settings in --request or supply command options, not both.")
        else:
            if not args.harness or not args.problem:
                raise OpenRSIError("Supply a harness and --problem, or use --request.")
            params = {"harness": str(Path(args.harness).expanduser().absolute()), "problem": args.problem,
                      "release": args.release or "v1", "offline": args.offline,
                      "model": {"provider": args.provider or ("openai-chatgpt" if args.codex_auth_file else "openai"),
                                "name": args.model or "gpt-6-astra",
                                "reasoning_effort": args.reasoning_effort or "high"}}
            for name in ("harness_name", "run_name"):
                if getattr(args, name) is not None:
                    params[name] = getattr(args, name)
            for arg, field in (("max_tokens", "max_tokens"), ("max_seconds", "max_elapsed_ms")):
                value = getattr(args, arg)
                if value is not None:
                    params[field] = value * (1000 if arg == "max_seconds" else 1)
            if args.budget is not None:
                value = args.budget * 1000000
                if not value.is_finite() or value != value.to_integral_value() or value <= 0:
                    raise OpenRSIError("Budget must be positive with at most six decimal places.")
                params["max_cost_microusd"] = int(value)
            for field in ("credentials_file", "codex_auth_file"):
                if getattr(args, field):
                    params[field] = absolute(getattr(args, field))
            if (args.verifier_url is None) != (args.verifier_token_file is None):
                raise OpenRSIError("Supply both --verifier-url and --verifier-token-file.")
            if args.verifier_url:
                params["attestation"] = {"endpoint": args.verifier_url, "token_file": absolute(args.verifier_token_file)}
            if (args.vcpus is None) != (args.memory_mib is None):
                raise OpenRSIError("Supply both --vcpus and --memory-mib.")
            if args.vcpus is not None:
                params["resources"] = {"vcpus": args.vcpus, "memory_mib": args.memory_mib}
    if args.operation == "run" and any(k in params for k in ("harness_name", "run_name")):
        info, _ = call(config, "info")
        if "run-names-v1" not in info.get("features", []):
            raise OpenRSIError("Update the configured Enchantment checkout for saved harness/run names; no run started.")
    result, status = call(config, args.operation, params)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    # A retained score with unconfirmed remote acceptance is still reported as such.
    if args.operation == "run" and params.get("attestation") and not result.get("official"):
        return 1
    return status
