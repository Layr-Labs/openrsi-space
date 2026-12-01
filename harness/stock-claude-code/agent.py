"""Run the stock Claude Code CLI against the assigned OpenRSI problem."""
import json
import os
from pathlib import Path
import subprocess
from dungeness_client import client_timeout_ms, run_cli


def main():
    task = json.loads(Path(os.environ["OPENRSI_TASK"]).read_text())
    if not task.get("gateway") or not task["model"].startswith("claude-"):
        raise SystemExit("Claude Code needs Anthropic or Claude subscription access. Choose it before running.")
    timeout = str(client_timeout_ms(task))
    environment = {
        **os.environ, "CLAUDE_CONFIG_DIR": "/tmp/openrsi-claude",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
        "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
        # The adapter buffers until accounting/completion; it owns recovery.
        "CLAUDE_CODE_MAX_RETRIES": "0",
        "API_TIMEOUT_MS": timeout,
        "CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS": timeout,
        "CLAUDE_STREAM_IDLE_TIMEOUT_MS": timeout,
        "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS": timeout,
        "API_FORCE_IDLE_TIMEOUT": "0",
        "ENABLE_TOOL_SEARCH": "false",
        "ANTHROPIC_BASE_URL": os.environ["ANTHROPIC_BASE_URL"].removesuffix("/v1"),
    }
    Path(environment["CLAUDE_CONFIG_DIR"]).mkdir(exist_ok=True)
    prompt = """Read /run/task.json and the supplied files under /problem.
Work on the assigned problem in /workspace/repo. Produce your candidate at the
task's candidate_paths. Inspect supplied documentation and starting files first.
Use the advertised evaluation tool only when evaluation.interactive is true.
Otherwise the trusted evaluator will grade your saved candidate after you exit.
Respect the research deadline and budget; preserve your best candidate before
stopping. Do not modify the evaluator or seek existing published solutions.
"""
    command = ["claude", "--print", "--verbose", "--output-format", "stream-json",
               "--dangerously-skip-permissions", "--model", task["model"],
               "--effort", task["reasoning_effort"]]
    print(subprocess.check_output(["claude", "--version"], text=True).strip(), flush=True)
    return run_cli(command, prompt, environment, task)


if __name__ == "__main__":
    raise SystemExit(main())
