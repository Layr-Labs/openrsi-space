"""Unit tests for local openrsi-problem-v1 package runs via `dungeness run-package`."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from openrsi_space.cli import main
from openrsi_space.cli.parser import build_parser
from openrsi_space.common import OpenRSIError, read_json, write_json
from openrsi_space.integrations.dungeness import local_package


def _make_dungeness_checkout(
    root: Path,
    *,
    capabilities: list[str] | None = None,
    include_contract: bool = True,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "dungeness").write_text("#!/usr/bin/env python3\n")
    gateway = root / "services/gateway"
    gateway.mkdir(parents=True, exist_ok=True)
    (gateway / "Dockerfile").write_text("FROM scratch\nCOPY gateway.py /app/gateway.py\n")
    (gateway / "gateway.py").write_text("# gateway fixture\n")
    if include_contract:
        caps = ["package-runner-v1", "package-interactive-eval-v1"] if capabilities is None else capabilities
        write_json(
            root / "runtime-contract.json",
            {"schema_version": 1, "runtime": "dungeness", "capabilities": caps},
        )
    return root


def _has_complete_tools(root: Path) -> bool:
    required = ("problem.py", "problem_check.py", "check_contract.py", "problem_delivery.py", "local_execution.py")
    return all((root / "script" / name).is_file() for name in required) and (
        root / "tools/problem-publisher/publisher/publish.py"
    ).is_file()


def _write_stub_tools_checkout(root: Path) -> Path:
    """Create a self-contained openrsi-problems tools fixture with zero external dependencies."""
    script_dir = root / "script"
    shared_dir = root / "tools/problem-publisher/shared"
    publisher_dir = root / "tools/problem-publisher/publisher"
    for directory in (script_dir, shared_dir, publisher_dir):
        directory.mkdir(parents=True, exist_ok=True)
    (script_dir / "problem.py").write_text(
        "import hashlib, json\n"
        "from pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parent.parent\n"
        "def json_read(path): return json.loads(Path(path).read_text())\n"
        "def source_files(folder):\n"
        "    root = Path(folder).resolve()\n"
        "    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mode & 0o777)\n"
        "            for p in sorted(root.rglob('*')) if p.is_file()\n"
        "            and not any(part in {'.git', '__pycache__', '.DS_Store'} for part in p.relative_to(root).parts)}\n"
        "def digest(files):\n"
        "    table = {k: hashlib.sha256(v[0]).hexdigest() for k, v in sorted(files.items())}\n"
        "    return hashlib.sha256(json.dumps(table, sort_keys=True, separators=(',', ':')).encode()).hexdigest()\n"
    )
    (script_dir / "check_contract.py").write_text(
        "from pathlib import Path\n"
        "def environment(folder, author):\n"
        "    path = Path(folder) / 'environment.json'\n"
        "    raw = author.json_read(path) if path.is_file() else {'version': 1}\n"
        "    req = {'os': 'linux', 'architecture': 'arm64', 'capabilities': ['offline-v1'],\n"
        "           'minimum_free_disk_mib': 1024, **raw.get('requirements', {})}\n"
        "    limits = raw.get('limits') or {\n"
        "        'harness': {'memory_mib': 512, 'timeout_seconds': 60, 'cpus': 1},\n"
        "        'candidate': {'memory_mib': 512, 'timeout_seconds': 60, 'cpus': 1},\n"
        "        'scorer': {'memory_mib': 512, 'timeout_seconds': 60, 'cpus': 1},\n"
        "    }\n"
        "    return {**raw, 'version': raw.get('version', 1), 'requirements': req, 'limits': limits}\n"
    )
    (script_dir / "problem_delivery.py").write_text(
        "import hashlib, json\n"
        "from pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parent.parent\n"
        "def tools_hash():\n"
        "    paths = [*sorted((ROOT / 'script').glob('*.py')),\n"
        "             *sorted((ROOT / 'tools/problem-publisher/shared').glob('*.py')),\n"
        "             ROOT / 'tools/problem-publisher/publisher/publish.py']\n"
        "    table = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}\n"
        "    return hashlib.sha256(json.dumps(table, sort_keys=True, separators=(',', ':')).encode()).hexdigest()\n"
    )
    (script_dir / "problem_check.py").write_text(
        "class DockerChecks:\n"
        "    def __init__(self, *args, **kwargs): pass\n"
        "    def close(self): pass\n"
    )
    (script_dir / "local_execution.py").write_text(
        "def registered_source(*args, **kwargs): raise NotImplementedError\n"
        "def build(*args, **kwargs): raise NotImplementedError\n"
    )
    (shared_dir / "__init__.py").write_text("# stub shared package\n")
    (publisher_dir / "publish.py").write_text("# stub publisher entry\n")
    return root


def _make_tools_checkout(root: Path) -> Path:
    """Use configured openrsi-problems checkout if present, else build a self-contained stub."""
    for env_var in ("OPENRSI_VERIFY_PROBLEM_TOOLS", "OPENRSI_PROBLEMS"):
        raw = os.environ.get(env_var)
        if raw:
            candidate = Path(raw).expanduser().resolve()
            if _has_complete_tools(candidate):
                return candidate
    return _write_stub_tools_checkout(root)


def _make_problem_dir(
    root: Path,
    *,
    problem_id: str = "demo-pkg",
    release: str = "v1",
    scorer_timeout: int = 12000,
    candidate_timeout: int = 60,
    scorer_mem: int = 2048,
    protected_mem: int = 10240,
    protected_cpus: int = 4,
    architecture: str | list[str] = "arm64",
    include_protected: bool = True,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    write_json(
        root / "definition.json",
        {
            "id": problem_id,
            "release": release,
            "title": "Demo Package",
            "description": "Demo problem package",
            "evaluator": {
                "candidate_path": "submission",
                "build": ["python", "/opt/problem/build.py"],
                "score": ["python", "/opt/problem/score.py"],
            },
        },
    )
    caps = ["offline-v1", "two-stage-data-v1", "initial-workspace-v1"]
    env: dict = {
        "version": 1,
        "requirements": {
            "os": "linux",
            "architecture": architecture,
            "capabilities": caps,
            "minimum_free_disk_mib": 1024,
        },
        "limits": {
            "harness": {"memory_mib": 512, "timeout_seconds": 60, "cpus": 1},
            "candidate": {"memory_mib": 512, "timeout_seconds": candidate_timeout, "cpus": 1},
            "scorer": {"memory_mib": scorer_mem, "timeout_seconds": scorer_timeout, "cpus": 1},
        },
    }
    if include_protected:
        caps.append("isolated-candidate-subprocess-v1")
        env["protected_stages"] = {
            "proof": {
                "command": ["python", "/opt/problem/proof.py"],
                "limits": {"memory_mib": protected_mem, "cpus": protected_cpus, "timeout_seconds": 1800},
            }
        }
    write_json(root / "environment.json", env)
    (root / "content/problem").mkdir(parents=True, exist_ok=True)
    (root / "content/problem/description.md").write_text("# Demo\n")
    return root


def _make_harness_dir(root: Path, *, with_eval_json: bool = False, provider: str = "openai", model: str = "gpt-5.6-sol") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    write_json(
        root / "harness.json",
        {
            "schema_version": 1,
            "kind": "harness",
            "id": "demo-harness",
            "title": "Demo Harness",
            "description": "Test harness",
            "scope": "local",
            "execution": {
                "interface": "openrsi-exec-v1",
                "dockerfile": "Dockerfile",
                "entrypoint": ["python3", "/opt/harness/agent.py"],
            },
        },
    )
    (root / "Dockerfile").write_text("FROM scratch\n")
    (root / "agent.py").write_text("print('ok')\n")
    if with_eval_json:
        write_json(
            root / "evaluation.json",
            {
                "schema_version": 3,
                "llm_access": {"grant_id": "grant_temporary_provider"},
                "model": {"provider": provider, "name": model, "reasoning_effort": "high"},
                "max_model_credits": 5,
                "limits": {"max_model_tokens": None, "max_seconds": 3600},
            },
        )
    return root


class LocalPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.tools = _make_tools_checkout(self.root / "tools")
        self.dungeness = _make_dungeness_checkout(self.root / "dungeness")
        self.problem = _make_problem_dir(self.root / "problem")
        self.harness = _make_harness_dir(self.root / "harness")
        self.state = self.root / "state"

    def test_cli_flags_mutual_exclusivity_and_defaults(self):
        parser, _ = build_parser()
        args = parser.parse_args([
            "local", "run", str(self.harness),
            "--problem-dir", str(self.problem),
            "--dungeness-dir", str(self.dungeness),
            "--openrsi-problems", str(self.tools),
            "--gateway-image", "my-gw:tag",
        ])
        self.assertEqual(args.problem_dir, self.problem)
        self.assertEqual(args.dungeness, str(self.dungeness))
        self.assertEqual(args.openrsi_problems, self.tools)
        self.assertEqual(args.gateway_image, "my-gw:tag")
        self.assertFalse(args.interactive_evaluation)
        self.assertIsNone(args.problem)

        # Mutually exclusive with --problem and --problem-release
        for extra in (["--problem", "ecdsa.fail"], ["--problem-release", "v1"]):
            with self.subTest(extra=extra):
                err = io.StringIO()
                with redirect_stderr(err):
                    code = main([
                        "--state", str(self.state), "local", "run", str(self.harness),
                        "--problem-dir", str(self.problem), *extra,
                    ])
                self.assertEqual(code, 1)
                self.assertIn("--problem-dir cannot be combined", err.getvalue())

        # Package-only flags fail without --problem-dir
        for extra in (
            ["--interactive-evaluation"],
            ["--openrsi-problems", str(self.tools)],
            ["--gateway-image", "img:1"],
            ["--offline"],
        ):
            with self.subTest(flag=extra):
                err = io.StringIO()
                with redirect_stderr(err):
                    code = main(["--state", str(self.state), "local", "run", str(self.harness), *extra])
                self.assertEqual(code, 1)
                self.assertIn("requires --problem-dir", err.getvalue())

    def test_fail_closed_capability_gate(self):
        no_contract = _make_dungeness_checkout(self.root / "no-contract", include_contract=False)
        with self.assertRaisesRegex(OpenRSIError, "missing runtime-contract.json"):
            local_package.require_package_capabilities(no_contract, interactive=False)

        no_pkg = _make_dungeness_checkout(self.root / "no-pkg", capabilities=["assigned-problem-service-v1"])
        with self.assertRaisesRegex(OpenRSIError, "package-runner-v1"):
            local_package.require_package_capabilities(no_pkg, interactive=False)

        non_interactive_only = _make_dungeness_checkout(
            self.root / "non-interactive", capabilities=["package-runner-v1"]
        )
        local_package.require_package_capabilities(non_interactive_only, interactive=False)
        with self.assertRaisesRegex(OpenRSIError, "package-interactive-eval-v1"):
            local_package.require_package_capabilities(non_interactive_only, interactive=True)

        local_package.require_package_capabilities(self.dungeness, interactive=True)

    def test_verbatim_limits_no_clamping_and_runtime_overrides(self):
        definition, env, src_hash, tls_hash, _ = local_package.load_problem_metadata(self.problem, self.tools)
        self.assertRegex(src_hash, r"^[0-9a-f]{64}$")
        self.assertRegex(tls_hash, r"^[0-9a-f]{64}$")

        spec = local_package.build_package_spec(
            run_id="local-0123456789abcdef",
            problem_dir=self.problem,
            tools_root=self.tools,
            source_sha256=src_hash,
            tools_sha256=tls_hash,
            evaluator_image="sha256:" + "a" * 64,
            gateway_image="sha256:" + "b" * 64,
            architecture="arm64",
            harness_dir=self.harness,
            harness_image="sha256:" + "c" * 64,
            harness_entrypoint=["python3", "/opt/harness/agent.py"],
            env=env,
            output_dir=self.root / "out",
            max_seconds=3600,
            max_model_credits=20,
            interactive_evaluation=True,
        )
        # Rule 3: exact declared values preserved without clamping or 300s scorer cap
        self.assertEqual(spec["resources"]["workspace"], {"cpus": 1, "memory_mib": 512, "storage_mib": 10240})
        self.assertEqual(spec["resources"]["evaluator_slot"], {"cpus": 5, "memory_mib": 12288})
        self.assertEqual(spec["resources"]["system_overhead_mib"], 2048)
        self.assertEqual(spec["limits"]["final_evaluation_timeout_seconds"], 12060)
        self.assertEqual(spec["interactive_evaluation"]["timeout_seconds"], 12060)
        self.assertEqual(spec["interactive_evaluation"]["max_parallel"], 1)
        self.assertTrue(spec["interactive_evaluation"]["enabled"])
        self.assertEqual(spec["final_scorer_env"], {})

        # Runtime overrides applied verbatim
        spec_override = local_package.build_package_spec(
            run_id="local-0123456789abcdef",
            problem_dir=self.problem,
            tools_root=self.tools,
            source_sha256=src_hash,
            tools_sha256=tls_hash,
            evaluator_image="sha256:" + "a" * 64,
            gateway_image="sha256:" + "b" * 64,
            architecture="arm64",
            harness_dir=self.harness,
            harness_image="sha256:" + "c" * 64,
            harness_entrypoint=["python3", "/opt/harness/agent.py"],
            env=env,
            output_dir=self.root / "out2",
            max_seconds=7200,
            max_model_credits=50,
            interactive_evaluation=True,
            runtime_override={
                "workspace": {"cpus": 4, "memory_mib": 4096},
                "evaluation": {"max_parallel_evaluations": 2, "max_parallel_model_requests": 8},
            },
        )
        self.assertEqual(spec_override["resources"]["workspace"], {"cpus": 4, "memory_mib": 4096, "storage_mib": 10240})
        self.assertEqual(spec_override["interactive_evaluation"]["max_parallel"], 2)
        self.assertEqual(spec_override["model_access"]["max_parallel_requests"], 8)

    def test_consensus_fast_limits_and_tools_hash_parity(self):
        cf = self.tools / "beta/consensus-fast-full"
        if not (cf / "definition.json").is_file():
            cf = _make_problem_dir(
                self.root / "consensus-fast-full",
                problem_id="consensus-fast-full",
                release="v1",
                scorer_timeout=12000,
                candidate_timeout=60,
                scorer_mem=2048,
                protected_mem=10240,
                protected_cpus=4,
                include_protected=True,
            )
        definition, env, src_hash, tls_hash, tools = local_package.load_problem_metadata(cf, self.tools)
        resolved = local_package.resolve_package_limits(env)
        self.assertEqual(definition["id"], "consensus-fast-full")
        self.assertEqual(resolved["resources"]["evaluator_slot"], {"cpus": 5, "memory_mib": 12288})
        self.assertEqual(resolved["resources"]["workspace"], {"cpus": 1, "memory_mib": 512, "storage_mib": 10240})
        self.assertEqual(resolved["resources"]["system_overhead_mib"], 2048)
        self.assertEqual(resolved["final_evaluation_timeout_seconds"], 12060)
        self.assertEqual(tls_hash, tools["problem_delivery"].tools_hash())

    def test_gateway_image_content_hash_caching_and_override(self):
        built_id = "sha256:" + "9" * 64
        override_id = "sha256:" + "8" * 64
        inspect_results = {}
        docker_calls = []

        def fake_docker(argv, *, timeout=120):
            docker_calls.append(argv)
            if argv[:2] == ["image", "inspect"]:
                ref = argv[2]
                if ref in inspect_results:
                    return inspect_results[ref]
                raise OpenRSIError("No such image")
            if argv[0] == "build":
                tag = argv[argv.index("--tag") + 1]
                inspect_results[tag] = built_id
                return ""
            raise AssertionError(f"Unexpected docker command: {argv}")

        with patch.object(local_package.executable, "docker_output", side_effect=fake_docker):
            # First call builds and caches under content SHA-256 tag
            first = local_package.ensure_gateway_image(self.dungeness, architecture="arm64")
            self.assertEqual(first, built_id)
            builds = [c for c in docker_calls if c[0] == "build"]
            self.assertEqual(len(builds), 1)
            tag1 = builds[0][builds[0].index("--tag") + 1]
            self.assertTrue(tag1.startswith("openrsi-gateway-cache:arm64-"))

            # Second call hits cache without rebuilding
            second = local_package.ensure_gateway_image(self.dungeness, architecture="arm64")
            self.assertEqual(second, built_id)
            self.assertEqual(len([c for c in docker_calls if c[0] == "build"]), 1)

            # Mutating gateway source changes content hash and triggers rebuild
            (self.dungeness / "services/gateway/gateway.py").write_text("# modified gateway\n")
            local_package.ensure_gateway_image(self.dungeness, architecture="arm64")
            builds = [c for c in docker_calls if c[0] == "build"]
            self.assertEqual(len(builds), 2)
            tag2 = builds[1][builds[1].index("--tag") + 1]
            self.assertNotEqual(tag1, tag2)

            # Explicit override uses inspected ID without building
            inspect_results["custom-gw:v1"] = override_id
            third = local_package.ensure_gateway_image(self.dungeness, override="custom-gw:v1", architecture="arm64")
            self.assertEqual(third, override_id)
            self.assertEqual(len([c for c in docker_calls if c[0] == "build"]), 2)

    def test_evaluator_image_cache_and_dependency_cache_preservation(self):
        built_id = "sha256:" + "7" * 64
        cached_tags = {}

        def fake_docker(argv, *, timeout=120):
            if argv[:2] == ["image", "inspect"]:
                ref = argv[2]
                if ref in cached_tags:
                    return cached_tags[ref]
                raise OpenRSIError("missing")
            if argv[0] == "tag":
                cached_tags[argv[2]] = argv[1]
                return ""
            raise AssertionError(f"Unexpected docker argv: {argv}")

        fake_engine = Mock()
        fake_local_exec = Mock()
        fake_local_exec.registered_source.side_effect = lambda author, src, snap, exp: (
            {}, {"dockerfile": "Evaluator.Dockerfile"}, exp
        )
        def fake_build(author, engine, snapshot, spec, *, cache=None, reference=True):
            print("Building evaluator", flush=True)
            return {"evaluator": built_id, "dependencies": None, "reference": None}

        fake_local_exec.build.side_effect = fake_build
        fake_problem_check = Mock(DockerChecks=Mock(return_value=fake_engine))
        tools = local_package.load_problem_tools(self.tools)
        tools["local_execution"] = fake_local_exec
        tools["problem_check"] = fake_problem_check

        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
        with patch.object(local_package.executable, "docker_output", side_effect=fake_docker), \
                redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            first = local_package.ensure_evaluator_image(
                self.problem, self.tools, architecture="arm64", tools=tools
            )
            self.assertEqual(first, built_id)
            self.assertEqual(fake_local_exec.build.call_count, 1)
            self.assertEqual(
                fake_local_exec.build.call_args.kwargs["cache"],
                (self.tools / "local/dependency-cache").resolve(),
            )
            self.assertFalse(fake_local_exec.build.call_args.kwargs["reference"])
            fake_engine.close.assert_called_once()

            # Second call hits cached evaluator tag
            second = local_package.ensure_evaluator_image(
                self.problem, self.tools, architecture="arm64", tools=tools
            )
            self.assertEqual(second, built_id)
            self.assertEqual(fake_local_exec.build.call_count, 1)
        # Cold-cache build progress must never pollute CLI JSON stdout
        self.assertEqual(stdout_buf.getvalue(), "")
        self.assertIn("Building evaluator", stderr_buf.getvalue())

    def test_minimal_stock_harness_manifest_without_schema_version(self):
        stock_dir = self.root / "stock-codex"
        stock_dir.mkdir()
        write_json(
            stock_dir / "harness.json",
            {
                "kind": "harness",
                "execution": {
                    "interface": "openrsi-exec-v1",
                    "dockerfile": "Dockerfile",
                    "entrypoint": ["python", "/agent.py"],
                },
            },
        )
        (stock_dir / "Dockerfile").write_text("FROM scratch\n")
        (stock_dir / "agent.py").write_text("print('codex')\n")

        snapshot, files = local_package.capture_harness_package(stock_dir)
        self.assertEqual(snapshot["kind"], "harness")
        self.assertEqual(snapshot["id"], "stock-codex")
        self.assertRegex(snapshot["version"], r"^[0-9a-f]{64}$")
        self.assertIn("agent.py", files)

        built_id = "sha256:" + "5" * 64
        cached_tags = {}

        def fake_docker(argv, *, timeout=120):
            if argv[:2] == ["image", "inspect"]:
                ref = argv[2]
                if "--format" in argv:
                    if ref in cached_tags:
                        return cached_tags[ref]
                    raise OpenRSIError("missing")
                return json.dumps([{"Id": built_id, "Os": "linux", "Architecture": "arm64", "Config": {}}])
            if argv[0] == "build":
                tag = argv[argv.index("--tag") + 1]
                cached_tags[tag] = built_id
                return ""
            raise AssertionError(f"Unexpected docker argv: {argv}")

        seen_specs = []

        def fake_exec(root, spec_path, *, validate_only=False, capture_output=False, **kwargs):
            seen_specs.append((json.loads(Path(spec_path).read_text()), validate_only))
            return 0, "ok", ""

        out, err = io.StringIO(), io.StringIO()
        with patch.object(local_package.executable, "docker_output", side_effect=fake_docker), \
                patch.object(local_package, "resolve_target_architecture", return_value="arm64"), \
                patch.object(local_package, "ensure_evaluator_image", return_value="sha256:" + "2" * 64), \
                patch.object(local_package, "ensure_gateway_image", return_value="sha256:" + "3" * 64), \
                patch.object(local_package, "execute_run_package", side_effect=fake_exec), \
                redirect_stdout(out), redirect_stderr(err):
            code = main([
                "--state", str(self.state), "local", "run", str(stock_dir),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--provider", "openai-chatgpt",
                "--model", "gpt-5.6-sol",
                "--budget", "2",
                "--prepare-only",
            ])
        self.assertEqual(code, 0, err.getvalue())
        meta = json.loads(out.getvalue())
        self.assertEqual(meta["harness"]["id"], "stock-codex")
        self.assertEqual(meta["harness"]["version"], snapshot["version"])
        self.assertTrue((Path(meta["artifacts"]) / "inputs/harness/agent.py").is_file())
        self.assertEqual(seen_specs[0][0]["harness"]["entrypoint"], ["python", "/agent.py"])
        self.assertTrue(seen_specs[0][1])

        # Invalid schema_version still fails closed
        write_json(
            stock_dir / "harness.json",
            {
                "schema_version": 2,
                "kind": "harness",
                "execution": {
                    "interface": "openrsi-exec-v1",
                    "dockerfile": "Dockerfile",
                    "entrypoint": ["python", "/agent.py"],
                },
            },
        )
        with self.assertRaisesRegex(OpenRSIError, "schema_version"):
            local_package.capture_harness_package(stock_dir)

    def test_cli_prepare_only_writes_spec_and_validates_without_credentials(self):
        harness = _make_harness_dir(self.root / "live-harness", with_eval_json=True)
        seen = []

        def fake_exec(root, spec_path, *, validate_only=False, capture_output=False, **kwargs):
            seen.append((root, json.loads(Path(spec_path).read_text()), validate_only))
            return 0, "ok", ""

        out, err = io.StringIO(), io.StringIO()
        with patch.object(local_package, "resolve_target_architecture", return_value="arm64"), \
                patch.object(local_package, "build_harness_image", return_value=("sha256:" + "1" * 64, ["python3", "/opt/harness/agent.py"], {"id": "demo-harness", "version": "a" * 64, "document": {"title": "Demo"}})), \
                patch.object(local_package, "ensure_evaluator_image", return_value="sha256:" + "2" * 64), \
                patch.object(local_package, "ensure_gateway_image", return_value="sha256:" + "3" * 64), \
                patch.object(local_package, "execute_run_package", side_effect=fake_exec), \
                patch("openrsi_space.integrations.dungeness.local.credential_input", side_effect=AssertionError("must not read creds")), \
                redirect_stdout(out), redirect_stderr(err):
            code = main([
                "--state", str(self.state), "local", "run", str(harness),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--prepare-only",
            ])
        self.assertEqual(code, 0, err.getvalue())
        meta = json.loads(out.getvalue())
        self.assertEqual(meta["status"], "prepared")
        self.assertEqual(meta["evidence"], "local-development")
        self.assertFalse(meta["official"])
        self.assertFalse(meta["local_evidence_eligible"])
        self.assertEqual(len(seen), 1)
        _, spec, validate_only = seen[0]
        self.assertTrue(validate_only)
        self.assertFalse(spec["interactive_evaluation"]["enabled"])
        self.assertEqual(spec["limits"]["final_evaluation_timeout_seconds"], 12060)
        self.assertEqual(spec["resources"]["evaluator_slot"], {"cpus": 5, "memory_mib": 12288})

    def test_cli_offline_interactive_run_produces_dashboard_compatible_outputs_and_blocks_local_evidence(self):
        seen_specs = []

        def fake_exec(root, spec_path, *, output_dir=None, **kwargs):
            seen_specs.append(json.loads(Path(spec_path).read_text()))
            (output_dir / "usage").mkdir(parents=True, exist_ok=True)
            (output_dir / "logs").mkdir(parents=True, exist_ok=True)
            (output_dir / "usage/events.jsonl").write_text(
                json.dumps({
                    "run_id": seen_specs[-1]["run_id"],
                    "kind": "evaluation.completed",
                    "observed_at": "2026-12-11T12:00:00Z",
                    "data": {"status": "ok", "score": 42},
                }) + "\n"
            )
            write_json(
                output_dir / "usage/summary.json",
                {"usage": {"normalized_usd": 0, "model_usd": 0, "model_requests": 0, "model_accounting_state": "settled"},
                 "evaluation": {"submissions_used": 1, "best_score": 42}},
            )
            write_json(
                output_dir / "result.json",
                {"schema_version": 1, "run_id": seen_specs[-1]["run_id"], "evaluation": {"status": "evaluated", "score": 42}},
            )
            write_json(
                output_dir / "record.json",
                {"schema_version": 1, "type": "package-run", "id": seen_specs[-1]["run_id"],
                 "data": {"run_id": seen_specs[-1]["run_id"], "status": "completed",
                          "evaluation": {"status": "evaluated", "score": 42,
                                         "interactive_submissions_used": 1, "interactive_best_score": 42}}},
            )
            write_json(output_dir / "harness.json", {"exit_code": 0, "timed_out": False, "elapsed_ms": 250})
            (output_dir / "logs/001-harness.log").write_text("interactive eval ok\n")
            return 0, "", ""

        out, err = io.StringIO(), io.StringIO()
        with patch.object(local_package, "resolve_target_architecture", return_value="arm64"), \
                patch.object(local_package, "build_harness_image", return_value=("sha256:" + "1" * 64, ["python3", "/opt/harness/agent.py"], {"id": "demo-harness", "version": "a" * 64, "document": {"title": "Demo"}})), \
                patch.object(local_package, "ensure_evaluator_image", return_value="sha256:" + "2" * 64), \
                patch.object(local_package, "ensure_gateway_image", return_value="sha256:" + "3" * 64) as gw_mock, \
                patch.object(local_package, "execute_run_package", side_effect=fake_exec), \
                redirect_stdout(out), redirect_stderr(err):
            code = main([
                "--state", str(self.state), "local", "run", str(self.harness),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--interactive-evaluation",
            ])
        self.assertEqual(code, 0, err.getvalue())
        # Interactive evaluation requires gateway even in offline mode
        gw_mock.assert_called_once()
        spec = seen_specs[0]
        self.assertEqual(spec["model_access"]["mode"], "offline")
        self.assertTrue(spec["interactive_evaluation"]["enabled"])
        self.assertEqual(spec["package"]["gateway_image"], "sha256:" + "3" * 64)

        meta = json.loads(out.getvalue())
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(meta["evidence"], "local-development")
        self.assertFalse(meta["official"])
        self.assertFalse(meta["local_evidence_eligible"])
        self.assertEqual(meta["final_verification"]["status"], "valid")
        self.assertEqual(meta["final_verification"]["score"], 42)
        self.assertEqual(meta["candidate_evaluations"]["status"], "valid_observed")
        self.assertEqual(meta["candidate_evaluations"]["evaluations"], 1)
        self.assertEqual(meta["candidate_evaluations"]["best_score"], 42)
        # Fallback when usage/summary.json has no evaluation block: read interactive_* from record.json
        fb_dir = self.root / "fallback-out"
        fb_dir.mkdir()
        write_json(fb_dir / "record.json", {
            "schema_version": 1, "type": "package-run",
            "data": {"status": "completed", "evaluation": {"status": "evaluated", "score": 9,
                                                           "interactive_submissions_used": 3, "interactive_best_score": 11}},
        })
        fb = local_package.read_package_outputs(fb_dir)["candidate_evaluations"]
        self.assertEqual((fb["status"], fb["evaluations"], fb["best_score"]), ("valid_observed", 3, 11))

        # Explicitly rejected from platform-funded local_evidence export
        from openrsi_space.client.local_check import validate_record
        with self.assertRaisesRegex(ValueError, "local package development runs are not eligible"):
            validate_record(Path(meta["artifacts"]), {"source": {"digest": "a" * 64}})
        with self.assertRaisesRegex(ValueError, "local package development runs are not eligible"):
            validate_record(Path(meta["record_path"]), {"source": {"digest": "a" * 64}})

    def test_live_package_mismatch_stops_before_credentials_and_build(self):
        harness = _make_harness_dir(self.root / "mismatch", with_eval_json=True)
        with (patch("openrsi_space.client.evaluations.funded_package",
                    return_value=({"release": "other", "source_sha256": "0" * 64}, "1" * 64)),
              patch.object(local_package.legacy_local, "credential_input") as credential,
              patch.object(local_package, "build_harness_image") as build,
              redirect_stderr(io.StringIO()) as err):
            code = main(["--state", str(self.state), "local", "run", str(harness),
                         "--problem-dir", str(self.problem), "--openrsi-problems", str(self.tools)])
        self.assertNotEqual(code, 0)
        self.assertIn("differ from the funded release", err.getvalue())
        credential.assert_not_called()
        build.assert_not_called()

    def test_live_credential_flows_stage_privately_and_never_persist_secrets(self):
        harness = _make_harness_dir(self.root / "live-harness", with_eval_json=True)
        seen_runtime_specs = []
        seen_env_contents = []

        def fake_exec(root, spec_path, *, output_dir=None, **kwargs):
            spec = json.loads(Path(spec_path).read_text())
            seen_runtime_specs.append(spec)
            env_file = Path(spec["model_access"]["provider_env"])
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(env_file.parent.stat().st_mode & 0o777, 0o700)
            seen_env_contents.append(env_file.read_text())
            (output_dir / "usage").mkdir(parents=True, exist_ok=True)
            write_json(output_dir / "usage/summary.json", {"usage": {"normalized_usd": 0.1, "model_requests": 1}})
            write_json(output_dir / "result.json", {"schema_version": 1, "evaluation": {"status": "evaluated", "score": 7}})
            write_json(output_dir / "record.json", {"schema_version": 1, "type": "package-run", "data": {"status": "completed"}})
            return 0, "", ""

        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"TEST_OPENAI_SECRET": "sk-secret-value-1234567890"}), \
                patch.object(local_package, "resolve_target_architecture", return_value="arm64"), \
                patch.object(local_package, "build_harness_image", return_value=("sha256:" + "1" * 64, ["python3", "/opt/harness/agent.py"], {"id": "demo-harness", "version": "a" * 64, "document": {"title": "Demo"}})), \
                patch.object(local_package, "ensure_evaluator_image", return_value="sha256:" + "2" * 64), \
                patch.object(local_package, "ensure_gateway_image", return_value="sha256:" + "3" * 64), \
                patch.object(local_package, "execute_run_package", side_effect=fake_exec), \
                patch("openrsi_space.integrations.dungeness.local_package.shutil.which", return_value="/usr/bin/docker"), \
                redirect_stdout(out), redirect_stderr(err):
            code = main([
                "--state", str(self.state), "local", "run", str(harness),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--local-only", "--provider-token-env", "TEST_OPENAI_SECRET",
            ])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("sk-secret-value-1234567890", seen_env_contents[0])
        # Temporary secret file removed after run
        self.assertFalse(Path(seen_runtime_specs[0]["model_access"]["provider_env"]).exists())
        # Persisted spec.json and run.json contain NO secrets or secret file paths
        meta = json.loads(out.getvalue())
        persisted_spec = read_json(Path(meta["spec_path"]))
        self.assertIsNone(persisted_spec["model_access"]["provider_env"])
        self.assertNotIn("sk-secret-value-1234567890", Path(meta["spec_path"]).read_text())
        self.assertNotIn("sk-secret-value-1234567890", (Path(meta["artifacts"]) / "run.json").read_text())


if __name__ == "__main__":
    unittest.main()
