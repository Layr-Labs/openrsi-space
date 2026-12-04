import json
import random
import string
import unittest
from unittest.mock import patch

from openrsi_space.client.model_preflight import check
from openrsi_space.common import OpenRSIError
from openrsi_space.compatibility import FUNDING_PROTOCOL
from openrsi_space.contracts.accounting import pricing_schedule


class ProviderListPolicyTests(unittest.TestCase):
    def setUp(self):
        self.model = {'provider': 'openrouter', 'name': 'openai/gpt-5.6-sol'}
        self.pricing = pricing_schedule()
        self.random = random.Random(3860)

    def check_policy(self, **fields):
        policy = {
            'protocol': FUNDING_PROTOCOL,
            'enabled': True,
            'local_evidence_models': {'equivalences': []},
            **fields,
        }
        with patch('openrsi_space.client.model_preflight.transport.fetch',
                   return_value=json.dumps(policy)):
            return check([self.model], self.pricing)

    def provider_name(self):
        return ''.join(self.random.choices(string.ascii_lowercase + '-',
                                           k=self.random.randint(1, 12)))

    def test_string_and_mapping_provider_policies_are_rejected(self):
        examples = ['openrouter', 'not-openrouter', {'openrouter': False}]
        for _ in range(12):
            examples.extend([
                f'{self.provider_name()}openrouter{self.provider_name()}',
                {'openrouter': self.random.choice([True, False, None]),
                 self.provider_name(): self.random.randint(-1000, 1000)},
            ])
        for providers in examples:
            with self.subTest(providers=providers):
                with self.assertRaisesRegex(OpenRSIError, 'Cannot validate the evaluator model policy'):
                    self.check_policy(providers=providers)

    def test_scalars_and_lists_with_non_string_entries_are_rejected(self):
        # Bare scalars are controls because membership already raised TypeError for them.
        scalars = [None, False, True, 1.5]
        scalars.extend(self.random.randint(-1000, 1000) for _ in range(12))
        invalid_lists = [['openrouter', entry] for entry in [*scalars, {}, []]]
        for providers in [*scalars, *invalid_lists]:
            with self.subTest(providers=providers):
                with self.assertRaisesRegex(OpenRSIError, 'Cannot validate the evaluator model policy'):
                    self.check_policy(providers=providers)

    def test_missing_providers_make_remote_funding_unavailable(self):
        for enabled in [False, True]:
            with self.subTest(enabled=enabled):
                with self.assertRaisesRegex(OpenRSIError, 'Remote funding is unavailable'):
                    self.check_policy(enabled=enabled)

    def test_valid_provider_lists_require_an_exact_openrouter_entry(self):
        for count in range(13):
            providers = [f'{self.provider_name()}-openrouter' for _ in range(count)]
            with self.subTest(providers=providers):
                with self.assertRaisesRegex(OpenRSIError, 'Remote funding is unavailable'):
                    self.check_policy(providers=providers)
            providers.insert(self.random.randrange(len(providers) + 1), 'openrouter')
            with self.subTest(providers=providers):
                self.assertEqual(self.check_policy(providers=providers), [self.model])
