"""Catalog links only matching sources within the retained window."""
from pathlib import Path
import tempfile
import unittest

from openrsi_space.common import write_json
from openrsi_space.station import catalog


class CatalogLinkingTests(unittest.TestCase):
    def test_large_catalog_keeps_explicit_links_and_unique_harness_fallbacks(self):
        shared = '1' * 64
        unique = '2' * 64
        cases = [
            (shared, 'alpha', 'alpha', 'alpha'),
            (shared, 'blank', None, 'blank'),
            (shared, 'missing', None, None),
            (unique, ['unhashable'], 'only', None),
            (unique, 'alpha', 'only', None),
            ('3' * 64, 'alpha', None, None),
            (None, 'unknown', None, None),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            locals_ = [('alpha', 'alpha', shared), ('beta', 'beta', shared),
                       ('blank', None, shared), ('only', 'only', unique),
                       ('unknown', 'unknown', None)]
            locals_ += [(f'local-{i}', 'only', unique) for i in range(95)]
            for name, harness, source in locals_:
                write_json(state / 'local' / name / 'run.json', {
                    'harness': {'id': harness, 'version': source}, 'status': 'completed',
                })
            expected = {}
            for index in range(120):
                source, run_id, harness, link = cases[index % len(cases)]
                identity = f'00000000-0000-4000-8000-{index:012x}'
                write_json(state / 'remote/evaluations' / identity / 'session.json', {
                    'request': {'source': {'digest': source}}, 'local_check': {'run_id': run_id},
                })
                if index < 100:
                    expected[identity] = (source, harness, link)
            result = catalog(state)
        runs = [run for group in result['harnesses'] for run in group['runs']]
        self.assertEqual(len(runs), 200)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['omitted_records'], 0)
        self.assertEqual({run['id']: (run['source_digest'], run['harness_id'], run['linked_local_run'])
                          for run in runs if run['kind'] == 'remote'}, expected)
