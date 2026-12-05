from copy import deepcopy
import functools
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from regression_settings import REGRESSION_EXAMPLE_SETTINGS, install_temporary_hypothesis_storage

from hypothesis import given, strategies as st

from openrsi_space import journey
from openrsi_space.client import model_preflight, transport
from openrsi_space.common import OpenRSIError, write_json
from openrsi_space.compatibility import FUNDING_PROTOCOL
from openrsi_space.contracts import accounting
from openrsi_space.contracts.accounting import (
    base_pricing_schedule,
    model_prices,
    pricing_schedule,
)
from openrsi_space.contracts.model_equivalence import public_policy
from openrsi_space.contracts.model_registry import model_binding
from openrsi_space.contracts.results import PROTOCOL, digest
from openrsi_space.integrations.dungeness import local
from openrsi_space.runtime import launch


setUpModule = install_temporary_hypothesis_storage


FABLE_VERSIONS = ("5", "5.1", "5.2")
CLAUDE_PINNED_ROUTES = (
    ("claude-subscription", "claude-opus-5", "anthropic/claude-opus-5"),
    ("openrouter", "anthropic/claude-opus-5", "anthropic/claude-opus-5"),
    ("claude-subscription", "claude-opus-5-5", "anthropic/claude-opus-5.5"),
    ("anthropic", "claude-opus-5-5", "anthropic/claude-opus-5.5"),
    ("openrouter", "anthropic/claude-opus-5.5", "anthropic/claude-opus-5.5"),
)


@functools.lru_cache(maxsize=1)
def _pinned_pricing():
    return base_pricing_schedule()


def _resolved_pricing():
    with patch.object(accounting, "base_pricing_schedule", return_value=deepcopy(_pinned_pricing())):
        return pricing_schedule()


class ModelLaunchAndPricingTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        mode=st.sampled_from(("confirmed", "not-confirmed", "wrong-provider")),
        providers=st.sets(st.sampled_from(("openai", "anthropic")), max_size=2),
        disabled_flag=st.sampled_from((None, "", "0", "true", " 1")),
        token_suffix=st.integers(0, 10**9),
    )
    def test_osp_034_openrouter_inference_only_option_requires_operator_opt_in(self, mode, providers, disabled_flag, token_suffix):
        key = "TESTBED_OPENROUTER_INFERENCE_ONLY"
        if mode != "wrong-provider":
            providers = providers | {"openrouter"}
        flag = disabled_flag if mode == "not-confirmed" else "1"
        access = {provider: f"synthetic-token-{token_suffix}" for provider in providers}
        with patch.dict(os.environ):
            if flag is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = flag
            with local.temporary_environment(access) as (path, environment):
                values = dict(line.split("=", 1) for line in path.read_text().splitlines())
                self.assertNotIn(key, environment)

        expected = "1" if mode == "confirmed" else None
        self.assertEqual(values.get(key), expected)
        self.assertFalse(path.exists())
        self.assertEqual(access, {})

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        version=st.tuples(st.integers(1, 3), st.integers(0, 99), st.integers(0, 9)),
        toml=st.booleans(),
        probe=st.sampled_from(("matching", "different", "missing", "timeout", "nonzero")),
    )
    def test_osp_018_launcher_reports_the_agent_toolchain(self, version, toml, probe):
        expected = ".".join(map(str, version))
        different = f"{version[0]}.{version[1]}.{version[2] + 1}"
        observed = {"matching": expected, "different": different}.get(probe)
        result = SimpleNamespace(returncode=int(probe == "nonzero"),
                                 stdout=f"rustc {observed or expected} (test compiler)")
        if probe == "missing":
            result = FileNotFoundError()
        elif probe == "timeout":
            result = launch.subprocess.TimeoutExpired("rustc", 10)
        def run_command(command, **_):
            if command == ["solver"]:
                return SimpleNamespace(returncode=0)
            self.assertEqual(command, ["rustc", "--version"])
            if isinstance(result, Exception):
                raise result
            return result

        filename, contents = ("rust-toolchain.toml", f'[toolchain]\nchannel = "{expected}"\n') if toml else (
            "rust-toolchain", expected + "\n")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / filename).write_text(contents, encoding="utf-8")
            task, execution = root / "task.json", root / "execution.json"
            write_json(task, {"workspace": temporary, "instruction": "Research."})
            write_json(execution, {"entrypoint": ["solver"]})
            with (
                patch.object(launch.subprocess, "run", side_effect=run_command) as run,
                patch("builtins.print"),
            ):
                self.assertEqual(launch.launch(task, execution), 0)
                solver = run.call_args
                assigned = json.loads(Path(solver.kwargs["env"]["OPENRSI_TASK"]).read_text())
            self.assertEqual(assigned.get("local_toolchain"), {
                "tool": "rustc", "required_version": expected, "observed_version": observed,
                "status": "available" if probe == "matching" else "unavailable",
            })
            self.assertEqual(run.call_count, 2)
            compiler = run.call_args_list[0]
            self.assertEqual(compiler.kwargs["env"]["RUSTUP_TOOLCHAIN"], expected)
            self.assertEqual(compiler.kwargs["env"]["RUSTUP_AUTO_INSTALL"], "0")
            self.assertEqual(solver.args[0], ["solver"])
            self.assertEqual(json.loads(task.read_text()), {"workspace": temporary, "instruction": "Research."})
            if probe != "matching":
                self.assertIn("Use evaluate for compilation and scoring", assigned["instruction"])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        now=st.integers(1_000_000, 2_000_000_000),
        quarters=st.one_of(st.none(), st.integers(-40, 14_400)),
        supplied=st.booleans(),
        earlier=st.integers(1, 60),
    )
    def test_osp_029_direct_launch_sets_deadline_and_preserves_injected_one(self, now, quarters, supplied, earlier):
        deadline = "DUNGENESS_AGENT_DEADLINE_EPOCH"
        timeout = "DUNGENESS_AGENT_TIMEOUT_SEC"
        injected = {deadline: str(now - earlier), timeout: str(earlier)} if supplied else {}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task, execution = root / "task.json", root / "execution.json"
            document = {"workspace": temporary}
            if quarters is not None:
                document["remaining_seconds"] = quarters / 4
            write_json(task, document)
            write_json(execution, {"entrypoint": ["solver"]})
            with (
                patch.dict(os.environ, injected, clear=True),
                patch.object(launch.time, "time", return_value=float(now)),
                patch.object(launch.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
            ):
                self.assertEqual(launch.launch(task, execution), 0)
                environment = run.call_args.kwargs["env"]
        observed = {key: environment[key] for key in (deadline, timeout) if key in environment}
        if not supplied and quarters is not None:
            remaining = max(0, quarters) / 4
            self.assertEqual(observed, {deadline: str(now + remaining), timeout: str(int(remaining))})
        else:
            self.assertEqual(observed, injected)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        version=st.sampled_from(FABLE_VERSIONS),
        provider=st.sampled_from(("claude-subscription", "anthropic")),
        effort=st.sampled_from(("low", "medium", "high", "xhigh", "max")),
        unknown_minor=st.integers(3, 99),
    )
    def test_osp_046_exact_fable_route_qualifies_for_funded_verification(self, version, provider, effort, unknown_minor):
        local_model = {"provider": provider, "name": f"claude-fable-{version.replace('.', '-')}"}
        remote = {"provider": "openrouter", "name": f"anthropic/claude-fable-{version}"}
        policy = public_policy()
        matching = [group["remote"] for group in policy["equivalences"] if local_model in group["local"]]
        self.assertEqual(matching, [remote])
        funded = {"protocol": FUNDING_PROTOCOL, "enabled": True, "providers": ["openrouter"],
                  "model_selection": "solver", "local_evidence_models": policy}
        local_model = {**local_model, "reasoning_effort": effort}
        remote = {**remote, "reasoning_effort": effort}
        unknown = {**local_model, "name": f"claude-fable-5-{unknown_minor}"}
        schedule = _resolved_pricing()
        with (
            patch.object(transport, "endpoint", return_value="https://offline.invalid"),
            patch.object(transport, "fetch", return_value=json.dumps(funded)) as fetch,
        ):
            self.assertEqual(model_preflight.check([local_model], schedule), [remote])
            self.assertEqual(model_binding([local_model]), model_binding([remote]))
            with self.assertRaisesRegex(OpenRSIError, "No supported remote equivalent"):
                model_preflight.check([unknown], schedule)
        fetch.assert_called_once_with("https://offline.invalid/public/funding-policy", None, limit=65536, timeout=10)
        for other in (candidate for candidate in FABLE_VERSIONS if candidate != version):
            self.assertNotEqual(model_binding([local_model]),
                                model_binding([{**remote, "name": f"anthropic/claude-fable-{other}"}]))
        changed_effort = "high" if effort == "low" else "low"
        self.assertNotEqual(model_binding([local_model]), model_binding([{**remote, "reasoning_effort": changed_effort}]))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        view=st.sampled_from(("local", "station", "overview", "harness", "remote")),
        allowance=st.sampled_from(("available", "paused", "missing")),
        spent_cents=st.integers(0, 99_999),
        remaining_cents=st.integers(0, 99_999),
        unused_cents=st.integers(0, 99_999),
    )
    def test_osp_047_account_allowance_is_visible_across_research_views(
        self, view, allowance, spent_cents, remaining_cents, unused_cents,
    ):
        origin, bearer = "https://offline.invalid", "fixture-account"
        identity = "f46fa5f6-b4b8-4c23-9711-baa08eb90023"
        spent, remaining = spent_cents / 100, remaining_cents / 100
        limit = (remaining_cents + unused_cents) / 100
        paused = allowance == "paused"
        funding = {"mode": "platform", "halted": paused,
                   "allowance": {"unit": "usd_equivalent", "window_seconds": 86400,
                                 "limit": limit, "remaining": remaining}}
        request = {"request_id": identity, "source": {"digest": "source"},
                   "evaluation": {"max_model_credits": 1_000}, "problem_set": [],
                   "judge": {"policies": {}}, "pricing": {}}
        live = {"protocol": PROTOCOL, "evaluation_id": identity, "request_id": identity,
                "source_digest": "source", "evaluation_config_digest": digest(request["evaluation"]),
                "problem_set_digest": digest([]), "policies_digest": digest({}), "pricing_digest": digest({}),
                "status": "running", "progress": {"usage": {"budget_usd": spent}}}

        def response(base, path, token):
            self.assertEqual((base, token), (origin, bearer))
            if path == f"/evaluations/{identity}":
                return json.dumps(live)
            self.assertEqual(path, "/funding")
            if allowance == "missing":
                raise OSError("offline fixture")
            return json.dumps(funding)

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            local_record = state / "local/run-one/run.json"
            session = state / "remote/evaluations" / identity / "session.json"
            write_json(local_record, {"status": "failed", "usage": {"normalized_usd": spent},
                               "harness": {"id": "fixture-harness", "version": "a" * 64}})
            write_json(session, {"base": origin, "request": request})
            views = {"local": {"local_run": local_record}, "station": {"station": True}, "overview": {},
                     "harness": {"harness": "fixture-harness"}, "remote": {"evaluation": identity}}
            with (
                patch.object(transport, "endpoint", return_value=origin),
                patch.object(transport, "solver_token", return_value=bearer),
                patch.object(transport, "solver_fetch", side_effect=response) as fetch,
            ):
                result = journey.status(state, **views[view])
        expected = {"status": "unavailable"} if allowance == "missing" else {
            "status": "available", "limit": limit, "remaining": remaining, "halted": paused,
        }
        self.assertEqual(result.get("daily_allowance"), expected)
        self.assertEqual([call.args[1] for call in fetch.call_args_list],
                         ([f"/evaluations/{identity}"] if view == "remote" else []) + ["/funding"])
        self.assertEqual(result["card"].count("Account allowance"), 1)
        self.assertEqual("Remote funding paused" in result["card"], paused)
        self.assertNotIn(bearer, result["card"])
        if view == "local":
            self.assertEqual(result["execution"], "failed")
            self.assertEqual(result["usage"]["normalized_usd"], spent)
        elif view == "remote":
            self.assertEqual(result["execution"], "running")
            self.assertEqual(result["usage"]["budget_usd"], spent)
        else:
            self.assertEqual(result["availability"], "station")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(route=st.sampled_from(CLAUDE_PINNED_ROUTES), unknown=st.integers(6, 99))
    def test_osp_054_advertised_claude_routes_have_pinned_prices(self, route, unknown):
        provider, name, canonical = route
        model = {"provider": provider, "name": name}
        pinned = deepcopy(_pinned_pricing())
        resolved = _resolved_pricing()
        entries = [entry for entry in pinned["entries"]
                   if entry["provider"] == provider and name in entry["request_models"]]
        self.assertEqual(len(entries), 1, f"expected one pinned pricing row for {provider}/{name}")
        self.assertEqual(model_prices(model, resolved), entries[0])
        self.assertEqual(entries[0]["upstream_id"], canonical)
        self.assertGreater(entries[0]["output_per_mtok"], 0)
        with self.assertRaisesRegex(OpenRSIError, "absent from the pinned credit pricing schedule"):
            model_prices({**model, "name": f"{name}-{unknown}"}, resolved)
