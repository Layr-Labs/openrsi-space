"""Run the stock Codex CLI against the assigned OpenRSI problem."""
import json
import os
from pathlib import Path
import subprocess
from dungeness_client import client_timeout_ms, run_cli


def main():
    task = json.loads(Path(os.environ["OPENRSI_TASK"]).read_text())
    if not task.get("gateway") or not task["model"].startswith("gpt-"):
        raise SystemExit("Codex needs OpenAI or ChatGPT model access. Choose it before running.")
    environment = {**os.environ, "CODEX_HOME": "/tmp/openrsi-codex"}
    Path(environment["CODEX_HOME"]).mkdir(exist_ok=True)
    prompt = """Read /run/task.json and the supplied files under /problem.
Work on the assigned problem in /workspace/repo. Produce your candidate at the
task's candidate_paths. Inspect supplied documentation and starting files first.
Use the advertised evaluation tool only when evaluation.interactive is true.
Otherwise the trusted evaluator will grade your saved candidate after you exit.
Respect the research deadline and budget; preserve your best candidate before
stopping. Do not modify the evaluator or seek existing published solutions.
"""
    command = ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check",
               "--sandbox", "danger-full-access", "--json", "--color", "never"]
    settings = {
        "model": task["model"], "model_reasoning_effort": task["reasoning_effort"],
        "model_provider": "openrsi", "web_search": "disabled", "approval_policy": "never",
        "model_providers.openrsi.name": "OpenRSI gateway",
        "model_providers.openrsi.base_url": "{gateway}",
        "model_providers.openrsi.env_key": "OPENAI_API_KEY",
        "model_providers.openrsi.wire_api": "responses",
        "model_providers.openrsi.requires_openai_auth": False,
        "model_providers.openrsi.supports_websockets": False,
        # Only the adapter retries, using Dungeness's settled recovery receipt.
        "model_providers.openrsi.request_max_retries": 0,
        "model_providers.openrsi.stream_max_retries": 0,
        "model_providers.openrsi.stream_idle_timeout_ms": client_timeout_ms(task),
        "features.multi_agent": False,
    }
    for key, value in settings.items():
        command += ["-c", key + "=" + json.dumps(value)]
    print(subprocess.check_output(["codex", "--version"], text=True).strip(), flush=True)
    return run_cli([*command, "-"], prompt, environment, task)


if __name__ == "__main__":
    raise SystemExit(main())
