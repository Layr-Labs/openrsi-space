"""Local draft experiments: Docker execution and a separate Dungeness model gateway.

No Mac app, VM, enrollment, platform login or remote submission is involved.
The problem tools capture the registered source and perform trusted evaluation.
"""
import argparse
from concurrent.futures import CancelledError
from contextlib import nullcontext
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid

import jobs
from model_choices import MODEL_CHOICES

GATEWAY_REVISION = "62dc79047ff61f2d9d199c2b31864b9e226557f4"
# The pinned local gateway prices these Anthropic identities. Do not offer
# unpriced future entries from the shared attested-run model picker.
LOCAL_MODEL_CHOICES = [m for m in MODEL_CHOICES if m["family"] != "Anthropic"
                       or m["name"] in ("claude-opus-5-5", "claude-opus-5")]
ROUTES = {"openai-chatgpt": "chatgpt", "openai": "openai",
          "claude-subscription": "claude-subscription", "anthropic": "anthropic"}
KEYS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
        "claude-subscription": "CLAUDE_ACCESS_TOKEN"}


def build_harness(engine, folder, recipe):
    """User-selected harness dependencies can download during the build only."""
    recipe_path = (folder / recipe).resolve(strict=True)
    if not recipe_path.is_relative_to(folder.resolve()):
        raise ValueError("Harness Dockerfile must be inside the harness folder.")
    tag = "openrsi-local-" + uuid.uuid4().hex
    engine.tags.append(tag)
    status, _ = engine.command("harness-build", [
        "docker", "build", "--platform", "linux/arm64", "--network", "default",
        "--tag", tag, "--file", str(recipe_path), str(folder)], 3600)
    if status:
        raise ValueError("Harness image build failed. Open the run log for details.")
    image = json.loads(engine.author.docker("image", "inspect", tag))[0]
    if (image.get("Os") != "linux" or image.get("Architecture") != "arm64"
            or image.get("Config", {}).get("Volumes")):
        raise ValueError("Harness image must be Linux ARM64 without VOLUME declarations.")
    return image["Id"]


def access_options(profiles):
    """Only advertise existing local credentials; return no secret contents or file paths."""
    result = [{"id": "none", "label": "None", "provider": "none"}]
    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"
    if codex.is_file():
        result.append({"id": "codex", "label": "ChatGPT · local Codex login", "provider": "openai-chatgpt"})
    if sys.platform == "darwin":
        # Do not probe Keychain from a dashboard poll. Read only when a run selects it.
        result.append({"id": "claude", "label": "Claude · local Claude Code login",
                       "provider": "claude-subscription"})
    for path in sorted(Path(profiles).glob("*.json")):
        if not re.fullmatch(r"[\w.-]+", path.stem) or path.stem in ("none", "codex", "claude"):
            continue
        try:
            if path.stat().st_size > 128 * 1024:
                continue
            profile = json.loads(path.read_text())
            provider = profile.get("model", {}).get("provider")
            location = profile.get("codex_auth_file") or profile.get("credentials_file")
            if provider in ROUTES and isinstance(location, str) and Path(location).expanduser().is_file():
                result.append({"id": path.stem, "label": path.stem, "provider": provider})
        except (OSError, ValueError, AttributeError):
            continue
    return result


