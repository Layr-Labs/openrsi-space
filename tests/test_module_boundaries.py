"""Keep shared contracts usable without client/execution imports."""
import ast
import importlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openrsi_space
from openrsi_space.client import evaluations, transport
from openrsi_space.contracts import evaluation, results

FORBIDDEN_CONTRACT_DEPENDENCIES = (
    "openrsi_space.client",
    "openrsi_space.cli",
    "openrsi_space.integrations",
    "openrsi_space.harnesses",
    "openrsi_space.challenge",
    "openrsi_space.remote",
    "openrsi_space.executable",
    "openrsi_space.local",
    "subprocess",
    "urllib.request",
)


def _module_package(path: Path, root: Path) -> str:
    relative = path.relative_to(root)
    return ".".join(("openrsi_space", *relative.parts[:-1]))


def _imported_dependencies(source: str, package: str) -> list[str]:
    dependencies: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            dependencies.extend(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            else:
                base = node.module or ""
            if base:
                dependencies.append(base)
            for item in node.names:
                if item.name != "*":
                    dependencies.append(f"{base}.{item.name}" if base else item.name)
    return dependencies


def _forbidden_dependencies(source: str, package: str) -> list[str]:
    return [
        name
        for name in _imported_dependencies(source, package)
        if any(name == prefix or name.startswith(prefix + ".") for prefix in FORBIDDEN_CONTRACT_DEPENDENCIES)
    ]


def _scan_contract_tree(root: Path) -> list[tuple[str, str]]:
    violations: list[tuple[str, str]] = []
    # Include nested pure-leaf contract modules and shared helpers because
    # importing them must not pull client or execution modules in.
    paths = sorted((root / "contracts").rglob("*.py"))
    common = root / "common.py"
    if common.is_file():
        paths.append(common)
    for path in paths:
        package = _module_package(path, root)
        rel = path.relative_to(root).as_posix()
        for dependency in _forbidden_dependencies(path.read_text(encoding="utf-8"), package):
            violations.append((rel, dependency))
    return violations


class ModuleBoundaryTests(unittest.TestCase):
    def test_contracts_have_no_client_or_execution_dependency(self):
        root = Path(openrsi_space.__file__).parent
        paths = sorted((root / "contracts").rglob("*.py")) + [root / "common.py"]
        self.assertIn(root / "contracts/model_cutoffs.py", paths)
        for path in paths:
            rel = path.relative_to(root).as_posix()
            package = _module_package(path, root)
            for name in _imported_dependencies(path.read_text(encoding="utf-8"), package):
                with self.subTest(path=rel, dependency=name):
                    self.assertFalse(
                        any(name == prefix or name.startswith(prefix + ".")
                            for prefix in FORBIDDEN_CONTRACT_DEPENDENCIES)
                    )

    def test_boundary_scanner_catches_nested_files_relative_imports_and_members(self):
        cases = (
            ("openrsi_space.contracts", "from ..client import transport\n", "openrsi_space.client"),
            ("openrsi_space.contracts", "from .. import client\n", "openrsi_space.client"),
            ("openrsi_space.contracts", "from openrsi_space import client\n", "openrsi_space.client"),
            ("openrsi_space.contracts", "from urllib import request\n", "urllib.request"),
            ("openrsi_space.contracts", "import subprocess\n", "subprocess"),
            ("openrsi_space.contracts.nested", "from ...integrations.dungeness import local\n", "openrsi_space.integrations"),
            ("openrsi_space.contracts.nested", "from ... import challenge\n", "openrsi_space.challenge"),
        )
        for package, snippet, expected in cases:
            with self.subTest(package=package, snippet=snippet.strip()):
                hits = _forbidden_dependencies(snippet, package)
                self.assertTrue(
                    any(hit == expected or hit.startswith(expected + ".") for hit in hits),
                    f"Expected {expected!r} in {hits!r}",
                )

        # Safe intra-contracts relative imports remain allowed.
        self.assertEqual(
            _forbidden_dependencies("from .model_cutoffs import validate_dev_eval_cap\nfrom . import model_cutoffs\n",
                                    "openrsi_space.contracts"),
            [],
        )

        # Verify rglob catches leaks placed in nested subdirectories under contracts/.
        with tempfile.TemporaryDirectory() as temporary:
            fake_root = Path(temporary)
            nested = fake_root / "contracts/nested/deep"
            nested.mkdir(parents=True)
            (nested / "leak.py").write_text("from ....client import model_preflight\n", encoding="utf-8")
            violations = _scan_contract_tree(fake_root)
            self.assertTrue(
                any(rel == "contracts/nested/deep/leak.py" and dep.startswith("openrsi_space.client")
                    for rel, dep in violations),
                f"Expected nested leak violation, got {violations!r}",
            )

    def test_internal_imports_use_canonical_modules(self):
        root = Path(openrsi_space.__file__).parent
        aliases = {
            "_legacy_dungeness", "agent_setup", "executable", "harness_catalog", "knowledge_base",
            "local", "paper_library", "problem_assets", "problems", "receipts", "remote",
            "runtime_contract", "task_setup", "tiers", "yukon", "yukon_submit",
        }
        for path in root.rglob("*.py"):
            if "problem-set" in path.parts:
                continue
            package = ".".join(path.parent.relative_to(root.parent).parts)
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                    names = [f"{base}.{item.name}" for item in node.names]
                elif isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                else:
                    continue
                for name in names:
                    if name.startswith("openrsi_space."):
                        self.assertNotIn(name.split(".")[1], aliases, f"{path}:{node.lineno} {name}")

    def test_old_imports_resolve_to_canonical_implementations(self):
        for old, new in {
            "tiers": "contracts.accounting", "executable": "harnesses.executable",
            "harness_catalog": "client.catalog", "local": "integrations.dungeness.local",
            "agent_setup": "integrations.dungeness.agent",
            "runtime_contract": "integrations.dungeness.runtime_contract",
            "_legacy_dungeness": "integrations.dungeness.legacy",
            "yukon": "integrations.yukon.authentication",
            "yukon_submit": "integrations.yukon.submission", "receipts": "integrations.yukon.receipts",
        }.items():
            with self.subTest(module=old):
                self.assertIs(importlib.import_module("openrsi_space." + old),
                              importlib.import_module("openrsi_space." + new))
        remote = importlib.import_module("openrsi_space.remote")
        self.assertIs(remote.validate_evaluation_config, evaluation.validate_evaluation_config)
        self.assertIs(remote.judgment, results.judgment)
        self.assertIs(remote.RemoteClient, evaluations.RemoteClient)

    def test_existing_transport_overrides_reach_relocated_client(self):
        remote = importlib.import_module("openrsi_space.remote")
        original = transport.endpoint
        with tempfile.TemporaryDirectory() as directory:
            with patch("openrsi_space.remote.endpoint", return_value="http://localhost:1234") as endpoint:
                client = remote.RemoteClient(Path(directory), bearer="synthetic-token")
                self.assertEqual(client.base, "http://localhost:1234")
                endpoint.assert_called_once_with()
        self.assertIs(transport.endpoint, original)
        self.assertIs(remote.endpoint, original)
