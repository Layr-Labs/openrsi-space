"""The public challenge owns scaffold assets and installs them as trusted inputs."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.common import OpenRSIError
from openrsi_space.challenge.assets import asset_path, install_assets, registered_assets
from openrsi_space.challenge.catalog import get_problem
from openrsi_space.challenge.preparation import stateless_sidecar, validate_execution, yaml_file


class ProblemAssetsTests(unittest.TestCase):
    def test_scaffold_installed_from_package_without_runtime_copy(self):
        execution = get_problem('ecdsa.fail')['dungeness']
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)
            manifest = asset_path(runtime, execution['scaffold'])
            self.assertTrue(manifest.is_file())
            self.assertFalse((runtime / execution['scaffold']).exists())
            added = install_assets(runtime, execution)
            self.assertEqual(added, ['scaffolds/ecdsa-point-add-sdk-v1', 'verifiers/ecdsa-fail/benchmark-sh'])
            self.assertFalse((runtime / 'verifiers/ecdsa-fail/experiment-bin').exists())
            scaffold = yaml_file(runtime / execution['scaffold'])
            self.assertEqual(scaffold['schema_version'], 2)
            for destination, source in registered_assets().items():
                if destination not in added:
                    continue
                for file in source.rglob('*'):
                    if file.is_file() and '__pycache__' not in file.parts and file.suffix not in {'.pyc', '.pyo'}:
                        self.assertEqual(file.read_bytes(),
                                         (runtime / destination / file.relative_to(source)).read_bytes())
            stub = (runtime / added[0] / 'candidate/mod.rs').read_text()
            self.assertIn('pub fn build() -> Vec<Op>', stub)
            self.assertNotIn('kaliski', stub.lower())
            self.assertNotIn('modular', stub.lower())
            edit = scaffold['text_edits'][1]
            self.assertEqual(edit['path'], 'src/bin/eval_circuit.rs')
            self.assertIn('&[1, 64, 512, NUM_TESTS]', edit['replacement'])
            self.assertIn('std::process::exit(1)', edit['replacement'])

    def test_generated_bytecode_is_not_installed_as_a_trusted_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, runtime = root / 'source', root / 'runtime'
            (source / '__pycache__').mkdir(parents=True)
            runtime.mkdir()
            (source / 'grade.py').write_text('# trusted verifier')
            (source / '__pycache__/grade.cpython-312.pyc').write_bytes(b'local cache')
            (source / 'grade.pyc').write_bytes(b'legacy cache')
            with patch('openrsi_space.challenge.assets.registered_assets',
                       return_value={'verifiers/example': source}):
                install_assets(runtime, {'verifier': 'example'})
            self.assertEqual([p.name for p in (runtime / 'verifiers/example').iterdir()], ['grade.py'])

    def test_old_runtime_fails_explicitly_before_assembly(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)
            (runtime / 'runtime-contract.json').write_text(json.dumps({
                'schema_version': 1, 'runtime': 'dungeness', 'capabilities': [],
            }))
            with self.assertRaisesRegex(OpenRSIError, 'declarative-scaffolds-v2'):
                validate_execution(runtime, runtime, {'execution': get_problem('ecdsa.fail')['dungeness']})
            self.assertFalse((runtime / 'scaffolds').exists())

    def test_stateless_sidecar_requires_gateway_mediated_runtime(self):
        # An older runtime would run the stateless sidecar without submission
        # limits, evaluation events or retained passing candidates.
        execution = get_problem('ecdsa.fail')['dungeness']
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)

            def declare(*capabilities):
                (runtime / 'runtime-contract.json').write_text(json.dumps({
                    'schema_version': 1, 'runtime': 'dungeness', 'capabilities': list(capabilities),
                }))
            declare('declarative-scaffolds-v2')
            with self.assertRaisesRegex(OpenRSIError, 'gateway-mediated-evaluator-v1'):
                validate_execution(runtime, runtime, {'execution': execution})
            declare('declarative-scaffolds-v2', 'gateway-mediated-evaluator-v1')
            self.assertEqual(validate_execution(runtime, runtime, {'execution': execution}), execution)

    def test_sidecar_contract_is_parsed_not_guessed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'serve.py'
            for source, expected in (
                    ('SIDECAR_CONTRACT = "stateless-evaluator-v1"\n', True),
                    ('SIDECAR_CONTRACT: str = "stateless-evaluator-v1"\n', True),
                    ('# SIDECAR_CONTRACT = "stateless-evaluator-v1"\nMAX_SUBMISSIONS = 200\n', False),
                    ('SIDECAR_CONTRACT = "stateful-v0"\n', False),
                    ('def serve():\n    SIDECAR_CONTRACT = "stateless-evaluator-v1"\n', False)):
                path.write_text(source)
                self.assertIs(stateless_sidecar(path), expected, source)
            path.write_text('def broken(:\n')
            with self.assertRaisesRegex(OpenRSIError, 'serve.py'):
                stateless_sidecar(path)

    def test_unrelated_problem_does_not_install_challenge_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)
            self.assertEqual(install_assets(runtime, {}), [])
            self.assertEqual(list(runtime.iterdir()), [])

    def test_install_refuses_symlink_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runtime, outside = root / 'runtime', root / 'outside'
            runtime.mkdir()
            outside.mkdir()
            (outside / 'keep.txt').write_text('keep')
            (runtime / 'scaffolds').symlink_to(outside)
            with self.assertRaisesRegex(OpenRSIError, 'escapes'):
                install_assets(runtime, get_problem('ecdsa.fail')['dungeness'])
            self.assertEqual((outside / 'keep.txt').read_text(), 'keep')