def settings(body, profiles):
    """Validate public launch settings; do not open credential files in the server."""
    access = body.get("access", "none")
    model = body.get("model", {})
    if not isinstance(access, str) or not isinstance(model, dict):
        raise ValueError("Choose model access and a model.")
    result = {}
    if access == "none":
        if model:
            raise ValueError("Choose model access before selecting a model.")
        result["model"] = {"provider": "none", "name": "none", "reasoning_effort": "none"}
    else:
        if access == "codex":
            profile = {"model": {"provider": "openai-chatgpt"}, "codex_auth_file":
                       str(Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json")}
        elif access == "claude" and sys.platform == "darwin":
            profile = {"model": {"provider": "claude-subscription"}, "credential_source": "claude-keychain"}
        else:
            if not re.fullmatch(r"[\w.-]+", access) or access in (".", ".."):
                raise ValueError("Unknown model access profile.")
            try:
                profile = json.loads((Path(profiles) / (access + ".json")).read_text())
            except (OSError, ValueError):
                raise ValueError("The selected model access profile is unavailable.") from None
        provider = profile.get("model", {}).get("provider")
        if provider not in ROUTES:
            raise ValueError("Choose OpenAI or Anthropic model access.")
        choice = next((c for c in LOCAL_MODEL_CHOICES if c["name"] == model.get("name")), None)
        family = "OpenAI" if provider in ("openai", "openai-chatgpt") else "Anthropic"
        if (not choice or choice["family"] != family
                or model.get("reasoning_effort") not in choice["efforts"]
                or set(model) != {"name", "reasoning_effort"}):
            raise ValueError("Choose a supported model and reasoning effort for this access profile.")
        result["model"] = {"provider": provider, **model}
        field = "codex_auth_file" if profile.get("codex_auth_file") else "credentials_file"
        if profile.get("credential_source") == "claude-keychain":
            result["credential_source"] = "claude-keychain"
        else:
            path = profile.get(field)
            if not isinstance(path, str) or not Path(path).expanduser().is_absolute():
                raise ValueError("The model access profile needs a local credential file.")
            result[field] = str(Path(path).expanduser())
    for name, default, minimum in (("max_elapsed_ms", 1200000, 1000), ("max_cost_microusd", 2000000, 0)):
        value = body.get(name, default)
        if type(value) is not int or not minimum <= value <= 9007199254740991:
            raise ValueError("Supply a positive time limit and a nonnegative dollar cap.")
        result[name] = value
    if access != "none" and result["max_cost_microusd"] == 0:
        raise ValueError("Model access requires a dollar cap greater than zero.")
    return result


def credential_document(config):
    """Export only the chosen access credential, never refresh tokens or other providers."""
    path = config.get("codex_auth_file") or config.get("credentials_file")
    try:
        provider = config["model"]["provider"]
        if config.get("credential_source") == "claude-keychain" and provider == "claude-subscription":
            from datetime import datetime, timezone
            raw = subprocess.run(["security", "find-generic-password", "-s",
                os.environ.get("CLAUDE_KEYCHAIN_ITEM", "Claude Code-credentials"), "-w"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True).stdout
            oauth = json.loads(raw)["claudeAiOauth"]
            document = {"CLAUDE_ACCESS_TOKEN": oauth["accessToken"],
                        "CLAUDE_ACCESS_TOKEN_EXPIRES_AT": datetime.fromtimestamp(
                            oauth["expiresAt"] / 1000, timezone.utc).isoformat()}
        else:
            if not path or Path(path).stat().st_size > 128 * 1024:
                raise ValueError
            document = json.loads(Path(path).read_text())
        if provider == "openai-chatgpt":
            tokens = document["tokens"]
            selected = {key: tokens[key] for key in ("access_token", "account_id")}
            if any(not isinstance(v, str) or not v for v in selected.values()):
                raise ValueError
            return {"tokens": selected}
        key = KEYS[provider]
        value = document.get(key) or document.get("TESTBED_" + key)
        if not isinstance(value, str) or not value:
            raise ValueError
        selected = {key: value}
        if provider == "claude-subscription":
            from datetime import datetime, timezone
            expiry_key = key + "_EXPIRES_AT"
            expiry = document.get(expiry_key) or document.get("TESTBED_" + expiry_key)
            if datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                raise ValueError
            selected[expiry_key] = expiry
        return selected
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        raise ValueError("Model login is missing, expired or invalid. Renew the selected local login and retry.") from None


def gateway_environment(config, run_id):
    model = config["model"]
    result = {
        "TESTBED_RUN_ID": run_id, "TESTBED_USAGE_DIR": "/usage",
        "MAX_MODEL_USD": str(config["max_cost_microusd"] / 1000000),
        "MAX_MODEL_TOKENS": "", "MAX_MODEL_REQUESTS": "1000000",
        "MAX_SEARCHES": "0", "MAX_FETCHES": "0", "TESTBED_CAPTURE_PROMPTS": "",
        "DUNGENESS_ALLOWED_MODELS": json.dumps([[model["provider"], model["name"]]]),
        "DUNGENESS_REQUIRE_MODEL_ALLOWLIST": "1", "DUNGENESS_BOUNDED_REQUESTS": "1",
        "DUNGENESS_MAX_PARALLEL_REQUESTS": "2",
        "DUNGENESS_REQUEST_RESERVATION_USD": "0.1",
        "DUNGENESS_MODEL_REQUEST_TIMEOUT_SECONDS": str(min(3600, math.ceil(config["max_elapsed_ms"] / 1000))),
    }
    key = "DUNGENESS_CHATGPT_AUTH_FILE" if model["provider"] == "openai-chatgpt" else "DUNGENESS_CREDENTIALS_FILE"
    result[key] = "/run/model-access.json"
    return result


def initial_usage(model):
    if model["provider"] == "none":
        return {"model_usd": 0, "normalized_usd": 0, "model_requests": 0}
    return None


def gateway_usage(path):
    try:
        summary = jobs.read(path)
    except RecursionError:
        return None
    usage = summary.get("usage") if isinstance(summary, dict) else None
    if not isinstance(usage, dict):
        return None
    costs = [usage[key] for key in ("normalized_usd", "model_usd", "budget_usd") if usage.get(key) is not None]
    if not costs or any(type(value) not in (int, float) or not 0 <= value < math.inf for value in costs):
        return None
    if "model_requests" in usage and (type(usage["model_requests"]) is not int or usage["model_requests"] < 0):
        return None
    return usage


class LocalHarness:
    def __init__(self, author, config, output):
        self.author, self.config, self.output = author, config, output
        self.metadata = {"model": config["model"], "usage": initial_usage(config["model"]), "limits": {
            k: config[k] for k in ("max_elapsed_ms", "max_cost_microusd")},
            "qualification": "Local Docker development run; not attested or submitted."}

    def __call__(self, engine, folder, definition, reference, stage):
        # FrozenEngine delegates to DockerChecks; the evaluator continues using that
        # engine with --network none and its own independent stage limits.
        docker_engine = engine.run.__self__
        author, config = self.author, self.config
        model = config["model"]
        harness = folder / reference["path"]
        execution = author.json_read(harness / "harness.json")["execution"]
        image = engine.build(harness, execution["dockerfile"])
        workspace = author.writable(stage / "workspace")
        if (folder / "content/workspace").exists():
            author.copy_files(author.source_files(folder / "content/workspace"), workspace)
            for path in workspace.rglob("*"):
                path.chmod(0o777 if path.is_dir() else 0o666)
        candidate_path = definition["evaluator"]["candidate_path"]
        gateway_url = (f"http://gateway:8080/model/{ROUTES[model['provider']]}/v1"
                       if model["provider"] != "none" else None)
        task = stage / "task.json"
        author.write_json(task, {
            "problem": {"id": definition["id"], "release": definition["release"], "files": "/problem"},
            "workspace": "/workspace/repo", "candidate_paths": [candidate_path],
            "gateway": gateway_url, "model": model["name"], "reasoning_effort": model["reasoning_effort"],
            "evaluation": {"interactive": False, "command": None},
            "budget": {"max_tokens": None, **self.metadata["limits"]}})
        limit = {**docker_engine.env["limits"]["harness"],
                 "timeout_seconds": math.ceil(config["max_elapsed_ms"] / 1000)}
        names, network, started = [], None, None
        access = (tempfile.TemporaryDirectory(prefix="openrsi-model-access-",
                                              dir=os.environ.get("OPENRSI_DASH_ACCESS_DIR"))
                  if gateway_url else nullcontext())
        usage = stage / "gateway-usage"
        with access as temporary:
            try:
                if gateway_url:
                    # Validate credentials before fetching/building the gateway.
                    document = credential_document(config)
                    from openrsi_space.integrations.dungeness.managed_runtime import resolve
                    root = resolve(os.environ.get("OPENRSI_LOCAL_DUNGENESS"), revision=GATEWAY_REVISION)
                    tag = "openrsi-draft-gateway:" + GATEWAY_REVISION[:12]
                    print("Preparing the local model gateway…", flush=True)
                    author.docker("build", "--tag", tag, str(root / "services/gateway"), timeout=600)
                    network = "openrsi-draft-" + uuid.uuid4().hex
                    author.docker("network", "create", "--internal", network)
                    secret = Path(temporary) / "model-access.json"
                    with open(secret, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
                        json.dump(document, stream)
                    del document
                    usage.mkdir(mode=0o700)
                    gateway = docker_engine.create(tag, ["python", "/app/gateway.py"],
                        [(secret, "/run/model-access.json", False), (usage, "/usage", True)],
                        "/app", {"memory_mib": 512, "cpus": 1, "pids": 128},
                        gateway_environment(config, network), user=f"{os.getuid()}:{os.getgid()}", network="bridge")
                    names.append(gateway)
                    author.docker("network", "connect", "--alias", "gateway", network, gateway)
                    author.docker("start", gateway)
                    health = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=1)"
                    deadline = time.monotonic() + 30
                    while True:
                        status, _ = author.run_command(["docker", "exec", gateway, "python", "-c", health], timeout=5)
                        if not status:
                            break
                        if time.monotonic() >= deadline:
                            raise ValueError("The local model gateway did not start. Check Docker and the local gateway build.")
                        time.sleep(0.25)
                values = {"OPENRSI_TASK": "/run/task.json", "OPENRSI_WORKSPACE": "/workspace/repo",
                          "CANDIDATE_PATH": "/workspace/repo/" + candidate_path,
                          "DUNGENESS_AGENT_TIMEOUT_SEC": str(limit["timeout_seconds"]),
                          "DUNGENESS_AGENT_DEADLINE_EPOCH": str(time.time() + limit["timeout_seconds"])}
                if gateway_url:
                    values.update(OPENAI_BASE_URL=gateway_url, OPENAI_API_KEY="testbed",
                                  ANTHROPIC_BASE_URL=gateway_url.removesuffix("/v1"), ANTHROPIC_API_KEY="testbed",
                                  TESTBED_GATEWAY_URL="http://gateway:8080")
                container = docker_engine.create(image, execution["entrypoint"],
                    [(workspace, "/workspace/repo", True), (task, "/run/task.json", False),
                     (folder / "content/problem", "/problem", False)], "/workspace/repo", limit, values,
                    network=network or "none")
                names.append(container)
                print("Running the harness locally…", flush=True)
                started = time.monotonic()
                try:
                    status, log = docker_engine.command("harness", ["docker", "start", "-a", container],
                                                        limit["timeout_seconds"])
                except author.CheckError as error:
                    if not str(error).startswith("Timed out"):
                        raise
                    status, log = 124, "Harness time limit reached."
                # Stop before reading candidate files, even after timeout or Docker attachment failure.
                author.docker("stop", "--time", "1", container)
                state = json.loads(author.docker("inspect", "--format", "{{json .State}}", container))
                self.metadata.update(harness_exit_code=state.get("ExitCode", status),
                                     elapsed_ms=round((time.monotonic() - started) * 1000))
                if status:
                    self.metadata["harness_warning"] = f"Harness stopped with exit code {status}; evaluating its saved candidate."
            finally:
                cleanup_errors = []
                for name in reversed(names):
                    try:
                        author.docker("rm", "-f", name)
                    except (OSError, ValueError, subprocess.SubprocessError, CancelledError):
                        cleanup_errors.append(name)
                if network:
                    try:
                        author.docker("network", "rm", network)
                    except (OSError, ValueError, subprocess.SubprocessError, CancelledError):
                        cleanup_errors.append(network)
                if gateway_url:
                    self.metadata["usage"] = gateway_usage(usage / "summary.json")
                if cleanup_errors:
                    raise ValueError("Docker cleanup failed; remove these local run resources: " + ", ".join(cleanup_errors))
        author.source_files(workspace)
        recovery = workspace / ".openrsi"
        if recovery.is_dir():
            author.copy_files(author.source_files(recovery), self.output / "harness-recovery")
        candidate = workspace / candidate_path
        return candidate, image, log


def main():
    parser = argparse.ArgumentParser()
    for name in ("tools", "problem", "output", "settings"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--source-sha256")
    parser.add_argument("--harness", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    sys.path.insert(0, str(args.tools / "script"))
    spec = importlib.util.spec_from_file_location("problem_author", args.tools / "script/problem.py")
    author = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(author)
    import draft_run
    config = json.loads(args.settings.read_text())
    runner = LocalHarness(author, config, args.output)
    # The authoring tools already accept an author interface; replace only harness
    # execution. Source capture and trusted scoring stay in the authoring tools.
    adapter = SimpleNamespace(**{**vars(author), "reference_candidate": runner})
    def interrupted(*_):
        raise ValueError("Local run interrupted.")
    signal.signal(signal.SIGTERM, interrupted)
    report = draft_run.run(adapter, args.problem.resolve(), args.prepared.resolve() if args.prepared else None,
                           args.output.resolve(), args.harness, source_sha256=args.source_sha256,
                           harness_builder=build_harness)
    report.update(runner.metadata)
    author.write_json(args.output / "report.json", report)
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
