import json
from pathlib import Path
import random
import tempfile
import unittest

from openrsi_space.integrations.dungeness.diagnostics import summarize


class HistoryRejectionPathTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.record = root / 'record.json'
        self.record.write_text(json.dumps({'data': {'status': 'failed'}}))
        self.event_path = root / 'usage' / 'events.jsonl'
        self.event_path.parent.mkdir()

    def rejection_finding(self, **details):
        event = {
            'kind': 'gateway.model_request_rejected',
            'request_id': '0' * 16,
            'data': {
                'code': 'conversation_history_rejected',
                'validation_rule': 'unsupported_content_type',
                'upstream_request_sent': False,
                **details,
            },
        }
        self.event_path.write_text(json.dumps(event) + '\n')
        report = summarize(self.record)
        self.assertNotIn('private-synthetic', json.dumps(report))
        return next(finding for finding in report['diagnostics']
                    if finding['code'] == 'conversation_history_rejected')

    def test_historical_rejection_keeps_field_path(self):
        path = 'input[0].content[0].type'
        finding = self.rejection_finding(path=path)
        self.assertEqual(finding['path'], path)
        self.assertEqual(finding['event_path'], str(self.event_path))
        self.assertEqual(finding['request_id'], '0' * 16)
        self.assertEqual(finding['validation_rule'], 'unsupported_content_type')
        self.assertIs(finding['upstream_request_sent'], False)

    def test_local_summary_keeps_rejected_field_paths(self):
        rng = random.Random(3860)
        for _ in range(32):
            item, block = (rng.randrange(1_000_000) for _ in range(2))
            for path in (
                f'input[{item}].content[{block}].type',
                f'messages[{item}].tool_calls[{block}].function',
                f'system[{item}].content[{block}].cache_control',
                f'input[{item}].output[{block}].reasoning_details.signature',
            ):
                with self.subTest(path=path):
                    finding = self.rejection_finding(path=path, event_path='private-synthetic-log')
                    self.assertEqual(finding['path'], path)
                    self.assertEqual(finding['event_path'], str(self.event_path))

    def test_local_summary_still_drops_unrecognized_field_paths(self):
        for path in (
            '/private-synthetic/history.json',
            'input[0].content[0].type.private-synthetic',
            'messages[1000000].content',
            'system' + '.content' * 150,
            ['private-synthetic'],
        ):
            with self.subTest(path=path):
                finding = self.rejection_finding(path=path)
                self.assertNotIn('path', finding)
                self.assertEqual(finding['event_path'], str(self.event_path))

    def test_local_summary_keeps_diagnostic_without_a_field_path(self):
        finding = self.rejection_finding()
        self.assertNotIn('path', finding)
        self.assertEqual(finding['event_path'], str(self.event_path))
        self.assertEqual(finding['request_id'], '0' * 16)
        self.assertEqual(finding['validation_rule'], 'unsupported_content_type')
        self.assertEqual(finding['stage'], 'model_admission')
        self.assertIs(finding['upstream_request_sent'], False)
