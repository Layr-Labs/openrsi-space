"""Dashboard adapter for Enchantment's existing version-1 host API."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid

import jobs

# Curated models already present in the client's model/pricing registry.
# Effort choices follow OpenAI's reasoning guide and Anthropic's effort guide.
from model_choices import MODEL_CHOICES

NEW_CATALOG_MODELS = {"gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "claude-sonnet-5-5"}
COMPLETE_GPT_CATALOG_MODELS = {"gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-terra", "gpt-5.6-luna"}


class Mac:
    def __init__(self, workspace, dashboard_state):
        self.workspace = Path(workspace)
        config_candidates = [Path(dashboard_state) / "mac-config.json",
                             self.workspace / ".openrsi/mac/config.json",
                             self.workspace / "state/mac/config.json"]
        default_config = next((path for path in config_candidates if path.is_file()), config_candidates[0])
        self.config_file = Path(os.environ.get("OPENRSI_MAC_CONFIG",
                                               default_config)).expanduser()
        self.profiles_dir = Path(os.environ.get("OPENRSI_MAC_REQUESTS",
                                               self.workspace / "mac-requests")).expanduser()
        self.jobs_dir = Path(dashboard_state) / "mac-jobs"
        self.runtime_versions_file = Path(dashboard_state) / "runtime-versions.json"
        self.runtime_versions_lock = threading.Lock()
        self.processes = {}
        self.yukon_login = None

    def model_choices(self):
        try:
            image = jobs.read(Path(self.config()["assets"]) / "manifest.json", {})
            features = image.get("features", [])
        except (OSError, ValueError):
            features = []
        return [{**model, **({"available": False,
                             "unavailable_reason": "Update the Linux VM in System to use this model."}
                            if ((model["name"] in NEW_CATALOG_MODELS and "model-catalog-20261118" not in features)
                                or (model["name"] in COMPLETE_GPT_CATALOG_MODELS and "gpt-catalog-20261118-v2" not in features)) else {})}
                for model in MODEL_CHOICES]

    def runtime_versions(self, config):
        """Retain public source identities, bound to the exact runtime pins digest."""
        with self.runtime_versions_lock:
            versions = jobs.read(self.runtime_versions_file, {})
            if not isinstance(versions, dict):
                versions = {}
            versions = {key: value for key, value in versions.items()
                        if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
                        and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)}
            pins = jobs.read(config.get("pins") or Path(config["enchantment"]) / "runner/runtime-pins.json", {})
            sources = pins.get("sources") if isinstance(pins, dict) else None
            source = sources.get("dungeness") if isinstance(sources, dict) else None
            commit = source.get("commit") if isinstance(source, dict) else None
            if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
                digest = hashlib.sha256(json.dumps(
                    pins, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                if versions.get(digest) != commit:
                    versions[digest] = commit
                    try:
                        self.runtime_versions_file.parent.mkdir(parents=True, exist_ok=True)
                        jobs.write(self.runtime_versions_file, versions)
                    except OSError:
                        pass  # Metadata persistence must not prevent inspecting or starting a run.
            return versions

    @staticmethod
    def run_runtime_metadata(run, state_dir, versions):
        run_id = run.get("id")
        manifest = {}
        if isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id):
            manifest = jobs.read(state_dir / "runs" / run_id / "runtime-manifest.json", {})
        if not isinstance(manifest, dict):
            manifest = {}
        inputs = run.get("inputs") if isinstance(run.get("inputs"), dict) else {}
        digest = inputs.get("runtime_sha256") or manifest.get("runtime_sha256")
        valid = lambda value: isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
        image = manifest.get("os_image_hash")
        return {"runtime_sha256": digest if valid(digest) else None,
                "dungeness_commit": versions.get(digest) if valid(digest) else None,
                "vm_image_hash": image if valid(image) else None}

    def config(self):
        config = jobs.read(self.config_file)
        if not isinstance(config, dict):
            raise ValueError("Configure the Mac host with openrsi-space mac configure, then set OPENRSI_MAC_CONFIG.")
        for key in ("enchantment", "python", "state", "source", "assets"):
            if not isinstance(config.get(key), str) or not Path(config[key]).is_absolute():
                raise ValueError("Mac configuration must contain absolute paths: " + key)
        if not (Path(config["enchantment"]) / "runner/host.py").is_file():
            raise ValueError("Configured Enchantment checkout has no runner/host.py.")
        return config

    def request(self, operation, params=None):
        config = self.config()
        request = {"version": 1, "config": config, "operation": operation, "params": params or {}}
        if len(json.dumps(request).encode()) > 128 * 1024:
            raise ValueError("Mac host request exceeds 128 KiB.")
        command = [config["python"], "-B", str(Path(config["enchantment"]) / "runner/host.py")]
        return command, request

    def call(self, operation, params=None):
        command, request = self.request(operation, params)
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            subprocess.run(command, input=json.dumps(request).encode(), stdout=output, stderr=errors,
                           cwd=self.workspace, timeout=15)
            output.seek(0)
            raw = output.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("Mac host response exceeds 4 MiB.")
        try:
            result = json.loads(raw)
        except ValueError:
            raise ValueError("Mac host returned invalid JSON.") from None
        if not isinstance(result, dict) or "error" in result:
            raise ValueError(result.get("error", "Mac operation failed.") if isinstance(result, dict)
                             else "Mac host returned an invalid response.")
        return result

    def profiles(self):
        result = []
        for path in sorted(self.profiles_dir.glob("*.json")):
            spec = jobs.read(path)
            if not isinstance(spec, dict) or not isinstance(spec.get("harness"), str) or not re.fullmatch(r"[\w.-]+", path.stem):
                continue
            try:
                created_at = getattr(Path(spec["harness"]).stat(), "st_birthtime", None)
            except OSError:
                created_at = None
            attestation = spec.get("attestation")
            attestation_ready = (isinstance(attestation, dict) and all(
                isinstance(attestation.get(k), str) and attestation[k].strip()
                for k in ("endpoint", "token_file")))
            if attestation_ready:
                try:
                    attestation_ready = Path(attestation["token_file"]).is_file()
                except OSError:
                    attestation_ready = False
            if (self.yukon_login and self.yukon_login.status().get("account")
                    and (attestation is None or isinstance(attestation, dict)
                         and attestation.get("endpoint") == self.yukon_login.verifier)):
                attestation_ready = True
            # Only display run settings. Never read or return the credential files.
            result.append({"id": path.stem, "harness_created_at": created_at, **{key: spec.get(key) for key in (
                "problem", "release", "snapshot", "harness", "harness_name", "model", "max_tokens", "max_elapsed_ms",
                "max_cost_microusd", "offline")}, "attested": "attestation" in spec,
                "attestation_ready": bool(attestation_ready)})
        return result

    def job_records(self):
        result = []
        for directory in sorted(self.jobs_dir.glob("*")):
            meta = jobs.read(directory / "meta.json")
            if not isinstance(meta, dict):
                continue
            outcome = jobs.read(directory / "outcome.json", {})
            process = self.processes.get(directory.name)
            if process is not None and process.poll() is not None:
                del self.processes[directory.name]
                process = None
            alive = jobs.active(directory) or process is not None
            state = outcome.get("state", "starting")
            if state not in ("done", "failed") and not alive:
                state = "unknown"
            attested = meta.get("attested")
            if attested is None and meta.get("operation") == "run":
                # Older jobs already retained the host request. Project only its
                # verification intent, never credentials or private file paths.
                saved = jobs.read(directory / "job.json", {})
                request = saved.get("request") if isinstance(saved, dict) else None
                params = request.get("params") if isinstance(request, dict) else None
                attested = isinstance(params, dict) and "attestation" in params
            progress = jobs.read(directory / "batch-progress.json", {})
            result.append({**meta, **{k: outcome[k] for k in ("error", "run_id", "exit_code") if k in outcome},
                           **{k: outcome.get(k, progress.get(k)) for k in
                              ("run_ids", "completed_repeats", "total_repeats") if k in outcome or k in progress},
                           "attested": bool(attested), "state": state, "active": alive,
                           "reviewed": (directory / "reviewed.json").is_file()})
        return result

    @staticmethod
    def run_harness_metadata(run, state_dir, *, attested):
        # Execution acceptance does not imply a successful harness or solution.
        # Never project sealed evidence before the host unlocks it.
        run_id = run.get("id")
        if run.get("result_locked") is True or not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            return {}
        if run.get("status") not in ("completed", "failed", "cancelled"):
            return {}
        if attested and not (run.get("official") is True and run.get("verification") == "execution_verified"):
            return {}
        root = state_dir / "runs" / run_id
        def read_bounded(path):
            try:
                with path.open("rb") as stream:
                    raw = stream.read(65537)
                value = json.loads(raw) if len(raw) <= 65536 else None
                return value if isinstance(value, dict) else {}
            except (OSError, ValueError):
                return {}
        saved = read_bounded(root / "run.json")
        if saved.get("result_locked") is True:
            return {}
        # Older host versions retained this only in the report. For attested
        # runs, the outer report is sealed; read the unlocked report only.
        report = read_bounded(root / ("unlocked-report.json" if attested else "report.json"))
        exit_code = report.get("harness_exit", run.get("harness_exit", saved.get("harness_exit")))
        result = {"harness_exit": exit_code} if type(exit_code) is int else {}
        if exit_code == 0:
            return result
        diagnostic = read_bounded(root / "exports/workspace/traces/recovery-stop.json")
        # Harness-authored diagnostics are labels, not verified evaluation data.
        safe = {k: v for k, v in diagnostic.items()
                if k in ("code", "request_id", "category", "action", "run_action")
                and isinstance(v, str) and len(v) <= 160
                and re.fullmatch(r"[A-Za-z0-9_.:/ -]+", v)}
        if safe:
            result["harness_error"] = safe
        return result

    def state(self):
        if not self.config_file.is_file():
            return {"configured": False, "models": self.model_choices(),
                    "message": "Run openrsi-space mac configure, then select its config with OPENRSI_MAC_CONFIG."}
        try:
            info = self.call("info")
            if info.get("version") != 1 or info.get("requires_swift_frontend") is not False:
                raise ValueError("Unsupported Mac host API.")
            runs = self.call("runs").get("runs", [])
            records = self.job_records()
            attested_ids = {run_id for j in records if j.get("attested")
                            for run_id in [j.get("run_id"), *(j.get("run_ids") or [])] if run_id}
            groups = {run_id: j["body"]["group"] for j in records if j.get("body", {}).get("group")
                      for run_id in [j.get("run_id"), *(j.get("run_ids") or [])] if run_id}
            config = self.config()
            state_dir = Path(config["state"])
            versions = self.runtime_versions(config)
            projected = []
            keys = ("id", "run_name", "harness_name", "problem_id", "problem_release", "status",
                    "official", "verification", "submission_available", "score", "score_source", "evaluation", "research_evaluation",
                    "usage", "inputs", "created_at", "finished_at", "error", "result_locked")
            for run in runs:
                run_id = run.get("id", "")
                evidence = (isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id)
                            and (state_dir / "runs" / run_id / "verification-challenge.json").is_file())
                attested = (run_id in attested_ids or bool(evidence) or run.get("attested") is True
                            or run.get("official") is True
                            or run.get("verification") in ("pending", "not_confirmed", "execution_verified", "ready_to_submit"))
                visible = {k: run[k] for k in keys if k in run}
                if run.get("result_locked") is True:
                    for key in ("score", "score_source", "evaluation", "research_evaluation", "usage"):
                        visible.pop(key, None)
                projected.append({**visible, "attested": bool(attested),
                                  "runtime_metadata": self.run_runtime_metadata(run, state_dir, versions),
                                  **self.run_harness_metadata(run, state_dir, attested=attested),
                                  **({"group_label": groups[run_id]} if run_id in groups else {})})
            return {"configured": True, "problems": self.call("problems").get("items", []),
                    "runs": projected, "profiles": self.profiles(), "jobs": records, "models": self.model_choices(),
                    "manual_submission": "manual-submission-v1" in info.get("features", []),
                    "concurrent_runs": "concurrent-runs-v1" in info.get("features", []),
                    "sealed_results": "sealed-results-v1" in info.get("features", [])}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return {"configured": True, "error": str(error), "jobs": self.job_records(),
                    "profiles": self.profiles(), "runs": [], "models": self.model_choices()}

    def start(self, operation, body):
        request_id = body.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
            raise ValueError("Supply a stable request_id (1–80 letters, digits, underscores or hyphens).")
        records = self.job_records()
        for record in records:
            if record["request_id"] == request_id:
                if record["operation"] != operation or record["body"] != body:
                    raise ValueError("request_id was already used for a different request.")
                return {"ok": True, "job": record}
        if any(r["state"] == "unknown" and not r["reviewed"] for r in records):
            raise ValueError("A previous Mac job has an unknown outcome; inspect it before starting another.")
        active = [r for r in records if r["active"]]
        if active and not (
                operation in ("run", "submit")
                and all(r["operation"] in ("run", "submit") for r in active)
                and "concurrent-runs-v1" in self.call("info").get("features", [])):
            raise ValueError("A Mac setup or catalog operation is active, or this host needs an update for concurrent runs.")
        if operation == "run":
            repeat = body.get("repeat", 1)
            if type(repeat) is not int or not 1 <= repeat <= 24:
                raise ValueError("Repeat must be an integer from 1 to 24.")
            if repeat > 1:
                group = body.get("group")
                if not (isinstance(group, str) and 1 <= len(group) <= 120 and group == group.strip()
                        and all(not unicodedata.category(c).startswith("C")
                                and unicodedata.category(c) not in ("Zl", "Zp") for c in group)):
                    raise ValueError("Choose a group label of 1–120 characters for repeated runs.")
            profile = body.get("profile")
            if not isinstance(profile, str) or profile not in {p["id"] for p in self.profiles()}:
                raise ValueError("Choose a saved Mac request profile.")
            params = jobs.read(self.profiles_dir / (profile + ".json"))
            if not isinstance(params, dict):
                raise ValueError("Saved Mac request profile is unavailable.")
            if "run_name" in body:
                name = body["run_name"]
                if not (isinstance(name, str) and 1 <= len(name) <= 120 and name == name.strip()
                        and all(not unicodedata.category(c).startswith("C")
                                and unicodedata.category(c) not in ("Zl", "Zp") for c in name)):
                    raise ValueError("Run name must be 1–120 characters without surrounding whitespace or control characters.")
                params = {**params, "run_name": name}
            run_mode = body.get("run_mode")
            if run_mode is not None and run_mode not in ("local", "attested"):
                raise ValueError("Choose local or attested run mode.")
            if run_mode == "local" and "attestation" in params:
                # The clicked action chooses the mode; never alter the saved profile.
                params = {key: value for key, value in params.items() if key != "attestation"}
            if run_mode == "attested":
                attestation = params.get("attestation")
                if (self.yukon_login and self.yukon_login.status().get("account")
                        and (attestation is None or isinstance(attestation, dict)
                             and attestation.get("endpoint") == self.yukon_login.verifier)):
                    params = {**params, "attestation": self.yukon_login.credentials()}
                    attestation = params["attestation"]
                if not isinstance(attestation, dict) or not all(
                        isinstance(attestation.get(k), str) and attestation[k].strip()
                        for k in ("endpoint", "token_file")):
                    raise ValueError("Sign in to Yukon before an attested run, or configure a verifier endpoint and token file.")
            if "attestation" in params:
                if "sealed-results-v1" not in self.call("info").get("features", []):
                    raise ValueError("Update the Mac host and VM for sealed results. No run was started.")
                # Choosing an attested run authorizes submission before viewing its result.
                params = {**params, "submission_mode": "automatic"}
            if "optional-token-budget-v1" not in self.call("info").get("features", []):
                raise ValueError("Update the Mac host and Linux runtime to use cost and time budgets without a total-token cap.")
            # Dashboard runs are governed by the chosen cost/time budgets, not
            # a stale token allowance inherited from a harness profile.
            params = {**params, "max_tokens": None}
            if "problem" in body or "release" in body:
                problem, release = body.get("problem"), body.get("release")
                if not all(isinstance(value, str) and value for value in (problem, release)):
                    raise ValueError("Choose a problem and version.")
                matches = [p for p in self.call("problems").get("items", [])
                           if (p.get("id"), p.get("release")) == (problem, release)]
                if len(matches) != 1 or not matches[0].get("downloaded"):
                    raise ValueError("Download the selected problem version before starting a run.")
                params = {**params, "problem": problem, "release": release}
                params.pop("snapshot", None)  # Resolve the selected version, not the profile's old snapshot.
            if "model" in body and body["model"] is None:
                # None means the host's existing offline mode. Retain approved
                # input-policy fields; no model gateway or credentials are used.
                params = {key: value for key, value in params.items()
                          if key not in ("credentials_file", "codex_auth_file")}
                params["offline"] = True
            elif "model" in body:
                model = body["model"]
                if (not isinstance(model, dict) or set(model) != {"name", "reasoning_effort"}
                        or not isinstance(model.get("name"), str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model["name"])
                        or model.get("reasoning_effort") not in ("low", "medium", "high", "xhigh", "max", "ultra")):
                    raise ValueError("Choose a model name and reasoning effort.")
                # Keep the saved provider and credential source; only these two fields are editable.
                saved_model = params.get("model") or {"provider": "openai", "name": "gpt-6-astra",
                                                      "reasoning_effort": "high"}
                choice = next((m for m in self.model_choices() if m["name"] == model["name"]), None)
                if choice:
                    if choice.get("available") is False:
                        raise ValueError(choice["unavailable_reason"])
                    providers = ("openai", "openai-chatgpt") if choice["family"] == "OpenAI" else ("anthropic", "claude-subscription")
                    if saved_model.get("provider") not in providers:
                        raise ValueError(f"Configure {choice['family']} access for this harness before using this model.")
                    if model["reasoning_effort"] not in choice["efforts"]:
                        raise ValueError("The selected model does not support this reasoning effort.")
                elif model["name"] != saved_model.get("name"):
                    raise ValueError("Choose a listed model or the harness’s configured model.")
                if not (params.get("credentials_file") or params.get("codex_auth_file")):
                    raise ValueError("Configure model access for this harness, or select None.")
                params = {**params, "model": {**saved_model, **model}, "offline": False}
            # The clicked run owns these limits; never rewrite the saved profile.
            if "max_elapsed_ms" in body:
                elapsed = body["max_elapsed_ms"]
                if type(elapsed) is not int or not 1000 <= elapsed <= 83_800_000 or elapsed % 1000:
                    raise ValueError("Agent time must be whole seconds, from 1s to 23h 16m 40s for this Mac runtime.")
                params = {**params, "max_elapsed_ms": elapsed}
            if "max_cost_microusd" in body:
                cost = body["max_cost_microusd"]
                if type(cost) is not int or not 0 <= cost <= 1_000_000_000:
                    raise ValueError("Choose a cost cap from $0 to $1,000 for this runtime.")
                if cost == 0 and not params.get("offline"):
                    raise ValueError("Choose a positive cost cap, or Model access: None for a $0 run.")
                # The existing guest schema requires a positive policy value.
                # Offline runs make no model calls and spend $0 regardless.
                if cost:
                    params = {**params, "max_cost_microusd": cost}
        elif operation == "pull":
            params = {key: body.get(key) for key in ("problem", "release")}
            if not all(isinstance(v, str) and v for v in params.values()):
                raise ValueError("problem and release are required.")
        elif operation == "submit":
            if not isinstance(body.get("id"), str) or not re.fullmatch(r"[0-9a-f]{32}", body["id"]):
                raise ValueError("Invalid Mac run ID.")
            if not isinstance(body.get("review_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", body["review_sha256"]):
                raise ValueError("Review the retained result before submitting.")
            if self.yukon_login:
                target = jobs.read(Path(self.config()["state"]) / "runs" / body["id"] / "submission-target.json", {})
                self.yukon_login.refresh_for_submission(target)
            params = {key: body[key] for key in ("id", "review_sha256")}
        else:
            params = {}
        command, request = self.request(operation, params)
        if operation == "run":
            self.runtime_versions(request["config"])
        directory = self.jobs_dir / uuid.uuid4().hex
        directory.mkdir(parents=True, mode=0o700)
        if operation == "run" and repeat > 1:
            request["repeat"] = repeat
            request["params"].setdefault("run_name", body["group"])
            command = [sys.executable, "-B", str(Path(__file__).with_name("mac_batch.py")), str(directory)]
        meta = {"id": directory.name, "request_id": request_id, "operation": operation, "body": body,
                "created_at": time.time(), "attested": operation == "submit" or (operation == "run" and "attestation" in params)}
        jobs.write(directory / "meta.json", meta)
        try:
            self.processes[directory.name] = jobs.start(directory, command, self.workspace, request=request)
        except Exception as error:
            jobs.write(directory / "outcome.json", {"state": "failed", "error": str(error)})
        return {"ok": True, "job": next(r for r in self.job_records() if r["id"] == directory.name)}

    def cancel(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("Invalid Mac run ID.")
        return self.call("cancel", {"id": run_id})

    def submission(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("Invalid Mac run ID.")
        return self.call("submission", {"id": run_id})

    def review(self, job_id):
        for record in self.job_records():
            if record["id"] == job_id and not record["active"] and record["state"] == "unknown":
                jobs.write(self.jobs_dir / job_id / "reviewed.json", {"reviewed": True})
                return
        raise ValueError("Only an inactive job with an unknown outcome can be acknowledged.")
