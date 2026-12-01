"""Run packaged stock CLIs against an isolated local gateway fixture. No model calls."""
import argparse
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
import sys
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument("cli", choices=["codex", "claude"])
parser.add_argument("--case", choices=["baseline", "delayed-headers", "delayed-body", "short-client-timeout", "direct-short-idle", "gateway-stop", "partial-stream", "gateway-retry", "deadline"], default="baseline")
args = parser.parse_args()
root = Path("/output") / (args.cli + "-" + args.case)
root.mkdir(parents=True, exist_ok=True)
home = root / "home"
home.mkdir()
workspace = root / "workspace"
workspace.mkdir()
spec = importlib.util.spec_from_file_location("stock_adapter", "/audit/stock_adapter.py")
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)
start = time.monotonic()
model = "gpt-6.2-sol" if args.cli == "codex" else "claude-opus-5-5"
calls, incoming = [], []
delay = 70 if args.case in ("delayed-headers", "delayed-body") else 3 if args.case in (
    "short-client-timeout", "direct-short-idle", "deadline") else 0


def completed(body, number):
    if args.cli == "codex":
        item = {"type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "42", "annotations": []}]}
        response = {"id": f"resp_fixture_{number}", "object": "response", "created_at": 1,
                    "model": model, "status": "completed", "output": [item], "usage": {
                        "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0}}}
        events = [{"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                  {"type": "response.output_item.added", "output_index": 0, "item": item},
                  {"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": response}]
    else:
        message = {"id": f"msg_fixture_{number}", "type": "message", "role": "assistant",
                   "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
                   "usage": {"input_tokens": 100, "output_tokens": 0}}
        events = [{"type": "message_start", "message": message},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "42"}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                   "usage": {"output_tokens": 20}},
                  {"type": "message_stop"}]
    if args.case == "partial-stream":
        events = events[:2]
    return "".join("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n"
                   for event in events).encode()


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        call = {"number": len(calls), "start_seconds": round(time.monotonic() - start, 3),
                "path": self.path, "model": body.get("model"),
                "body_sha256": hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()}
        calls.append(call)
        try:
            data = completed(body, call["number"])
            status = 200
            content_type = "text/event-stream"
            if args.case == "gateway-retry" and call["number"] == 0:
                status, content_type = 429, "application/json"
                data = json.dumps({"error": {"error_schema_version": 1, "code": "provider_rate_limited",
                    "run_action": "continue", "retryable": True}}).encode()
            if args.case == "gateway-stop":
                status = 502
                content_type = "application/json"
                data = json.dumps({"error": {"error_schema_version": 1,
                    "code": "provider_accounting_incomplete", "run_action": "stop", "retryable": False,
                    "action": "check_accounting", "upstream_request_sent": True}}).encode()
            if self.path.endswith("/count_tokens"):
                data, content_type = b'{"input_tokens":100}', "application/json"
            if delay and call["number"] == 0 and args.case not in ("delayed-body", "direct-short-idle"):
                time.sleep(delay)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if delay and call["number"] == 0 and args.case in ("delayed-body", "direct-short-idle"):
                # Client-facing adapter intentionally buffers this valid early header.
                time.sleep(delay)
            self.wfile.write(data)
            call["finished_seconds"] = round(time.monotonic() - start, 3)
        except (BrokenPipeError, ConnectionResetError):
            call["client_disconnected"] = True


fixture = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
fixture.daemon_threads = True
threading.Thread(target=fixture.serve_forever, daemon=True).start()
recovery = adapter.Recovery(f"http://127.0.0.1:{fixture.server_port}/v1",
                           "testbed-placeholder", model, time.monotonic() + 100, root / "recovery")
original = recovery.call


def observed(operation, payload, headers=None):
    record = {"start_seconds": round(time.monotonic() - start, 3),
              "operation": operation,
              "body_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()}
    incoming.append(record)
    try:
        return original(operation, payload, headers)
    finally:
        record["finished_seconds"] = round(time.monotonic() - start, 3)


recovery.call = observed
server = adapter.serve(recovery)
base = f"http://127.0.0.1:{server.server_port}"
if args.case == "direct-short-idle":
    base = f"http://127.0.0.1:{fixture.server_port}"
# Capture configuration from the shipped agent, rather than duplicating it here.
# The fixture replaces paths and privileged tool execution only; HTTP settings
# are the actual stock harness settings.
captured = {}
task = {"gateway": f"http://127.0.0.1:{fixture.server_port}/v1", "model": model,
        "reasoning_effort": "high", "workspace": str(workspace),
        "budget": {"max_elapsed_ms": 100_000}}
task_path = root / "task.json"
task_path.write_text(json.dumps(task))

def capture(command, prompt, environment, selected_task):
    captured.update(command=command, environment=environment)
    return 0

sys.modules["dungeness_client"] = adapter
agent_spec = importlib.util.spec_from_file_location("stock_agent", "/audit/agent.py")
agent = importlib.util.module_from_spec(agent_spec)
agent_spec.loader.exec_module(agent)
with patch.dict(os.environ, {"HOME": str(home), "OPENRSI_TASK": str(task_path),
        "ANTHROPIC_BASE_URL": base + "/v1", "OPENAI_API_KEY": "testbed-placeholder",
        "ANTHROPIC_API_KEY": "testbed-placeholder"}), patch.object(agent, "run_cli", capture):
    agent.main()
command = [part.replace("{gateway}", base + "/v1") for part in captured["command"]]
environment = {**captured["environment"], "ANTHROPIC_BASE_URL": base,
               "OPENAI_BASE_URL": base + "/v1"}
if args.cli == "claude":
    command.remove("--dangerously-skip-permissions")
else:
    command[command.index("danger-full-access")] = "read-only"
if args.case in ("short-client-timeout", "direct-short-idle"):
    # Force the failure even with production retries disabled. One generation
    # may still complete upstream; the CLI must not send another automatically.
    if args.cli == "claude":
        environment["API_TIMEOUT_MS"] = "1000"
    else:
        command[-1:-1] = ["-c", "model_providers.openrsi.stream_idle_timeout_ms=1000"]
version = subprocess.check_output([args.cli, "--version"], env=environment, text=True).strip()
deadline = time.monotonic() + (1 if args.case == "deadline" else 95)
process = None
try:
    with (root / "cli.log").open("w") as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                   env=environment, cwd=workspace, start_new_session=True)
        process.stdin.write(b"Reply exactly 42. Do not use tools.\n")
        process.stdin.close()
        while process.poll() is None:
            if recovery.stop.wait(.05) or time.monotonic() >= deadline:
                if not recovery.stop.is_set():
                    try:
                        recovery.fail("research_deadline")
                    except adapter.AdapterFailure:
                        pass
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                break
    # Allow requests already queued in the adapter to finish for accurate counts.
    limit = time.monotonic() + 5
    while any("finished_seconds" not in c for c in incoming + calls) and time.monotonic() < limit:
        time.sleep(.05)
    log = (root / "cli.log").read_text()
    report = {"cli": args.cli, "version": version, "case": args.case,
              "exit": process.returncode, "elapsed_seconds": round(time.monotonic() - start, 3),
              "adapter_stop": recovery.failure, "cli_requests": incoming,
              "gateway_requests": calls, "answer_seen": '"42"' in log,
              "adapter_sha256": hashlib.sha256(Path("/audit/stock_adapter.py").read_bytes()).hexdigest(),
              "scope": "Packaged CLI with shipped harness settings, synthetic gateway, Docker network none.",
              "adapter_used": args.case != "direct-short-idle"}
    (root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    expected = 2 if args.case == "gateway-retry" else 1
    assert len(calls) == expected, report
    assert len(incoming) == (0 if args.case == "direct-short-idle" else 1), report
    if args.case in ("partial-stream", "gateway-stop", "deadline"):
        assert recovery.stop.is_set() and not report["answer_seen"], report
    elif args.case == "short-client-timeout" and args.cli == "claude":
        assert process.returncode != 0 and not report["answer_seen"], report
    elif args.case == "direct-short-idle" and args.cli == "codex":
        assert process.returncode != 0 and not report["answer_seen"], report
    else:
        assert process.returncode == 0 and report["answer_seen"], report
    print(json.dumps({k: v for k, v in report.items() if k not in ("cli_requests", "gateway_requests")}
                     | {"cli_requests": len(incoming), "gateway_requests": len(calls)}), flush=True)
finally:
    if process and process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    server.shutdown()
    fixture.shutdown()
