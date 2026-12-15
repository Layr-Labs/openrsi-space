"""Regression tests for client behavior and API contracts."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
from decimal import Decimal
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import string
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError

from hypothesis import example, given, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir

from harness_fixture import create_harness, evaluation
from openrsi_space.cli import build_parser, remote_command
from openrsi_space.client import (
    evaluations, funding, local_check, local_evidence, source_limits, state, transport,
)
from openrsi_space.client.configuration import evaluation_config
from openrsi_space.client.evaluations import request_body
from openrsi_space.client.transport import HTTPFailure
from openrsi_space.common import (
    OpenRSIError, canonical, digest_files, open_bundle, read_json, snapshot_directory, write_json,
)
from openrsi_space.compatibility import EVIDENCE_PROTOCOL, image_source, state_directory
from openrsi_space.contracts.accounting import credits, model_prices, pricing_schedule
from openrsi_space.contracts.harness_summary import (
    DESCRIPTION_LIMIT,
    DESCRIPTION_WORD_LIMIT,
    public_summary,
    summary_error,
)
from openrsi_space.contracts.history_diagnostics import history_rejection
from openrsi_space.contracts.local_evidence import validate_exchanges
from openrsi_space.contracts.model_equivalence import public_policy
from openrsi_space.contracts.model_registry import BY_ROUTE, model_binding
from openrsi_space.contracts.results import digest
from openrsi_space.credentials import PLATFORM_GRANT, RETIRED_PROVIDERS, TOKEN_HEADER
from openrsi_space.integrations.dungeness import local
from openrsi_space.integrations.dungeness.diagnostics import summarize
from openrsi_space.progress import progress_line
from openrsi_space.publication import SOURCE_LICENSES
import test_local_check
from test_model_registry import policy


REGRESSION_EXAMPLE_SETTINGS = settings(derandomize=True, deadline=None, max_examples=50, database=None)


def setUpModule():
    # Hypothesis caches constants and Unicode data even with the example database disabled.
    storage = tempfile.TemporaryDirectory(prefix="openrsi-hypothesis-")
    unittest.addModuleCleanup(storage.cleanup)
    set_hypothesis_home_dir(storage.name)
    unittest.addModuleCleanup(set_hypothesis_home_dir, None)


WORDS = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=12)
ACTIVE_MODEL_ROUTES = sorted(route for route in BY_ROUTE if route[0] not in RETIRED_PROVIDERS)


class RunSetupAndReportingRegressions(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        route=st.sampled_from(ACTIVE_MODEL_ROUTES),
        effort=st.sampled_from(("low", "medium", "high", "xhigh", "max")),
        case=st.sampled_from((
            "enabled", "disabled", "not-funded", "restricted-allowed", "restricted-denied",
            "malformed", "missing-pricing", "unregistered", "local-only",
        )),
    )
    def test_osp_006_model_readiness_before_local_build(self, route, effort, case):
        provider, name = route
        canonical = BY_ROUTE[route].canonical_id
        model = {"provider": provider, "name": name, "reasoning_effort": effort}
        schedule = pricing_schedule()
        self.assertEqual(model_prices(model, schedule)["upstream_id"], canonical)
        self.assertEqual(model_binding([model]), [("openrouter", canonical, effort)])

        funding = policy()
        rejection = None
        if case == "disabled":
            funding["enabled"] = False
            rejection = "Remote funding is unavailable"
        elif case == "not-funded":
            funding["providers"] = ["anthropic"]
            rejection = "Remote funding is unavailable"
        elif case == "restricted-allowed":
            funding.update(model_selection="restricted", models=[{"provider": "openrouter", "name": canonical}])
        elif case == "restricted-denied":
            funding.update(model_selection="restricted", models=[{"provider": "openrouter", "name": canonical + "-other"}])
            rejection = "does not fund the selected model"
        elif case == "malformed":
            funding["local_evidence_models"] = {"equivalences": None}
            rejection = "Cannot validate the evaluator model policy"
        elif case == "missing-pricing":
            schedule = {"entries": []}
            rejection = "has no reference pricing"
        elif case == "unregistered":
            provider, name = "unregistered", name
            rejection = "No supported remote equivalent"
        elif case == "local-only":
            funding["enabled"] = False

        from openrsi_space.challenge.catalog import get_problem
        parser, _ = build_parser()
        extra = ["--local-only"] if case == "local-only" else []
        replies = [json.dumps(funding), json.dumps({"problems": [get_problem("ecdsa.fail")]})]
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("openrsi_space.client.model_preflight.transport.endpoint", return_value="https://offline.invalid"),
            patch("openrsi_space.client.model_preflight.transport.fetch", side_effect=replies) as fetch,
            patch.object(local, "pricing_schedule", return_value=schedule),
            patch("openrsi_space.integrations.dungeness.managed_runtime.resolve") as resolve,
            patch.object(local, "prepare", return_value={}) as prepare,
            patch.object(local, "credential_input") as credentials,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            state = Path(temporary)
            args = parser.parse_args([
                "local", "run", str(state / "harness"), "--provider", provider, "--model", name,
                "--budget", "1", "--reasoning-effort", effort, "--prepare-only", *extra,
            ])
            if rejection is not None:
                with self.assertRaisesRegex(OpenRSIError, rejection):
                    local.run(args, state)
                resolve.assert_not_called()
                prepare.assert_not_called()
            else:
                self.assertEqual(local.run(args, state), 0)
                resolve.assert_called_once()
                prepare.assert_called_once()
            credentials.assert_not_called()
            if case in {"local-only", "missing-pricing", "unregistered"}:
                fetch.assert_not_called()
            elif rejection is None:
                self.assertEqual(fetch.call_count, 2)
                fetch.assert_any_call("https://offline.invalid/public/funding-policy", None,
                                      limit=65536, timeout=10)
                fetch.assert_called_with("https://offline.invalid/public/problems", None,
                                         limit=2 * 1024 * 1024, timeout=10)
            else:
                fetch.assert_called_once_with("https://offline.invalid/public/funding-policy", None,
                                              limit=65536, timeout=10)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        upstream=st.booleans(),
        location=st.sampled_from(("input", "messages", "system")),
        item_index=st.integers(min_value=0, max_value=999_999),
        block_index=st.integers(min_value=0, max_value=999_999),
        rule=st.sampled_from(("unknown_field", "expected_object", "unsupported_content_type")),
        block=st.sampled_from(("input_text", "input_image", "thinking")),
        request_id=st.binary(min_size=8, max_size=16).map(bytes.hex),
        marker=WORDS.map(lambda word: f"private-canary-{word}"),
    )
    def test_osp_007_gateway_diagnostics_keep_only_safe_history_fields(
        self, upstream, location, item_index, block_index, rule, block, request_id, marker,
    ):
        structural = {
            "code": "conversation_history_rejected",
            "path": f"{location}[{item_index}].content[{block_index}].type",
            "location": location,
            "item_index": item_index,
            "block_index": block_index,
            "item_type": "message",
            "block_type": block,
            "validation_rule": rule,
            "upstream_request_sent": upstream,
        }
        details = {**structural, "message": marker, "signature": marker, "reasoning": marker}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            record.write_text(json.dumps({"data": {"status": "running"}}))
            events = root / "usage" / "events.jsonl"
            events.parent.mkdir()
            events.write_text(json.dumps({
                "kind": "gateway.model_request_rejected",
                "request_id": request_id,
                "data": details,
            }) + "\n")
            report = summarize(record)
        rejected = [finding for finding in report["diagnostics"]
                    if finding["code"] == structural["code"]]
        self.assertEqual(len(rejected), 1)
        finding = rejected[0]
        self.assertEqual(finding.get("request_id"), request_id)
        self.assertEqual(finding.get("validation_rule"), rule)
        self.assertEqual(finding.get("stage"), "upstream" if upstream else "model_admission")
        self.assertNotIn(marker, json.dumps(report))

        projected = history_rejection(details, request_id)
        self.assertNotIn(marker, json.dumps(projected))
        unsafe = history_rejection({
            **details, "path": f"{location}[{item_index}].{marker}", "validation_rule": marker,
        }, marker)
        self.assertTrue({"path", "validation_rule", "request_id"}.isdisjoint(unsafe))
        self.assertNotIn(marker, json.dumps(unsafe))
        self.assertEqual({key: projected.get(key) for key in structural}, structural)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        funded=st.booleans(),
        license_name=st.one_of(st.none(), st.sampled_from(sorted(SOURCE_LICENSES))),
    )
    def test_osp_013_public_run_listing_notice_precedes_submission_setup(self, funded, license_name):
        parser, _ = build_parser()
        flags = ["--platform-funded"] if funded else []
        if license_name is not None:
            flags += ["--source-license", license_name]
        args = parser.parse_args(["remote", "submit", "harness", *flags])
        errors = io.StringIO()

        def stop_before_preflight(*_args, **_kwargs):
            notice = errors.getvalue()
            listing = "Every remote run, including unsuccessful runs, is listed publicly under your username."
            screening = "Harness source will be PUBLIC after this run stops and publication screening passes."
            self.assertIn(listing, notice)
            self.assertIn(screening, notice)
            self.assertLess(notice.index(listing), notice.index(screening))
            self.assertIn("Traces are retained internally.", notice)
            raise OpenRSIError("stop before submission setup")

        with (
            patch("openrsi_space.client.evaluations.RemoteClient") as factory,
            patch("openrsi_space.client.configuration.evaluation_config", side_effect=stop_before_preflight),
            patch("openrsi_space.cli.commands.model_access_input") as credential,
            patch("sys.stdin", io.StringIO()),
            redirect_stderr(errors),
        ):
            with self.assertRaisesRegex(OpenRSIError, "stop before submission setup"):
                remote_command(args, Path("."))
            factory.return_value.submit.assert_not_called()
            credential.assert_not_called()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        words=st.lists(WORDS, min_size=2, max_size=8),
        newline=st.sampled_from(("\r\n", "\n", "\r")),
        indent=st.sampled_from((" ", "  ", "\t", " \t")),
        repeated=WORDS,
    )
    def test_osp_015_harness_summary_normalizes_layout_before_limits(self, words, newline, indent, repeated):
        canonical = " ".join(words)
        spaced = (indent + newline).join(words)
        text = {"description": indent + spaced + indent, "distinctive_features": [indent + "\t".join(words)]}
        expected = {"description": canonical, "distinctive_features": [canonical]}
        self.assertEqual(public_summary(text), expected)
        self.assertEqual(public_summary(expected), expected)

        # Use one letter to check the word count without reaching the character limit.
        word = repeated[0]
        word_boundary = ("\t " + word) * DESCRIPTION_WORD_LIMIT
        self.assertIsNone(summary_error({"description": word_boundary, "distinctive_features": []}))
        self.assertEqual(
            summary_error({"description": word_boundary + " " + word, "distinctive_features": []}),
            "summary-too-many-words",
        )
        self.assertIsNone(summary_error({"description": word * DESCRIPTION_LIMIT, "distinctive_features": []}))
        self.assertEqual(
            summary_error({"description": word * (DESCRIPTION_LIMIT + 1), "distinctive_features": []}),
            "summary-text-too-long",
        )

    @REGRESSION_EXAMPLE_SETTINGS
    @given(paragraphs=st.lists(st.lists(WORDS, min_size=1, max_size=8), min_size=2, max_size=4))
    def test_osp_035_harness_summary_keeps_description_paragraphs(self, paragraphs):
        description = "\n\n".join(" ".join(words) for words in paragraphs)
        value = {"description": description, "distinctive_features": []}
        self.assertIsNone(summary_error(value))
        self.assertEqual(public_summary(value), value)
        self.assertEqual(
            summary_error({**value, "distinctive_features": ["One feature.\n\nSecond paragraph."]}),
            "disallowed-summary-format",
        )

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        settled_millionths=st.integers(min_value=0, max_value=100_000_000),
        cap_cents=st.integers(min_value=1, max_value=10_000),
        amount_field=st.sampled_from(("normalized_model_credits", "budget_usd")),
    )
    def test_osp_038_remote_progress_labels_unsettled_spend(self, settled_millionths, cap_cents, amount_field):
        subtotal = settled_millionths / 1_000_000
        cap = cap_cents / 100
        amount = f"model budget: ${subtotal:.6f} / ${cap:g}"
        for state, qualifier in (
            ("settled", ""),
            ("pending", " settled; model request pending"),
            ("incomplete", " settled; total unknown (missing usage)"),
        ):
            result = {"status": "running", "progress": {
                "schema_version": 1, "max_model_credits": cap,
                "usage": {amount_field: subtotal, "accounting_state": state},
            }}
            self.assertIn(amount + qualifier, progress_line(result).split(" | "))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        seconds=st.integers(min_value=1, max_value=86_400),
        saved_seconds=st.integers(min_value=1, max_value=86_400),
        command=st.sampled_from((("local", "run"), ("remote", "submit"))),
    )
    def test_osp_041_default_explicit_and_saved_run_duration(self, seconds, saved_seconds, command):
        parser, _ = build_parser()
        flags = [
            *command, "harness", "--provider", "openai", "--model", "gpt-5.6-sol", "--budget", "20",
        ]
        implicit = parser.parse_args(flags)
        explicit = parser.parse_args([*flags, "--max-seconds", str(seconds)])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evaluation.json"
            for args, expected in ((implicit, 10_800), (explicit, seconds)):
                options = {key: getattr(args, key) for key in ("provider", "model", "budget", "max_seconds")
                           if getattr(args, key) is not None}
                self.assertEqual(evaluation_config(path, options)["limits"]["max_seconds"], expected)
                self.assertFalse(path.exists())

            saved = evaluation()
            saved["limits"]["max_seconds"] = saved_seconds
            original = json.dumps(saved)
            path.write_text(original)
            self.assertEqual(evaluation_config(path)["limits"]["max_seconds"], saved_seconds)
            self.assertEqual(evaluation_config(path, {"max_seconds": seconds})["limits"]["max_seconds"], seconds)
            self.assertEqual(path.read_text(), original)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        partitions=st.tuples(*(st.integers(min_value=0, max_value=1_000_000) for _ in range(5))),
        short_rate=st.decimals(min_value=0, max_value=100, places=3),
        hour_premium=st.decimals(min_value="0.001", max_value=100, places=3),
        other_rates=st.tuples(*(st.decimals(min_value=0, max_value=100, places=3) for _ in range(3))),
    )
    def test_osp_062_claude_cache_write_duration_is_priced_once(self, partitions, short_rate, hour_premium, other_rates):
        uncached, output, read, short, hour = partitions
        input_rate, output_rate, read_rate = other_rates
        hour_rate = short_rate + hour_premium
        model = {"provider": "anthropic", "name": "synthetic-claude"}
        schedule = {"entries": [{
            "provider": model["provider"], "request_models": [model["name"]],
            "input_per_mtok": input_rate, "output_per_mtok": output_rate,
            "cached_read_per_mtok": read_rate, "cache_write_per_mtok": short_rate,
            "cache_write_1h_per_mtok": hour_rate,
        }]}
        usage = {
            "input_tokens": uncached + read + short + hour,
            "output_tokens": output,
            "cached_read_tokens": read,
            "cache_write_tokens": short + hour,
        }
        non_write = uncached * input_rate + output * output_rate + read * read_rate
        expected = (non_write + short * short_rate + hour * hour_rate) / Decimal(1_000_000)
        self.assertEqual(credits({**usage, "cache_write_1h_tokens": hour}, model, schedule), expected)
        if short + hour:
            with self.assertRaisesRegex(OpenRSIError, "Cache-duration usage is missing"):
                credits(usage, model, schedule)
        else:
            self.assertEqual(credits(usage, model, schedule), expected)


CENTS = st.integers(min_value=1, max_value=10_000)
JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers(-100, 100) | st.text(max_size=12)
    | st.floats(width=32, allow_nan=False, allow_infinity=False),
    lambda children: st.lists(children, max_size=3)
    | st.dictionaries(st.text(max_size=8), children, max_size=3),
    max_leaves=8,
)
LOCAL_ROUTES = tuple(
    (local, group["remote"])
    for group in public_policy()["equivalences"]
    for local in group["local"]
)
TRIAL_COUNTER = {
    "completed": "n_completed_trials",
    "failed": "n_errored_trials",
    "cancelled": "n_cancelled_trials",
}
TRIAL_STATUS = st.sampled_from((*TRIAL_COUNTER, "running", "prepared"))


@contextmanager
def _readiness_fixture():
    fixture = test_local_check.LocalCheckTests()
    try:
        with patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())):
            fixture.setUp()
        try:
            fixture.record["data"]["configuration"]["repository"] = {"commit": "1" * 40}
            yield fixture
        finally:
            fixture.tearDown()
    finally:
        if not fixture.doCleanups():
            raise AssertionError("Readiness fixture cleanup failed")


def _evidence_exchange(model, *, index=0, status="success", tokens=1, **accounting):
    route = {"provider": model["provider"], "model": model["name"]}
    entries = [
        ("model.request", {"request": {"prompt": "Example"}}),
        ("model.response", {"response": {"text": "Example response"}}),
        ("model.accounting", {"status": status, "accounting_method": "gateway",
                              "total_tokens": tokens, "normalized_usd": 0, **accounting}),
    ]
    return [
        {"kind": kind, "request_id": f"call-{index}", "sequence": 3 * index + sequence,
         "data": {**route, **data}}
        for sequence, (kind, data) in enumerate(entries)
    ]


class LocalEvidenceExportAndValidationRegressions(unittest.TestCase):
    @contextmanager
    def assert_accepted(self, description):
        try:
            yield
        except (OpenRSIError, ValueError) as error:
            self.fail(f"{description}: {error}")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        order=st.permutations(((0, "success"), (0, "provider_error"),
                               (1, "success"), (1, "provider_error"))),
        successful_tokens=st.integers(1, 3),
        error_tokens=st.integers(0, 3),
        invalid=st.sampled_from(("no success", "zero success", "negative error", "unsettled")),
    )
    def test_osp_003_settled_errors_can_accompany_success(self, order, successful_tokens,
                                                         error_tokens, invalid):
        models = [{"provider": "openai", "name": "gpt-5.6-sol"},
                  {"provider": "anthropic", "name": "claude-opus-5"}]
        events = [
            event
            for index, (route, status) in enumerate(order)
            for event in _evidence_exchange(models[route], index=index, status=status,
                                           tokens=successful_tokens if status == "success" else error_tokens)
        ]
        with self.assert_accepted("Settled errors can accompany successful exchanges"):
            calls = validate_exchanges(events, models)
        self.assertEqual([call["model.accounting"]["status"] for call in calls.values()],
                         [status for _, status in order])

        broken = deepcopy(events)
        success = 3 * order.index((0, "success")) + 2
        rejected = 3 * order.index((0, "provider_error")) + 2
        if invalid == "no success":
            broken[success]["data"].update(status="provider_error", total_tokens=0)
        elif invalid == "zero success":
            broken[success]["data"]["total_tokens"] = 0
        elif invalid == "negative error":
            broken[rejected]["data"]["total_tokens"] = -1
        else:
            broken[rejected]["data"]["normalized_usd"] = None
        with self.assertRaises(OpenRSIError):
            validate_exchanges(broken, models)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(field=st.sampled_from(("status", "provider", "model")), value=JSON_VALUES)
    @example(field="status", value=[])
    @example(field="provider", value={})
    @example(field="model", value=[{"nested": False}])
    def test_osp_004_malformed_accounting_reports_validation_failure(self, field, value):
        model = {"provider": "openai", "name": "gpt-5.6-sol"}
        events = _evidence_exchange(model)
        self.assertEqual(len(validate_exchanges(events, [model])), 1)
        if value == events[-1]["data"][field]:
            return

        events[-1]["data"][field] = value
        try:
            with self.assertRaises(OpenRSIError):
                validate_exchanges(events, [model])
        except TypeError as error:
            self.fail(f"Malformed accounting {field} escaped as TypeError: {error}")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        changed=st.sampled_from((None, "source", "evaluation", "context", "endpoint")),
        lookup=st.sampled_from(("found", "missing", "failure")),
        nonce=st.integers(1, 100),
    )
    @example(changed=None, lookup="missing", nonce=1)
    @example(changed="evaluation", lookup="found", nonce=1)
    def test_osp_011_retries_reuse_only_their_retained_evidence(self, changed, lookup, nonce):
        with _readiness_fixture() as fixture:
            body = fixture.body
            base = fixture.base
            saved_reference = digest({"saved": nonce})
            saved = {**body, "local_evidence": saved_reference}
            pending = digest({"base": base, "body": saved})
            write_json(fixture.state / "remote/pending" / f"{pending}.json",
                       {**saved, "request_id": "saved-operation"})
            if changed == "source":
                body["source"] = {**body["source"], "digest": digest({"different": nonce})}
            elif changed == "evaluation":
                body["evaluation"] = {**body["evaluation"], "max_model_credits": nonce + 20}
            elif changed == "context":
                body["context"] = {"kind": "changed", "nonce": nonce}
            elif changed == "endpoint":
                base = "https://other.example.test"

            client = SimpleNamespace(state=fixture.state, base=base, bearer="synthetic")
            document = {"test_evidence": nonce}
            reference = digest(document)
            binding = {"protocol": EVIDENCE_PROTOCOL, "digest": reference, "private": True}
            lookup_path = f"/local-evidence/{reference}"

            def fetch(_base, route, _bearer, *, document=None):
                if route == lookup_path and lookup != "found":
                    raise HTTPFailure(404 if lookup == "missing" else 503)
                return json.dumps(binding)

            check = {"record_path": str(fixture.path)}
            with (patch.object(local_evidence, "bundle", return_value=document) as export,
                  patch("openrsi_space.client.transport.solver_fetch", side_effect=fetch) as network,
                  redirect_stderr(io.StringIO())):
                if changed is not None and lookup == "failure":
                    with self.assertRaises(HTTPFailure) as raised:
                        local_evidence.attach(client, body, check)
                    self.assertEqual(raised.exception.status, 503)
                    self.assertNotIn("local_evidence", body)
                else:
                    local_evidence.attach(client, body, check)
                    self.assertEqual(body["local_evidence"],
                                     saved_reference if changed is None else reference)

            if changed is None:
                export.assert_not_called()
                network.assert_not_called()
            else:
                export.assert_called_once_with(str(fixture.path), body)
                expected = [((base, lookup_path, "synthetic"), {})]
                if lookup == "missing":
                    expected.append(((base, "/local-evidence", "synthetic"), {"document": document}))
                self.assertEqual([tuple(call) for call in network.call_args_list], expected)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        status=TRIAL_STATUS,
        wrapper=TRIAL_STATUS,
        count=st.integers(0, 3),
        active=st.sampled_from((None, "n_running_trials", "n_pending_trials")),
        accounting=st.sampled_from(("settled", "unknown")),
        missing=st.sampled_from((None, "model.request", "model.response", "model.accounting")),
        recorded_count=st.integers(0, 3),
    )
    @example(status="failed", wrapper="completed", count=1, active=None, accounting="settled",
             missing=None, recorded_count=1)
    @example(status="completed", wrapper="cancelled", count=1, active=None, accounting="settled",
             missing=None, recorded_count=1)
    def test_osp_020_terminal_trials_can_export_complete_evidence(self, status, wrapper, count,
                                                                  active, accounting, missing,
                                                                  recorded_count):
        with _readiness_fixture() as fixture:
            data = fixture.record["data"]
            data["status"] = status
            data["execution"]["stats"] = {TRIAL_COUNTER.get(status, "n_completed_trials"): count}
            if active:
                data["execution"]["stats"][active] = 1
            data["usage"].update(model_requests=recorded_count, model_accounting_state=accounting)
            fixture.save()

            metadata = fixture.path.with_name("run.json")
            write_json(metadata, {**read_json(metadata), "status": wrapper,
                                  "exit_code": 0 if wrapper == "completed" else 1})
            if missing:
                events = (event for event in fixture.exchanges(fixture.event) if event["kind"] != missing)
                (fixture.path.parent / "usage/events.jsonl").write_text(
                    "".join(json.dumps(event) + "\n" for event in events))
            eligible = (status in TRIAL_COUNTER and wrapper in TRIAL_COUNTER and count > 0
                        and active is None and accounting == "settled" and missing is None
                        and recorded_count == 1)
            if eligible:
                expected = next(value for value in ("failed", "cancelled", "completed")
                                if value in (status, wrapper))
                with self.assert_accepted("An ended trial with complete accounting can export evidence"):
                    document = local_evidence.bundle(metadata, fixture.body)
                self.assertEqual(document["status"], expected)
            else:
                with self.assertRaises(OpenRSIError):
                    fixture.check(local_run=metadata)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        cap=CENTS | st.sampled_from((None, "missing", 0, -1, True, "2", {})),
        spend=st.integers(0, 10_000),
        edited=CENTS,
        requested=CENTS,
    )
    @example(cap=201, spend=0, edited=100, requested=201)
    @example(cap=200, spend=200, edited=1000, requested=201)
    @example(cap="missing", spend=0, edited=100, requested=100)
    def test_osp_023_recorded_cap_controls_readiness(self, cap, spend, edited, requested):
        with _readiness_fixture() as fixture:
            limits = fixture.record["data"]["configuration"]["resolved"]["limits"]
            valid_cap = type(cap) is int and cap > 0
            if cap == "missing":
                limits.pop("max_usd")
            else:
                limits["max_usd"] = cap / 100 if valid_cap else cap
            fixture.event["data"]["normalized_usd"] = spend / 100
            fixture.save()

            path = fixture.harness / "evaluation.json"
            write_json(path, {**read_json(path), "max_model_credits": edited / 100})
            fixture.body = request_body(fixture.harness, fixture.base,
                                        evaluation_overrides={"budget": requested / 100})
            if valid_cap and cap >= requested:
                with self.assert_accepted("The recorded cap covers the requested cap"):
                    bundle = local_evidence.bundle(fixture.path, fixture.body)
                self.assertEqual(bundle["local_budget_cap_usd"], cap / 100)
                self.assertEqual(bundle["events"][-1]["data"]["normalized_usd"], spend / 100)
            else:
                with self.assertRaisesRegex(OpenRSIError, "below the requested" if valid_cap else "valid positive finite"):
                    fixture.check(local_run=fixture.path)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        pair=st.sampled_from(LOCAL_ROUTES),
        effort=st.sampled_from(("", "low", "high")),
        change=st.sampled_from((None, "provider", "name", "reasoning")),
    )
    @example(pair=LOCAL_ROUTES[0], effort="high", change=None)
    def test_osp_030_exact_equivalence_keeps_the_local_route(self, pair, effort, change):
        local, remote = (dict(route) for route in pair)
        if effort:
            local["reasoning_effort"] = remote["reasoning_effort"] = effort
        if change == "provider":
            local["provider"] += "-other"
        elif change == "name":
            local["name"] += "-latest"
        elif change == "reasoning":
            remote["reasoning_effort"] = "low" if effort == "high" else "high"

        with _readiness_fixture() as fixture:
            fixture.body["evaluation"]["model"] = remote
            fixture.record["data"]["model"] = {
                "provider": local["provider"], "request_model": local["name"],
                "defaults": {"reasoning_effort": effort},
            }
            fixture.event["data"].update(provider=local["provider"], model=local["name"])
            fixture.save()
            if change is None:
                with self.assert_accepted("An exact equivalent route can export evidence"):
                    document = local_evidence.bundle(fixture.path, fixture.body)
                self.assertEqual(document["models"], [local])
                self.assertEqual([event["data"]["provider"] for event in document["events"]],
                                 [local["provider"]] * 3)
            else:
                with self.assertRaisesRegex(ValueError, "model or reasoning"):
                    local_evidence.bundle(fixture.path, fixture.body)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(payload=st.text(alphabet="é漢🙂", min_size=1, max_size=40))
    def test_osp_032_private_evidence_limit_counts_encoded_document(self, payload):
        self.assertEqual(local_evidence.MAX_BYTES, 192 * 1024 * 1024)
        with _readiness_fixture() as fixture:
            fixture.save()
            events = fixture.exchanges(fixture.event)
            events[1]["data"]["response"]["content"] = payload
            (fixture.path.parent / "usage/events.jsonl").write_text(
                "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))
            document = local_evidence.bundle(fixture.path, fixture.body)
            self.assertEqual(document["events"][1]["data"]["response"]["content"], payload)
            size = len(canonical(document))
            for limit in (size, size + 1):
                with patch.object(local_evidence, "MAX_BYTES", limit):
                    self.assertEqual(local_evidence.bundle(fixture.path, fixture.body), document)
            with patch.object(local_evidence, "MAX_BYTES", size - 1), self.assertRaises(OpenRSIError):
                local_evidence.bundle(fixture.path, fixture.body)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        billed=st.none() | st.integers(0, 10_000).map(lambda cents: cents / 100),
        source=st.sampled_from((None, "estimate", "openrouter_usage", "openrouter_generation")),
        estimate=st.integers(0, 10_000).map(lambda cents: cents / 100),
    )
    @example(billed=0, source="openrouter_usage", estimate=42)
    @example(billed=None, source="openrouter_generation", estimate=42)
    @example(billed=None, source=None, estimate=0)
    def test_osp_058_only_explicit_provider_cost_can_settle(self, billed, source, estimate):
        model = {"provider": "openrouter", "name": "example/model"}
        events = _evidence_exchange(model, normalized_usd=estimate)
        if billed is not None:
            events[-1]["data"]["billed_usd"] = billed
        if source is not None:
            events[-1]["data"]["billing_source"] = source
        if billed is not None and source in ("openrouter_usage", "openrouter_generation"):
            calls = validate_exchanges(events, [model])
            self.assertEqual(calls["call-0"]["model.accounting"]["billed_usd"], billed)
        else:
            with self.assertRaises(OpenRSIError):
                validate_exchanges(events, [model])


_FUNDING_ENDPOINT = 'https://verifier.example.invalid'
_FUNDING_BEARER = 'synthetic-funding-test'
_FUNDING_CLIENT_STATE = Path('/synthetic-funding-test')


def _funding_client():
    client = evaluations.RemoteClient.__new__(evaluations.RemoteClient)
    client.state = _FUNDING_CLIENT_STATE
    client.base = _FUNDING_ENDPOINT
    client.bearer = _FUNDING_BEARER
    return client


def _funding_body(cents):
    return {'evaluation': {
        'schema_version': 3,
        'model': {'provider': 'openrouter', 'name': 'openai/gpt-6-astra'},
        'llm_access': {'grant_id': PLATFORM_GRANT},
        'max_model_credits': float(Decimal(cents).scaleb(-2)),
        'limits': {'max_seconds': 10},
    }}


def _funding_reply(remaining, *, halted=False):
    return json.dumps({'mode': 'platform', 'halted': halted,
                       'allowance': {'unit': 'usd_equivalent', 'remaining': remaining}}).encode()


def _funding_http_failure(route, status, details):
    return HTTPError(_FUNDING_ENDPOINT + route, status, 'synthetic upstream rejection', {},
                     io.BytesIO(json.dumps(details).encode()))


class RemoteRunFundingAndAdmissionRegressions(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(delay=st.integers(0, 86_400), limit=st.integers(1000, 1_000_000),
           current=st.integers(1000, 1_000_000), requested=st.integers(1000, 1_000_000))
    def test_osp_012_funding_capacity_keeps_scoped_retry_delay(self, delay, limit, current, requested):
        for scope in ('account', 'global'):
            code = 'funding_allowance_exhausted'
            amounts = {'limit': limit, 'current': current, 'requested': requested}
            reply = {'code': code, 'scope': scope, 'retry_after_seconds': delay, **amounts}
            rejection = _funding_http_failure('/funding?budget=2.0', 429, reply)
            with patch.object(funding, 'pending_request', return_value=None), \
                    patch.object(transport.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = rejection
                with self.assertRaises(transport.HTTPFailure) as raised:
                    funding.preflight(_funding_client(), _funding_body(200))
            error = raised.exception
            expected = {'code': code, 'scope': scope, 'retry_after_seconds': delay}
            if scope == 'account':
                expected.update(amounts)
            self.assertEqual(error.details, expected)
            self.assertIn(f'retry_after_seconds={delay}', str(error))
            if scope == 'global':
                self.assertIn('separate from your account allowance', str(error))
                for field in amounts:
                    self.assertNotIn(f'{field}=', str(error))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(requested=st.integers(100, 100_000), shortfall=st.integers(1, 100_000),
           malformed=st.sampled_from([None, True, '2', -1, [], {}]))
    def test_osp_014_ineligible_new_run_stops_before_evidence(self, requested, shortfall, malformed):
        body = _funding_body(requested)
        remaining = float(Decimal(max(0, requested - shortfall)).scaleb(-2))
        client = _funding_client()
        for reply, message in (
            (_funding_reply(remaining), 'exceeds your available allowance'),
            (_funding_reply(None, halted=True), 'Platform funding is temporarily paused'),
            (_funding_reply(malformed), 'valid account funding allowance'),
            (b'{', 'valid account funding allowance'),
        ):
            with patch.dict('os.environ', {'GITHUB_ACTIONS': ''}), \
                    patch.object(evaluations, 'request_body', return_value=body), \
                    patch.object(funding, 'pending_request', return_value=None), \
                    patch.object(local_evidence, 'attach') as upload, \
                    patch.object(client, 'pending_path', side_effect=AssertionError('Unexpected admission')), \
                    patch.object(transport, 'solver_fetch', return_value=reply) as fetch:
                with self.assertRaisesRegex(OpenRSIError, message):
                    client.submit(client.state)
            budget = str(Decimal(str(body['evaluation']['max_model_credits'])))
            fetch.assert_called_once_with(client.base, f'/funding?budget={budget}', client.bearer)
            upload.assert_not_called()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(rejection=st.sampled_from([
        (400, 'local_evidence_not_private'),
        (429, 'local_evidence_rate_limit'),
        (503, 'credential_scanner_unavailable'),
    ]), phase_age=st.integers(0, 7200), marker=st.integers())
    def test_osp_025_upload_failure_and_setup_progress_distinguish_stages(self, rejection, phase_age, marker):
        status, code = rejection
        private_marker = f'private-upload-fixture-{marker}'
        client = _funding_client()
        failure = transport.HTTPFailure(status, {'code': code, 'error': private_marker})
        body = _funding_body(200)
        with redirect_stderr(io.StringIO()) as progress, \
                patch.object(local_check, 'pending_request', return_value=None), \
                patch.object(local_evidence, 'bundle', return_value={}), \
                patch.object(transport, 'solver_fetch',
                             side_effect=[transport.HTTPFailure(404), failure]) as fetch, \
                patch.object(state, 'private_json') as save:
            with self.assertRaises(transport.HTTPFailure) as raised:
                local_evidence.attach(client, body, {'record_path': 'synthetic-record'})
        self.assertIs(raised.exception, failure)
        self.assertIn('before evaluation submission', str(failure))
        self.assertNotIn('saved request', str(failure))
        self.assertNotIn(private_marker, str(failure))
        self.assertNotIn('local_evidence', body)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args, call(client.base, '/local-evidence', client.bearer, document={}))
        self.assertIn('no remote inference has started', progress.getvalue())
        self.assertIn('Uploading local-run evidence', progress.getvalue())
        self.assertEqual(save.call_count, 1)
        self.assertEqual(save.call_args.args[0], failure.diagnostic_path)
        diagnostic = save.call_args.args[1]
        self.assertEqual(diagnostic['operation'], 'local_evidence_upload')
        self.assertEqual(diagnostic['http_status'], status)
        self.assertIsNone(diagnostic['request_id'])
        self.assertEqual(diagnostic['details'], {'code': code})

        for phase, label in (
            ('local_evidence_review', 'reviewing local-run evidence'),
            ('source_review', 'reviewing harness source and local evidence'),
            ('image_review', 'reviewing built image'),
        ):
            line = progress_line({'status': 'building', 'progress': {
                'schema_version': 1, 'phase': phase, 'phase_elapsed_seconds': phase_age,
                'message': private_marker,
            }})
            minutes, seconds = divmod(phase_age, 60)
            self.assertIn(f' | {label} | phase {minutes}m {seconds:02d}s', line)
            self.assertIn('research model calls not started', line)
            self.assertNotIn(private_marker, line)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(code=st.sampled_from(['local_evidence_required', 'local_evidence_invalid',
                                 'local_evidence_mismatch']), marker=st.integers())
    def test_osp_033_admission_identifies_local_evidence_only_at_creation(self, code, marker):
        unknown = f'private-unrecognized-evidence-field-{marker}'
        for stage, field, expected_field in (
            ('creation', 'local_evidence', 'local_evidence'),
            ('creation', unknown, None),
            ('validation', 'local_evidence', None),
            ('readiness', 'local_evidence', None),
        ):
            failure = transport.HTTPFailure(403, {'code': code, 'stage': stage, 'field': field,
                                                  'expected': unknown, 'error': unknown})
            expected = {'code': code, 'stage': stage}
            if expected_field is not None:
                expected['field'] = expected_field
            self.assertEqual(failure.details, expected)
            self.assertNotIn(unknown, str(failure))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(delay=st.integers(0, 86_400), correlation_id=st.uuids(), marker=st.integers())
    def test_osp_036_structured_admission_keeps_safe_retry_guidance(self, delay, correlation_id, marker):
        unknown = f'private-upstream-diagnostics-{marker}'
        for status, code, stage, field, reason, expectation in (
            (400, 'submission_validation_rejected', 'validation',
             'evaluation.limits.max_seconds', 'time_limit', 'A positive integer max_seconds.'),
            (503, 'submission_readiness_rejected', 'readiness',
             'service', 'check_failed', None),
        ):
            expected = {'code': code, 'stage': stage, 'field': field, 'reason': reason,
                        'correlation_id': str(correlation_id), 'retry_after_seconds': delay}
            reply = {**expected, 'expected': unknown, 'error': unknown, 'debug': unknown}
            rejection = _funding_http_failure('/evaluations', status, reply)
            with patch.object(transport.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = rejection
                with self.assertRaises(transport.HTTPFailure) as raised:
                    transport.fetch(_FUNDING_ENDPOINT + '/evaluations', _FUNDING_BEARER)
            if expectation is not None:
                expected['expected'] = expectation
            self.assertEqual(raised.exception.details, expected)
            self.assertIn(f'retry_after_seconds={delay}', str(raised.exception))
            self.assertNotIn(unknown, str(raised.exception))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(distance=st.integers(1, 35), spare=st.integers(0, 100_000))
    def test_osp_049_funded_cap_floor_precedes_allowance_lookup(self, distance, spare):
        client = _funding_client()
        with redirect_stderr(io.StringIO()), \
                patch.object(funding, 'pending_request', return_value=None) as pending, \
                patch.object(transport, 'solver_fetch', return_value=_funding_reply(2)) as fetch:
            with self.assertRaisesRegex(OpenRSIError, r'Budget too low.*at least \$1'):
                funding.preflight(client, _funding_body(100 - distance))
        pending.assert_not_called()
        fetch.assert_not_called()

        for cents in (100, 100 + distance):
            body = _funding_body(cents)
            remaining = float(Decimal(cents + spare).scaleb(-2))
            with redirect_stderr(io.StringIO()), \
                    patch.object(funding, 'pending_request', return_value=None), \
                    patch.object(transport, 'solver_fetch', return_value=_funding_reply(remaining)) as fetch:
                funding.preflight(client, body)
            budget = body['evaluation']['max_model_credits']
            fetch.assert_called_once_with(client.base, f'/funding?budget={budget}', client.bearer)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(cap=st.integers(0, 99), marker=st.integers())
    def test_osp_063_minimum_budget_rejection_identifies_safe_cap_field(self, cap, marker):
        unknown = f'private-budget-fixture-{marker}'
        code = 'funding_budget_too_low'
        for stage in ('authorization', 'creation'):
            for field in ('evaluation.max_model_credits', unknown):
                reply = {'code': code, 'reason': code, 'stage': stage, 'field': field,
                         'requested': float(Decimal(cap).scaleb(-2)), 'error': unknown,
                         'expected': unknown}
                failure = transport.HTTPFailure(400, reply)
                expected = {'code': code, 'stage': stage, 'reason': code,
                            'expected': 'Remote budget cap of at least $1; actual spending may be lower.'}
                if field == 'evaluation.max_model_credits':
                    expected['field'] = field
                self.assertEqual(failure.details, expected)
                self.assertNotIn(unknown, str(failure))


class SourcePackagingAndTransportRegressions(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        locations=st.lists(
            st.tuples(st.integers(0, 9999), st.integers(1, 64 * 1024 * 1024)),
            min_size=1,
            max_size=14,
        ),
        rule=st.sampled_from(("source-screening-size-limit", "opaque-source-not-reviewable", "possible-credential")),
        marker=st.integers(0, 9999),
    )
    def test_osp_027_projects_only_approved_source_findings(self, locations, rule, marker):
        canary = f"synthetic-source-canary-{marker}"
        approved = [
            {"file_index": file_index, "line": line, "rule": rule}
            for file_index, line in locations
        ]
        supplied = [
            {"file_index": True, "line": 1, "rule": rule},
            {"file_index": 0, "line": 1, "rule": canary},
            *[{**finding, "path": canary, "value": canary} for finding in approved],
        ]
        error = transport.HTTPFailure(400, {
            "code": "source_not_publishable", "source_findings": supplied, "error": canary,
        })
        self.assertEqual(error.details, {
            "code": "source_not_publishable", "source_findings": approved[:8],
        })
        self.assertIn("file_index is zero-based", str(error))
        self.assertIn("line is one-based", str(error))
        self.assertNotIn(canary, str(error))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        expanded=st.integers(1, 100),
        archive=st.integers(1, 100),
    )
    def test_osp_037_identifies_source_limit_exceeded(self, expanded, archive):
        source_limits.check({"expanded_source_bytes": expanded, "archive_bytes": archive}, expanded, archive)
        source_limits.check(
            {"expanded_source_bytes": expanded - 1, "archive_bytes": archive - 1}, expanded, archive,
        )
        with self.assertRaisesRegex(OpenRSIError, rf"Expanded harness source is {expanded + 1} bytes; limit is {expanded}"):
            source_limits.check(
                {"expanded_source_bytes": expanded + 1, "archive_bytes": archive}, expanded, archive,
            )
        with self.assertRaisesRegex(OpenRSIError, rf"Harness ZIP is {archive + 1} bytes; archive limit is {archive}"):
            source_limits.check(
                {"expanded_source_bytes": expanded, "archive_bytes": archive + 1}, expanded, archive,
            )

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        outcome=st.sampled_from(("accepted", "refused", 301, 302, 303, 307, 308)),
        marker=st.integers(0, 9999),
    )
    def test_osp_042_limits_credential_transport_to_permitted_requests(self, outcome, marker):
        bearer = f"synthetic-solver-{marker}"
        provider = f"synthetic-provider-{marker}"
        endpoint = "http://fixture.invalid/evaluations" if outcome == "refused" else "https://fixture.invalid/evaluations"
        with patch.object(transport.urllib.request, "build_opener") as build_opener:
            opener = build_opener.return_value

            def respond(request, *, timeout):
                self.assertEqual(request.full_url, endpoint)
                self.assertEqual(request.get_header("Authorization"), f"Bearer {bearer}")
                self.assertEqual(request.get_header(TOKEN_HEADER.capitalize()), provider)
                if outcome == "accepted":
                    return io.BytesIO(b"fixture response")
                handler, = build_opener.call_args.args
                handler.redirect_request(
                    request, None, outcome, "Redirect", {}, "https://other-fixture.invalid/evaluations",
                )
                raise AssertionError("Expected the redirect handler to refuse the redirect")

            opener.open.side_effect = respond
            if outcome == "accepted":
                self.assertEqual(
                    transport.fetch(endpoint, bearer, document={}, model_token=provider), b"fixture response",
                )
            else:
                with self.assertRaises(OpenRSIError) as raised:
                    transport.fetch(endpoint, bearer, document={}, model_token=provider)
                self.assertNotIn(bearer, str(raised.exception))
                self.assertNotIn(provider, str(raised.exception))
            if outcome == "refused":
                build_opener.assert_not_called()
                opener.open.assert_not_called()
            else:
                build_opener.assert_called_once()
                opener.open.assert_called_once()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        payloads=st.lists(st.binary(max_size=32), min_size=1, max_size=4),
        marker=st.integers(0, 9999),
    )
    def test_osp_043_keeps_snapshot_digest_and_archive_in_agreement(self, payloads, marker):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "harness"
            create_harness(root)
            src = root / "source"
            src.mkdir()
            names = [f"module_{index}.py" for index in range(len(payloads))]
            for name, data in zip(names, payloads):
                (src / name).write_bytes(data)
            expected = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            }
            snapshot, archive = snapshot_directory(root)
            self.assertEqual(snapshot["version"], digest_files(expected))
            self.assertEqual(snapshot["files"], {
                name: hashlib.sha256(data).hexdigest() for name, data in expected.items()
            })
            self.assertEqual(open_bundle(archive), (snapshot, expected))

            original_open = os.open
            canary = f"synthetic-read-error-{marker}"

            def unreadable(name, *args, **kwargs):
                if name == names[-1] and kwargs.get("dir_fd") is not None:
                    raise OSError(errno.EACCES, canary)
                return original_open(name, *args, **kwargs)

            with patch.object(os, "open", side_effect=unreadable):
                with self.assertRaisesRegex(OpenRSIError, "Cannot safely snapshot source") as raised:
                    snapshot_directory(root)
            self.assertNotIn(canary, str(raised.exception))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        private=st.sampled_from(("auth.json", ".aws/credentials", ".ssh/id_ed25519", "token.txt")),
        payload=st.binary(max_size=32),
        marker=st.integers(0, 9999),
    )
    def test_osp_044_keeps_recognized_private_files_out_of_source(self, private, payload, marker):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "harness"
            create_harness(root)
            (root / "notes.txt").write_bytes(payload)
            (root / ".env").write_text("SYNTHETIC=fixture-value")
            _snapshot, archive = snapshot_directory(root)
            _declared, files = open_bundle(archive)
            self.assertEqual(files["notes.txt"], payload)
            self.assertNotIn(".env", files)

            parent_canary = f"synthetic-private-folder-{marker}"
            contents_canary = f"synthetic-private-contents-{marker}"
            rejected = root / parent_canary / private
            rejected.parent.mkdir(parents=True)
            rejected.write_text(contents_canary)
            with patch.object(os, "open", wraps=os.open) as opened:
                with self.assertRaisesRegex(OpenRSIError, "No archive was created") as raised:
                    snapshot_directory(root)
            self.assertNotIn(rejected.name, [call.args[0] for call in opened.call_args_list])
            self.assertNotIn(parent_canary, str(raised.exception))
            self.assertNotIn(contents_canary, str(raised.exception))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        current_override=st.sampled_from((None, "", "current-configured")),
        historical_override=st.sampled_from((None, "", "historical-configured")),
        current_exists=st.booleans(),
        historical_exists=st.booleans(),
        marker_mode=st.sampled_from(("current", "historical", "both", "empty")),
        marker=st.integers(0, 9999),
    )
    @example(current_override=None, historical_override=None, current_exists=False,
             historical_exists=True, marker_mode="historical", marker=0)
    def test_osp_050_reads_historical_state_and_image_markers(
        self, current_override, historical_override, current_exists, historical_exists, marker_mode, marker,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / ".openrsi"
            historical = root / ".catalyst"
            if current_exists:
                current.mkdir()
            if historical_exists:
                historical.mkdir()
            settings_overrides = {
                name: value for name, value in (
                    ("OPENRSI_STATE", current_override),
                    ("CATALYST_STATE", historical_override),
                ) if value is not None
            }
            if current_override is not None:
                expected = Path(current_override)
            elif historical_override is not None:
                expected = Path(historical_override)
            elif historical_exists and not current_exists:
                expected = historical
            else:
                expected = current
            with patch.dict(os.environ, settings_overrides, clear=True):
                self.assertEqual(state_directory(root), expected)

        labels = {}
        current_binding = f"current-fixture-{marker}"
        historical_binding = f"historical-fixture-{marker}"
        if marker_mode in ("current", "both"):
            labels["openrsi.source"] = current_binding
        if marker_mode in ("historical", "both"):
            labels["catalyst.source"] = historical_binding
        bindings = {"current": current_binding, "historical": historical_binding, "both": current_binding, "empty": None}
        self.assertEqual(image_source(labels), bindings[marker_mode])
