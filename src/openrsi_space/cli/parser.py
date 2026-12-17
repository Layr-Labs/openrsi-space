"""Argument definitions for the public solver commands."""
from openrsi_space.compatibility import state_directory
import argparse
from openrsi_space import __version__
from openrsi_space.challenge.catalog import PROBLEM_RELEASES
from pathlib import Path

def publication_options(command):
    command.add_argument('--publish-to-yukon', action='store_true',
                               help='Wait for verification, then publish the receipt and supplied metadata to Yukon from this CLI using your local login.')
    command.add_argument('--note-file', type=Path, help='Public submission note for automatic Yukon publication.')
    command.add_argument('--publication-title', help='Public harness title; defaults to harness.json title on submit; required for first-time publication on wait.')
    command.add_argument('--benchmark', help='Operator-enabled Yukon benchmark UUID; defaults to the current Yukon checkout.')
    publication_dependencies = command.add_mutually_exclusive_group()
    publication_dependencies.add_argument('--no-dependencies', action='store_true')
    publication_dependencies.add_argument('--dependencies-file', type=Path)


def build_parser():
    parser = argparse.ArgumentParser(prog="openrsi-space", description="OpenRSI solver toolkit: prepare harnesses, test locally with Dungeness, and submit verified research to Yukon.")
    parser.add_argument("--version", action="version", version=f"openrsi-space {__version__}",
                        help="Show the installed OpenRSI solver toolkit version and exit.")
    parser.add_argument("--state", default=str(state_directory()),
                        help="Local state directory (default: .openrsi; existing local records are reused).")
    commands = parser.add_subparsers(dest="command", required=True)
    journey = commands.add_parser('journey', help='Read recorded progress; never start, retry or publish a run.')
    journey_sub = journey.add_subparsers(dest='operation', required=True)
    journey_status = journey_sub.add_parser('status', help='Print a portable status card, or JSON for your agent.')
    journey_status.add_argument('--json', action='store_true', help='Return structured observations and a chat-ready card.')
    journey_list = journey_sub.add_parser('list', help='Show this workspace research station without contacting remote servers.')
    journey_list.add_argument('--json', action='store_true', help='Return harness cards and all retained run IDs.')
    journey_target = journey_status.add_mutually_exclusive_group()
    journey_target.add_argument('--local-run', type=Path, help='Local run directory or run.json. Required when selection is ambiguous.')
    journey_target.add_argument('--evaluation', help='Remote evaluation ID saved in the original --state directory.')
    journey_target.add_argument('--harness', help='Harness ID or card key from journey list; show its retained runs offline.')
    for kind in ("problem", "harness"):
        group = commands.add_parser(kind)
        sub = group.add_subparsers(dest="operation", required=True)
        if kind == "problem":
            listing = sub.add_parser("list", help="List synced problem sources.")
            listing.add_argument("--server", action="store_true", help="List the remote server's runnable problem contracts.")
            sync = sub.add_parser("sync", help="Download problem sources directly from openrsi-problems; no model calls.")
            sync.add_argument("--ref", default="main", help="Repository branch, tag or exact commit.")
            sync.add_argument("--include-beta", action="store_true", help="Include beta problems; otherwise sync stable problems only.")
            pull = sub.add_parser("pull", help="Copy a synced problem source into a new editable folder.")
            pull.add_argument("id")
            pull.add_argument("--output", type=Path, required=True)
            sub.add_parser("current", help="Discover the active evaluator problem and check the installed release; no login required.")
            show = sub.add_parser("show")
            show.add_argument("id")
            show.add_argument("--problem-release", choices=list(PROBLEM_RELEASES))
            clone = sub.add_parser("clone", help="Clone the legacy ECDSA upstream research workspace; use pull for repository packages.")
            clone.add_argument("id")
            clone.add_argument("output")
            for operation in ("setup", "check"):
                local = sub.add_parser(operation, help="Use the verifier in an ongoing research workspace.")
                local.add_argument("id")
                local.add_argument("--workspace", required=True)
        else:
            for operation in ("search", "inspect"):
                catalog = sub.add_parser(operation, help="Browse ranked public harnesses without a login.")
                if operation == "inspect":
                    catalog.add_argument("source", help="Immutable harness source SHA-256.")
                catalog.add_argument("--problem", default="ecdsa-fail")
                catalog.add_argument("--release")
                catalog.add_argument("--problem-version", help="Exact problem manifest SHA-256.")
                catalog.add_argument("--max-credits", type=float)
                catalog.add_argument("--model")
                catalog.add_argument("--q", help="Search public harness titles and descriptions.")
                catalog.add_argument("--sort", choices=["score", "credits"], default="score")
                catalog.add_argument("--limit", type=int, default=20)
                catalog.add_argument("--cursor")
            download = sub.add_parser("download", help="Download published harness source without login or execution.")
            download.add_argument("id", help="Evaluation UUID from the catalog.")
            download.add_argument("--output", required=True)
            download.add_argument("--source-sha256", help="Require the source hash returned by the ranking.")
            create = sub.add_parser("create", help="Create an editable harness source directory.")
            create.add_argument("id")
            create.add_argument("--title")
            create.add_argument("--output")
            create.add_argument("--agent", help=argparse.SUPPRESS)
            create.add_argument("--from", dest="source", help="Derive a new harness from an existing package.")
            create.add_argument("--executable", action="store_true",
                                help="Create editable agent source with a Docker build and entrypoint.")
            build = sub.add_parser("build", help="Build an immutable executable source snapshot locally.")
            build.add_argument("package")
            smoke = sub.add_parser("smoke", help="Run a built harness offline on a copied workspace.")
            smoke.add_argument("build_id")
            smoke.add_argument("--workspace", required=True)
            smoke.add_argument("--problem", help="Initial problem ID for the smoke-test task input.")
            smoke.add_argument("--timeout", type=int, default=120)
    local = commands.add_parser("local", help="Run your harness locally; model preflight needs no Yukon login.")
    local_sub = local.add_subparsers(dest="operation", required=True)
    login_openai = local_sub.add_parser("login-openai", help="Connect or reconnect a labeled local OpenAI OAuth account.")
    login_openai.add_argument("--account", required=True, metavar="LABEL")
    local_run = local_sub.add_parser("run", help="Build, prepare, and run a harness with metered local model access.")
    local_run.add_argument("package", help="Harness source directory.")
    local_run.add_argument("--dungeness", "--dungeness-dir", dest="dungeness",
                           help="Override the managed, pinned runtime with a clean Dungeness checkout.")
    local_run.add_argument("--problem", default=None,
                           help="Bundled problem ID (default: ecdsa.fail when --problem-dir is omitted).")
    local_run.add_argument("--problem-release", choices=list(PROBLEM_RELEASES),
                           help="Pinned problem release: v1 has eight licensed papers bundled for offline preparation.")
    local_run.add_argument("--problem-dir", type=Path, metavar="PATH",
                           help="Run a local openrsi-problem-v1 package directory through dungeness run-package.")
    local_run.add_argument("--openrsi-problems", type=Path, metavar="PATH",
                           help="openrsi-problems checkout providing package tools (auto-detected when --problem-dir is inside it).")
    local_run.add_argument("--interactive-evaluation", action="store_true", default=False,
                           help="Opt in to interactive /evaluate through Dungeness gateway_evaluator.py (default: false).")
    local_run.add_argument("--gateway-image", metavar="IMAGE",
                           help="Override the auto-built cached Dungeness gateway image (tag or sha256 digest).")
    local_run.add_argument("--evaluator-image", metavar="IMAGE",
                           help="Override the auto-built cached problem evaluator image (tag or sha256 digest).")
    local_run.add_argument("--offline", action="store_true", default=False,
                           help="Run a local package offline without model access or credentials.")
    local_runtime = local_run.add_mutually_exclusive_group()
    local_runtime.add_argument("--track-file", type=Path, metavar="PATH",
                               help="Apply runtime overrides (and check problem binding/run_limits) from a track.json file.")
    local_runtime.add_argument("--runtime-file", type=Path, metavar="PATH",
                               help="Apply runtime overrides from a JSON file containing a runtime object or {\"runtime\": ...}.")
    local_run.add_argument("--provider")
    local_run.add_argument("--model")
    local_run.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high", "xhigh", "max"])
    local_run.add_argument("--budget", type=float, help="Normalized model-credit cap; may overshoot for an in-flight response.")
    local_run_tokens = local_run.add_mutually_exclusive_group()
    local_run_tokens.add_argument("--max-tokens", type=int)
    local_run_tokens.add_argument("--no-token-limit", action="store_true", help="Disable a token ceiling; retain the credit and time limits.")
    local_run.add_argument("--max-seconds", type=int, help="Override wall time; new evaluations default to 10800 seconds (3 hours).")
    local_run.add_argument("--pricing", help="Optional trusted local pricing JSON; defaults to OpenRSI's pinned schedule.")
    local_run.add_argument("--local-only", action="store_true", help="Skip the public remote-model preflight for independent local experiments; does not bypass remote admission.")
    local_run.add_argument("--prepare-only", action="store_true", help="Build and prepare the run without reading credentials or calling models.")
    local_access = local_run.add_mutually_exclusive_group()
    local_access.add_argument("--openai-oauth", metavar="LABEL",
                              help="Use this connected OpenAI OAuth account for the local package run.")
    local_access.add_argument("--codex-auth-file", nargs="?", const=str(Path.home() / ".codex/auth.json"),
                              help="Use temporary access from your local Codex login; refresh credentials stay outside the run.")
    local_access.add_argument("--grok-auth-file", nargs="?", const=str(Path.home() / ".grok/auth.json"),
                              help="Use an unexpired local Grok login; only access token and expiry enter the local gateway.")
    local_access.add_argument("--provider-token-env", metavar="NAME",
                              help="Read an API token from this environment variable; never pass the token as an argument.")
    local_access.add_argument("--provider-access-file", help="Explicit private credential map; a Claude-only local run uses your saved Claude login when omitted.")
    commands.add_parser("yukon-setup", help="Download the pinned ecdsa.fail workspace for Yukon.")
    commands.add_parser("yukon-run", help="Trusted remote evaluation bridge invoked by Yukon.")
    yukon_submit = commands.add_parser("yukon-submit", help="Submit a receipt through stock Yukon and bind its Pareto execution.")
    yukon_submit.add_argument("benchmark", nargs="?")
    yukon_submit.add_argument("--note-file", required=True)
    yukon_submit.add_argument("--model", required=True)
    yukon_submit.add_argument("--harness", required=True)
    dependencies = yukon_submit.add_mutually_exclusive_group(required=True)
    dependencies.add_argument("--no-dependencies", action="store_true")
    dependencies.add_argument("--dependencies-file")
    yukon_bind = commands.add_parser("yukon-bind", help="Resume execution binding for an already submitted Yukon job.")
    yukon_bind.add_argument("--job-id", required=True)
    yukon_bind.add_argument("--benchmark-id", required=True)
    remote = commands.add_parser("remote", help="Submit to and inspect the verification service directly.")
    remote_sub = remote.add_subparsers(dest="operation", required=True)
    remote_sub.add_parser('funding-policy', help='Show funded providers, model-selection policy and allowances; no credentials required.')
    remote_sub.add_parser('funding', help='Show your platform spending reservations and settlement status.')
    remote_sub.add_parser('build-policy', help='Show hosted build dependency profiles and allowed hosts; no credentials required.')
    remote_limits = remote_sub.add_parser('limits', help='Read hosted source-size limits without credentials; optionally check a local package.')
    remote_limits.add_argument('package', nargs='?', type=Path, help='Optional harness directory to measure without uploading.')
    remote_submit = remote_sub.add_parser("submit", help="Upload harness source and queue one evaluation.")
    remote_submit.add_argument("package", help="Path to your harness source directory.")
    remote_submit.add_argument("--problem", metavar="ID",
                               help="Select a platform-funded package from the evaluator catalog.")
    remote_submit.add_argument("--problem-release", choices=list(PROBLEM_RELEASES),
                               help="Must match the evaluator's assigned release; default: v1.")
    remote_submit.add_argument("--track", metavar="ID",
                               help="Select the track's exact package and limits, e.g. --track ecdsa-sprint --max-seconds 1200.")
    publication_options(remote_submit)
    publication_command = remote_sub.add_parser('publication', help='Inspect Yukon publication without starting research.')
    publication_command.add_argument('id', help='Evaluation UUID; use the original --state directory.')
    publication_command.add_argument('--retry', action='store_true',
                                     help='Retry the saved publication using your local Yukon login; no research rerun.')
    remote_submit.add_argument("--wait", action="store_true", help="Wait, validate the result and save its verification reference.")
    remote_submit.add_argument("--local-run", type=Path,
                               help="Use a completed local run directory, run.json or Dungeness record.json; required evidence is otherwise discovered locally.")
    remote_submit.add_argument("--source-license",
                               help="Optional source license; leave unset unless explicitly requested. Existing third-party licenses still apply.")
    remote_submit.add_argument("--entrypoint", help="Launch argv for an existing repository without harness.json; parsed without a shell.")
    remote_submit.add_argument("--dockerfile", help="Relative build recipe for --entrypoint (default: Dockerfile).")
    remote_submit.add_argument("--provider", help="Model provider; use with --model (for example, openai).")
    remote_submit.add_argument("--model", help="Exact declared model name; prices are resolved before execution.")
    remote_submit.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high", "xhigh", "max"])
    remote_submit.add_argument("--budget", type=float, help="Run spending cap in normalized model credits.")
    remote_submit_tokens = remote_submit.add_mutually_exclusive_group()
    remote_submit_tokens.add_argument("--max-tokens", type=int, help="Override the run's model-token cap.")
    remote_submit_tokens.add_argument("--no-token-limit", action="store_true", help="Disable a token ceiling; retain the credit and time limits.")
    remote_submit.add_argument("--max-seconds", type=int, help="Override wall time; new evaluations default to 10800 seconds (3 hours).")
    token_input = remote_submit.add_mutually_exclusive_group()
    token_input.add_argument("--platform-funded", action="store_true",
                             help="Use an operator-funded API model; send no personal model credential.")
    token_input.add_argument("--provider-access-file",
                             help="Supply a private API-key map if the operator enables personal API keys; never package it.")
    token_input.add_argument("--prompt-model-token", action="store_true",
                             help="Supply an API key at a hidden prompt if personal API-key access is enabled.")
    token_input.add_argument("--model-token-stdin", action="store_true",
                             help="Supply one private API-key line from stdin if personal API-key access is enabled.")
    for operation, help_text in (
        ("status", "Read the current status of a submitted evaluation."),
        ("wait", "Wait for an existing evaluation; never enqueue another run."),
        ("cancel", "Cancel an owned evaluation; running processes stop before cancellation completes."),
    ):
        remote_action = remote_sub.add_parser(operation, help=help_text)
        remote_action.add_argument("id", help="Evaluation UUID returned by submit.")
        if operation == "wait":
            publication_options(remote_action)
    logs = remote_sub.add_parser("logs", help="Download your sanitized harness stdout/stderr and coverage report.")
    logs.add_argument("id")
    logs.add_argument("--output", required=True, help="Private ZIP destination; raw operator logs are never downloaded.")
    diagnostic = remote_sub.add_parser("diagnostics", help="Read the owner's safe run diagnostics; never start a run.")
    diagnostic.add_argument("id", help="Evaluation UUID returned by submit.")
    diagnostic.add_argument("--output", help="Save the diagnostic JSON report with private file permissions.")
    for operation in ("artifacts", "sharing"):
        action = remote_sub.add_parser(operation, help="Inspect artifact downloads or sharing for an owned run.")
        action.add_argument("id")
    download = remote_sub.add_parser("download", help="Download the evaluated harness source with checksum verification.")
    download.add_argument("id")
    download.add_argument("--kind", choices=["harness"], default="harness")
    download.add_argument("--output", required=True)
    for operation in ("publish",):
        action = remote_sub.add_parser(operation, help="Publish historical harness source or add a source license.")
        action.add_argument("id")
        action.add_argument("--harness", action="store_true")
        if operation == "publish":
            action.add_argument("--license", help="Optional source license; leave unset unless explicitly requested. Preserves existing third-party notices.")
            action.add_argument("--confirm-source-reviewed", action="store_true",
                                help="Confirm review of the exact source bundle and responsibility for its public release; credential screening still applies.")
    return parser, commands
