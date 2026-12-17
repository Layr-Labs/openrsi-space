from contextlib import redirect_stderr
from decimal import Decimal
import functools
import io
import os
from pathlib import Path
import re
import string
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from hypothesis import given, strategies as st

from openrsi_space.client import evaluations
from openrsi_space.common import OpenRSIError, write_json
from openrsi_space.contracts.accounting import credits
from openrsi_space.contracts.local_evidence import validate_exchanges
from openrsi_space.harnesses import executable
from openrsi_space.integrations.dungeness import managed_runtime, runtime_contract
import test_local_check
import test_remote_api_keys_only
from regression_settings import REGRESSION_EXAMPLE_SETTINGS, install_temporary_hypothesis_storage


setUpModule = install_temporary_hypothesis_storage


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


@functools.lru_cache(maxsize=1)
def documented_runtime_revision():
    compatibility = (REPOSITORY_ROOT / "docs/client-runtime-versions.md").read_text()
    match = re.search(r"^The current default is `([0-9a-f]{40})`\.$", compatibility, re.MULTILINE)
    if not match:
        raise AssertionError("The runtime compatibility guide must identify the tested default.")
    return match[1]


class RuntimeSetupAndAccountingTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(cache_suffix=st.binary(min_size=2, max_size=8).map(bytes.hex))
    def test_osp_001_managed_runtime_fetches_documented_deadline_release(self, cache_suffix):
        pin = documented_runtime_revision()
        fetched = []

        def git(root, command, *args):
            if command == "fetch":
                fetched.append(args[-1])
            if command == "checkout":
                (root / "dungeness").touch()
            return fetched[-1] if command == "rev-parse" else ""

        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / cache_suffix
            with (
                patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)}),
                patch.object(managed_runtime, "_git", side_effect=git) as commands,
                redirect_stderr(io.StringIO()),
            ):
                target = managed_runtime.resolve()
                self.assertEqual(fetched, [pin])
                self.assertEqual(target, cache / "openrsi-space/runtimes/dungeness" / pin)
                commands.reset_mock()
                self.assertEqual(managed_runtime.resolve(), target)
                self.assertNotIn("fetch", [call.args[1] for call in commands.call_args_list])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(outcomes=st.lists(st.sampled_from(("success", "provider_error", "unknown")),
                             min_size=1, max_size=6))
    def test_osp_002_rate_limit_release_and_settled_rejection_evidence(self, outcomes):
        self.assertEqual(managed_runtime.REVISION, documented_runtime_revision())
        model = {"provider": "anthropic", "name": "claude-sonnet-4-6"}
        identity = {"provider": model["provider"], "model": model["name"]}
        events = []
        for index, status in enumerate(outcomes):
            response = ({"content": "synthetic reply"} if status == "success"
                        else {"error": {"type": "rate_limit_error"}})
            for kind, payload in (
                ("model.request", {"request": {"messages": [{"role": "user", "content": "fixture"}]}}),
                ("model.response", {"response": response}),
                ("model.accounting", {"status": status, "accounting_method": "gateway",
                                      "total_tokens": {"success": 1, "provider_error": 0}.get(status),
                                      "normalized_usd": {"success": 0.001, "provider_error": 0}.get(status)}),
            ):
                events.append({"kind": kind, "request_id": f"call-{index}", "sequence": len(events),
                               "data": {**identity, **payload}})
        if "unknown" in outcomes or "success" not in outcomes:
            with self.assertRaises(OpenRSIError):
                validate_exchanges(events, [model])
        else:
            exchanges = validate_exchanges(events, [model])
            self.assertEqual([exchanges[f"call-{i}"]["model.accounting"]["status"]
                              for i in range(len(outcomes))], outcomes)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(uncached=st.integers(0, 300_000), read=st.integers(0, 300_000),
           write=st.integers(0, 300_000), output=st.integers(0, 100_000))
    def test_osp_005_cache_accounting_release_and_inclusive_input_totals(
        self, uncached, read, write, output,
    ):
        self.assertEqual(managed_runtime.REVISION, documented_runtime_revision())
        model = {"provider": "openrouter", "name": "fixture/model"}
        schedule = {"entries": [{"provider": model["provider"], "request_models": [model["name"]],
                                 "input_per_mtok": 2, "cached_read_per_mtok": 1,
                                 "cache_write_per_mtok": 3, "output_per_mtok": 4}]}
        usage = {"input_tokens": uncached + read + write, "cached_read_tokens": read,
                 "cache_write_tokens": write, "output_tokens": output}
        self.assertEqual(credits(usage, model, schedule),
                         Decimal(2 * uncached + read + 3 * write + 4 * output) / 1_000_000)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        target_name=st.text(alphabet=string.ascii_letters + string.digits + "-_", min_size=1, max_size=40),
        required=st.sets(st.sampled_from((
            "assigned-problem-service-v1", "bounded-model-admission-v1", "optional-model-token-limit-v1",
        )), min_size=1),
    )
    def test_osp_056_starter_and_runtime_guidance_link_to_openrsi_space(self, target_name, required):
        repository_url = "https://github.com/Layr-Labs/openrsi-space/"
        obsolete_repository = "Layr-Labs/catalyst"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / target_name
            target.mkdir()
            executable.create_starter(target)
            readme = (target / "README.md").read_text()
            self.assertIn(repository_url, readme)
            self.assertNotIn(obsolete_repository, readme)

            write_json(root / "runtime-contract.json", {
                "schema_version": 1, "runtime": "dungeness", "capabilities": [],
            })
            with self.assertRaises(OpenRSIError) as raised:
                runtime_contract.require_capabilities(root, *sorted(required))
            message = str(raised.exception)
            self.assertIn(repository_url, message)
            self.assertNotIn(obsolete_repository, message)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(data=st.data())
    def test_osp_060_locked_runtime_dependencies_match_the_manifest(self, data):
        project = tomllib.loads((REPOSITORY_ROOT / "pyproject.toml").read_text())["project"]
        packages = tomllib.loads((REPOSITORY_ROOT / "uv.lock").read_text())["package"]
        declaration = data.draw(st.sampled_from(project["dependencies"]), label="dependency")
        name, extras, specifier = re.fullmatch(r"([\w.-]+)(?:\[([\w.,-]+)\])?(.*)", declaration).groups()
        name = re.sub(r"[-_.]+", "-", name).lower()
        locked_project = next(package for package in packages if package["name"] == project["name"])
        self.assertIn(name, {item["name"] for item in locked_project["dependencies"]})
        requirement = {"name": name, "specifier": specifier}
        if extras:
            requirement["extras"] = extras.split(",")
        self.assertIn(requirement, locked_project["metadata"]["requires-dist"])
        versions = [package["version"] for package in packages if package["name"] == name]
        self.assertTrue(versions, f"Missing locked package for {declaration}")
        if specifier.startswith("=="):
            self.assertEqual(versions, [specifier[2:]])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(actions=st.sampled_from((None, "false", "true")))
    def test_osp_061_local_fixtures_isolate_the_callers_actions_environment(self, actions):
        key = "GITHUB_ACTIONS"
        fixtures = (
            test_local_check.LocalCheckTests("test_decision_stays_local_and_retries_keep_request_id"),
            test_remote_api_keys_only.RemoteApiKeysOnlyTests("test_direct_client_rejects_subscription_before_network"),
        )
        temporary = Path(tempfile.gettempdir()).resolve()
        with patch.dict(os.environ), patch.object(tempfile, "tempdir", str(temporary)):
            if actions is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = actions
            for fixture in fixtures:
                result = fixture.run()
                failures = [trace for _, trace in result.errors + result.failures]
                self.assertTrue(result.wasSuccessful(), "\n".join(failures))
                self.assertEqual(os.environ.get(key), actions)

            if actions == "true":
                client = evaluations.RemoteClient.__new__(evaluations.RemoteClient)
                with (
                    patch.object(evaluations, "request_body") as body,
                    patch.object(evaluations.transport, "solver_fetch") as network,
                    self.assertRaisesRegex(OpenRSIError, "GitHub Actions"),
                ):
                    client.submit(Path("/unused"))
                body.assert_not_called()
                network.assert_not_called()
