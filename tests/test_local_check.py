"""CLI readiness uses retained local evidence, never spends or uploads traces."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.cli import build_parser, remote_command
from openrsi_space.client.evaluations import RemoteClient, request_body
from openrsi_space.client.local_check import check_submission, request_identity
from openrsi_space.common import OpenRSIError, digest_files, write_json
from openrsi_space.contracts.results import digest
from openrsi_space.integrations.dungeness.local import problem_files
from harness_fixture import create_harness


class LocalCheckTests(unittest.TestCase):
    def setUp(self):
        # These fixtures simulate a solver's local CLI, even when tests run in CI.
        self.enterContext(patch.dict('os.environ', {'GITHUB_ACTIONS': ''}))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.harness, self.state = self.root / 'harness', self.root / 'state'
        create_harness(self.harness)
        self.base = 'https://verifier.example.test'
        self.body = request_body(self.harness, self.base)
        self.path = self.state / 'local/local-test/record.json'
        self.record = {
            'labels': {'evidence': 'local-development',
                       'catalyst_problem_set_digest': digest(self.body['problem_set'])},
            'data': {
                'run_id': 'local-test', 'status': 'completed',
                'agent': {'package': {'name': 'openrsi-exec-v1',
                                      'version': self.body['source']['digest']}},
                'problem': {'id': 'catalyst-' + digest_files(problem_files(self.body['problem_set'][0]))},
                'model': {'provider': 'openai', 'request_model': 'gpt-5.6-sol'},
                'configuration': {'resolved': {'limits': {'max_usd': 50}}, 'sources': {'agent': {'document': {
                    'execution': {'interface': 'dungeness-command-v1'}}}}},
                'execution': {'stats': {'n_completed_trials': 1, 'n_errored_trials': 0}},
                'usage': {'model_requests': 1, 'model_accounting_state': 'settled'},
            },
        }
        self.event = {'run_id': 'local-test', 'kind': 'model.accounting', 'request_id': 'req-1', 'sequence': 3, 'data': {
            'provider': 'openai', 'model': 'gpt-5.6-sol', 'status': 'success',
            'accounting_method': 'gateway', 'total_tokens': 12, 'normalized_usd': 1.73}}

    def save(self):
        write_json(self.path, self.record)
        write_json(self.path.parent / 'run.json', {
            'id': 'local-test', 'status': 'completed', 'exit_code': 0,
            'record_path': str(self.path)})
        (self.path.parent / 'usage').mkdir(exist_ok=True)
        (self.path.parent / 'usage/events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in self.exchanges(self.event)))

    def exchanges(self, accounting):
        base = {k: accounting[k] for k in ('run_id', 'request_id')}
        pair = {k: accounting['data'][k] for k in ('provider', 'model')}
        return [{**base, 'kind': 'model.request', 'sequence': accounting['sequence'] - 2,
                 'data': {**pair, 'request': {'messages': [{'role': 'user', 'content': 'Read the assigned task.'}]}}},
                {**base, 'kind': 'model.response', 'sequence': accounting['sequence'] - 1,
                 'data': {**pair, 'status': 200, 'response': {'content': 'I will inspect the assigned files.'}}},
                accounting]

    def check(self, **kwargs):
        return check_submission(self.state, self.harness, self.body, self.base, **kwargs)

    def test_existing_run_is_found_without_score_or_another_test(self):
        self.save()
        result = self.check()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['run_id'], 'local-test')
        self.assertNotIn('score', result)

    def test_existing_execution_interface_remains_eligible(self):
        from openrsi_space.compatibility import LEGACY_INTERFACE
        self.record['data']['agent']['package']['name'] = LEGACY_INTERFACE
        self.save()
        self.assertEqual(self.check()['status'], 'passed')

    def test_remote_time_limit_can_differ_and_budget_can_equal_local_cap(self):
        self.save()
        self.body['evaluation']['max_model_credits'] = 50
        self.body['evaluation']['limits'] = {'max_seconds': 10800, 'max_model_tokens': None}
        self.assertEqual(self.check()['status'], 'passed')

    def test_recorded_cap_not_actual_spend_or_remote_config_controls_eligibility(self):
        self.record['data']['configuration']['resolved']['limits']['max_usd'] = 2
        self.event['data']['normalized_usd'] = 1.73
        self.body['evaluation']['max_model_credits'] = 2
        self.save()
        self.assertEqual(self.check()['local_budget_cap_usd'], 2)
        self.body['evaluation']['max_model_credits'] = 2.0000001
        with self.assertRaisesRegex(OpenRSIError, 'below the requested remote budget'):
            self.check(local_run=self.path)
        self.record['data']['configuration']['resolved']['limits']['max_usd'] = 1
        self.body['evaluation']['max_model_credits'] = 2
        self.save()
        with self.assertRaisesRegex(OpenRSIError, 'below the requested remote budget'):
            self.check(local_run=self.path)

    def test_missing_or_invalid_recorded_budget_cap_is_actionable(self):
        for cap in [None, True, False, 0, -1, '2', float('nan'), float('inf'), -float('inf'), {}, []]:
            with self.subTest(cap=cap):
                self.record['data']['configuration']['resolved']['limits']['max_usd'] = 50
                self.save()
                self.record['data']['configuration']['resolved']['limits']['max_usd'] = cap
                self.path.write_text(json.dumps(self.record))
                with self.assertRaisesRegex(OpenRSIError, 'valid positive finite budget cap'):
                    self.check(local_run=self.path)
        del self.record['data']['configuration']['resolved']
        self.save()
        with self.assertRaisesRegex(OpenRSIError, 'recorded cap'):
            self.check(local_run=self.path)

    def test_raw_record_and_older_run_without_new_label_are_supported(self):
        self.record['labels'].pop('catalyst_problem_set_digest')
        self.save()
        for path in [self.path, self.path.parent, self.path.parent / 'run.json']:
            with self.subTest(path=path):
                self.assertEqual(self.check(local_run=path)['status'], 'passed')
        self.record['data']['problem']['id'] = 'catalyst-old-problem'
        self.save()
        with self.assertRaisesRegex(OpenRSIError, 'problem package differs'):
            self.check(local_run=self.path)

    def test_changed_source_model_reasoning_and_problem_require_retest(self):
        self.save()
        original = deepcopy(self.body)
        changes = [('source', {'digest': 'f' * 64}),
                   ('evaluation', {**original['evaluation'], 'model': {'provider': 'anthropic', 'name': 'claude-opus-5'}}),
                   ('evaluation', {**original['evaluation'], 'model': {**original['evaluation']['model'], 'reasoning_effort': 'high'}}),
                   ('problem_set', [{**original['problem_set'][0], 'title': 'changed'}])]
        for key, value in changes:
            self.body = {**original, key: value}
            with self.subTest(key=key), self.assertRaises(OpenRSIError):
                self.check()

    def test_missing_prepared_failed_unsettled_and_zero_call_runs_do_not_pass(self):
        with self.assertRaisesRegex(OpenRSIError, 'cannot be skipped'):
            self.check()
        self.save()
        original = deepcopy(self.record)
        for status in ['prepared', 'running']:
            self.record = deepcopy(original)
            self.record['data']['status'] = status
            self.save()
            with self.subTest(status=status), self.assertRaises(OpenRSIError):
                self.check()
        for usage in [{'model_requests': 0, 'model_accounting_state': 'settled'},
                      {'model_requests': 1, 'model_accounting_state': 'unknown'}]:
            self.record = deepcopy(original)
            self.record['data']['usage'] = usage
            self.save()
            with self.subTest(usage=usage), self.assertRaises(OpenRSIError):
                self.check()

    def test_failed_save_preserves_failure_but_complete_evidence_qualifies(self):
        self.record['data']['status'] = 'failed'
        self.record['data']['execution']['stats']['n_errored_trials'] = 1
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.save()
        metadata = self.path.parent/'run.json'
        doc = json.loads(metadata.read_text())
        doc.update(status='failed', exit_code=1)
        write_json(metadata, doc)
        original = {p: p.read_bytes() for p in (metadata, self.path, self.path.parent/'usage/events.jsonl')}
        decision = self.check(local_run=metadata)
        self.assertEqual(decision['local_run_status'], 'failed')
        self.assertEqual(decision['local_run_path'], str(metadata))
        from openrsi_space.client.local_evidence import bundle
        self.assertEqual(bundle(metadata, self.body)['status'], 'failed')
        from openrsi_space.integrations.dungeness.diagnostics import summarize
        diagnostic = summarize(self.path)
        self.assertEqual(diagnostic['record_status'], 'failed')
        self.assertTrue(diagnostic['local_evidence_precheck_passed'])
        self.assertIn('failed_run_evidence_available', [d['code'] for d in diagnostic['diagnostics']])
        self.assertEqual(original, {p: p.read_bytes() for p in original})

    def test_outer_save_failure_is_preserved_through_upload(self):
        from openrsi_space.client.local_evidence import attach
        from unittest.mock import Mock
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.save()
        metadata = self.path.parent/'run.json'
        doc = json.loads(metadata.read_text()); doc.update(status='failed', exit_code=1)
        write_json(metadata, doc)
        check = self.check(local_run=metadata)
        def upload(*args, document=None, **kwargs):
            if document is None:
                from openrsi_space.client.transport import HTTPFailure
                raise HTTPFailure(404)
            self.assertEqual(document['status'], 'failed')
            return json.dumps({'protocol':document['protocol'], 'digest':digest(document),'private':True})
        with patch('openrsi_space.client.transport.solver_fetch', side_effect=upload):
            attach(Mock(state=self.state, base='https://example.invalid', bearer='synthetic'), self.body, check)

    def test_partial_duplicate_missing_or_mismatched_exchanges_block_before_upload(self):
        self.record['data']['status'] = 'failed'
        for kind in ('missing_response', 'missing_accounting', 'duplicate', 'truncated', 'count', 'wrong_model'):
            self.save()
            events = self.exchanges(self.event)
            if kind == 'missing_response': events.pop(1)
            if kind == 'missing_accounting': events.pop()
            if kind == 'duplicate': events.append(deepcopy(events[-1]))
            if kind == 'wrong_model': events[1]['data']['model'] = 'wrong-model'
            if kind == 'count':
                self.record['data']['usage']['model_requests'] = 2
                write_json(self.path, self.record)
                self.record['data']['usage']['model_requests'] = 1
            text = ''.join(json.dumps(e)+'\n' for e in events)
            if kind == 'truncated': text += '{'
            (self.path.parent/'usage/events.jsonl').write_text(text)
            with self.subTest(kind=kind), self.assertRaises(OpenRSIError):
                self.check(local_run=self.path)

    def test_cancelled_ended_run_can_qualify_but_live_trial_cannot(self):
        self.record['data']['status'] = 'cancelled'
        self.record['data']['execution']['stats'].update(n_completed_trials=0,n_cancelled_trials=1)
        self.save()
        self.assertEqual(self.check()['local_run_status'], 'cancelled')
        for field in ('n_running_trials', 'n_pending_trials'):
            self.record['data']['execution']['stats'][field] = 1
            self.save()
            with self.assertRaises(OpenRSIError): self.check(local_run=self.path)
            self.record['data']['execution']['stats'][field] = 0

    def test_provider_errors_and_missing_events_do_not_count_as_model_success(self):
        self.event['data']['status'] = 'provider_error'
        self.save()
        with self.assertRaises(OpenRSIError):
            self.check()
        (self.path.parent / 'usage/events.jsonl').unlink()
        with self.assertRaises(OpenRSIError):
            self.check()

    def test_every_model_in_ensemble_needs_successful_accounting(self):
        self.body['evaluation']['models'] = [self.body['evaluation']['model'],
                                            {'provider': 'anthropic', 'name': 'claude-opus-5'}]
        agent = self.record['data']['configuration']['sources']['agent']['document']
        agent['model_access'] = {'models': [self.record['data']['model'],
                                           {'provider': 'anthropic', 'request_model': 'claude-opus-5'}]}
        self.save()
        with self.assertRaises(OpenRSIError):
            self.check()
        event = deepcopy(self.event)
        event['data'].update(provider='anthropic', model='claude-opus-5')
        event.update(request_id='req-2', sequence=6)
        self.record['data']['usage']['model_requests'] = 2
        self.save()
        with (self.path.parent / 'usage/events.jsonl').open('a') as f:
            f.write(''.join(json.dumps(e)+'\n' for e in self.exchanges(event)))
        self.assertEqual(self.check()['status'], 'passed')

    def test_broken_records_are_ignored_and_explicit_bad_path_is_actionable(self):
        self.save()
        (self.state / 'local/broken').mkdir()
        (self.state / 'local/broken/run.json').write_text('{')
        self.assertEqual(self.check()['status'], 'passed')
        with self.assertRaisesRegex(OpenRSIError, 'missing or incomplete'):
            self.check(local_run=self.root / 'missing')

    def test_pending_retry_is_preserved_but_changed_request_is_not_exempt(self):
        name = digest({'base': self.base, 'body': self.body}) + '.json'
        write_json(self.state / 'remote/pending' / name, {**self.body, 'request_id': 'saved-request'})
        self.assertEqual(self.check()['status'], 'resuming')
        self.assertEqual(self.check()['request_id'], 'saved-request')
        self.body['evaluation']['max_model_credits'] += 1
        with self.assertRaises(OpenRSIError):
            self.check()

    def test_gate_precedes_model_credential_read_and_submit(self):
        parser, _ = build_parser()
        args = parser.parse_args(['remote', 'submit', str(self.harness), '--prompt-model-token'])
        with patch('openrsi_space.client.evaluations.RemoteClient') as factory, \
                patch('openrsi_space.cli.model_access_input') as credential, redirect_stderr(io.StringIO()):
            factory.return_value.base = self.base
            with self.assertRaises(OpenRSIError):
                remote_command(args, self.state)
            credential.assert_not_called()
            factory.return_value.submit.assert_not_called()

    def test_cli_pass_forwards_completed_local_decision(self):
        self.save()
        parser, _ = build_parser()
        args = parser.parse_args(['remote', 'submit', str(self.harness)])
        with patch('openrsi_space.client.evaluations.RemoteClient') as factory, \
                patch('openrsi_space.cli.model_access_input', return_value=None), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            factory.return_value.base = self.base
            factory.return_value.submit.return_value = {'evaluation_id': '11111111-1111-4111-8111-111111111111'}
            remote_command(args, self.state)
            decision = factory.return_value.submit.call_args.kwargs['local_check']
            self.assertEqual(decision['status'], 'passed')
            self.assertEqual(decision['request_identity'], request_identity(self.body))

    def test_unqualified_submission_does_not_select_a_new_package(self):
        args = build_parser()[0].parse_args(["remote", "submit", str(self.harness), "--platform-funded"])
        with (patch("openrsi_space.client.evaluations.RemoteClient") as client,
              patch("openrsi_space.client.transport.fetch", side_effect=AssertionError("new catalog")),
              redirect_stderr(io.StringIO()), self.assertRaisesRegex(OpenRSIError, "Local Dungeness check")):
            client.return_value.base = self.base
            remote_command(args, self.state)

    def replay_saved(self, body, flags):
        request = {**body, "request_id": "cccccccc-bbbb-4ccc-8ddd-eeeeeeeeeeee"}
        name = digest({"base": self.base, "body": body}) + ".json"
        write_json(self.state / "remote/pending" / name, request)
        args = build_parser()[0].parse_args(["remote", "submit", str(self.harness), *flags])
        with (patch("openrsi_space.client.transport.endpoint", return_value=self.base),
              patch("openrsi_space.client.transport.solver_token", return_value="synthetic"),
              patch("openrsi_space.client.transport.fetch", side_effect=AssertionError("new catalog")),
              patch("openrsi_space.client.transport.solver_fetch", return_value=json.dumps({
                  "evaluation_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "request_id": request["request_id"]})) as send,
              redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO())):
            remote_command(args, self.state)
        send.assert_called_once_with(self.base, "/evaluations", "synthetic", document=request)

    def test_previous_funded_request_without_evidence(self):
        body = request_body(self.harness, self.base, evaluation_overrides={"platform_funded": True})
        self.assertNotIn("local_evidence", body)
        self.replay_saved(body, ["--platform-funded"])

    def test_retired_temporary_request_never_reads_a_new_credential(self):
        from openrsi_space.credentials import TEMPORARY_GRANT
        config = deepcopy(self.body["evaluation"])
        config["llm_access"]["grant_id"] = TEMPORARY_GRANT
        write_json(self.harness / "evaluation.json", config)
        self.replay_saved(request_body(self.harness, self.base), [
            "--prompt-model-token", "--local-run", str(self.root / "removed-run.json")])

    def test_saved_legacy_request_round_trip(self):
        overrides = dict(platform_funded=True, provider="openrouter", model="openai/gpt-5.6-sol")
        body = request_body(self.harness, self.base, evaluation_overrides=overrides)
        body["local_evidence"] = "a" * 64
        body["pricing"] = {**body["pricing"], "previous": True}
        flags = ["--platform-funded", "--provider", overrides["provider"], "--model", overrides["model"]]
        self.replay_saved(body, flags)
        self.replay_saved(body, [*flags, "--problem-release", "v1", "--local-run", str(self.root / "removed-run.json")])

    def test_saved_legacy_request_survives_removal_from_the_installed_catalog(self):
        body = request_body(self.harness, self.base, evaluation_overrides={"platform_funded": True})
        with patch("openrsi_space.client.evaluations.initial_problems", side_effect=OpenRSIError("retired")):
            self.replay_saved(body, ["--platform-funded"])
            self.replay_saved(body, ["--platform-funded", "--problem-release", "v1"])

    def test_unreadable_pending_record_cannot_fall_through_to_new_funding(self):
        from openrsi_space.client.evaluations import pending_submission
        body = request_body(self.harness, self.base, evaluation_overrides={"platform_funded": True})
        path = self.state / "remote/pending" / (digest({"base": self.base, "body": body}) + ".json")
        path.parent.mkdir(parents=True)
        for damaged in ("{", json.dumps({**body, "request_id": "broken"})):
            path.write_text(damaged)
            with self.subTest(data=damaged[:8]), self.assertRaisesRegex(OpenRSIError, "pending submission"):
                pending_submission(self.state, self.base, self.harness, body["evaluation"],
                                   body["publication"], None)
            self.assertEqual(path.read_text(), damaged)

    def test_saved_problem_rejection_explains_safe_recovery(self):
        from openrsi_space.client.transport import HTTPFailure
        error = HTTPFailure(400, {"code": "problem_set_mismatch"})
        error.saved_request_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self.assertIn("confirm", str(error))
        self.assertIn("--state", str(error))

    def test_null_success_cannot_trigger_a_second_submission(self):
        client = RemoteClient(self.state, bearer="synthetic")
        client.base = self.base
        with (patch("openrsi_space.client.transport.solver_fetch",
                    side_effect=[b"null", AssertionError("second submission")]) as send,
              self.assertRaises(OpenRSIError)):
            client.submit(self.harness)
        self.assertEqual(send.call_count, 1)
        self.assertTrue(client.pending_path(self.body).exists())

    def test_resumed_quote_expiry_requires_confirmation_and_never_starts_another_run(self):
        from openrsi_space.client.transport import HTTPFailure
        client = RemoteClient(self.state, bearer="synthetic")
        client.base = self.base
        key = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        request = {**self.body, "request_id": key}
        pending = client.pending_path(self.body)
        quote = self.state / "remote/quotes" / pending.name
        write_json(pending, request)
        write_json(quote, self.body["pricing"])
        decision = self.check()
        for details in ({}, {"reason": "pricing_quote_expired", "request_id": key.replace("a", "b")}):
            with (patch("openrsi_space.client.transport.solver_fetch", side_effect=HTTPFailure(410, details)),
                  self.assertRaises(HTTPFailure)):
                client.submit(self.harness, local_check=decision)
            self.assertTrue(pending.exists() and quote.exists())
        for cached in (True, False):
            write_json(pending, request)
            expired = HTTPFailure(410, {"reason": "pricing_quote_expired", "request_id": key})
            self.assertEqual(quote.exists(), cached)
            with (self.subTest(cached=cached),
                  patch("openrsi_space.client.transport.solver_fetch", side_effect=expired) as send,
                  self.assertRaisesRegex(OpenRSIError, "expired before acceptance")):
                client.submit(self.harness, local_check=decision)
            send.assert_called_once_with(self.base, "/evaluations", "synthetic", document=request)
            self.assertFalse(pending.exists() or quote.exists())

    def test_ambiguous_saved_requests_stop_before_catalog_lookup(self):
        from openrsi_space.client.evaluations import pending_submission
        body = request_body(self.harness, self.base, evaluation_overrides=dict(
            platform_funded=True, provider="openrouter", model="openai/gpt-5.6-sol"))
        for key, folder in (("a", "remote"), ("b", "yukon")):
            saved = {**body, "local_evidence": key * 64}
            name = digest({"base": self.base, "body": saved}) + ".json"
            write_json(self.state / folder / "pending" / name,
                       {**saved, "request_id": key * 8 + "-bbbb-4ccc-8ddd-eeeeeeeeeeee"})
        with (patch("openrsi_space.client.transport.fetch", side_effect=AssertionError("new catalog")),
              self.assertRaisesRegex(OpenRSIError, "Multiple pending")):
            pending_submission(self.state, self.base, self.harness, body["evaluation"],
                               body["publication"], None)

    def test_pending_package_is_scoped_to_origin_and_explicit_selection(self):
        from openrsi_space.client.evaluations import pending_submission
        task = dict(adapter="openrsi-problem-v1", id="alpha", release="retired", judge={"policies": []})
        body = request_body(self.harness, self.base, package_problem=task,
                            evaluation_overrides=dict(platform_funded=True, provider="openrouter",
                                                      model="openai/gpt-5.6-sol"))
        key = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        name = digest({"base": self.base, "body": body}) + ".json"
        write_json(self.state / "remote/pending" / name, {**body, "request_id": key})

        def find(base=self.base, problem="alpha", config=body["evaluation"]):
            return pending_submission(self.state, base, self.harness, config, body["publication"], None,
                                      problem_id=problem)

        self.assertEqual(find(), (key, task))
        self.assertEqual(find(base="https://other.example.test"), (None, None))
        self.assertEqual(find(problem=None), (None, None))
        self.assertEqual(find(problem="beta"), (None, None))
        self.assertEqual(find(config={**body["evaluation"], "max_model_credits": 1}), (None, None))
        (self.harness / "extra.txt").write_text("changed")
        self.assertEqual(find(), (None, None))

    def test_disappearing_pending_operation_cannot_create_a_new_request(self):
        from contextlib import contextmanager
        request_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        client = RemoteClient(self.state, bearer="synthetic")
        client.base = self.base
        path = client.pending_path(self.body)
        write_json(path, {**self.body, "request_id": request_id})
        decision = self.check()

        @contextmanager
        def cleared_by_other_client(locked):
            locked.unlink()
            yield

        with (patch("openrsi_space.client.evaluations.request_lock", cleared_by_other_client),
              patch("openrsi_space.client.transport.solver_fetch", side_effect=AssertionError("new request")),
              self.assertRaisesRegex(OpenRSIError, "disappeared")):
            client.submit(self.harness, local_check=decision)
        self.assertFalse(path.exists())

    def test_funded_sprint_resolves_exact_legacy_contract(self):
        from openrsi_space.compatibility import EVIDENCE_PROTOCOL
        self.record['data']['configuration']['repository'] = {'commit': 'a' * 40}
        self.save()
        parser, _ = build_parser()
        args = parser.parse_args([
            'remote', 'submit', str(self.harness), '--track', 'ecdsa-sprint', '--max-seconds', '1200',
            '--platform-funded', '--provider', 'openrouter', '--model', 'openai/gpt-5.6-sol',
        ])
        catalog = {'problems': self.body['problem_set'], 'tracks': [{
            'id': 'ecdsa-sprint', 'run_limits': {'max_seconds': 1200, 'max_model_credits': 20},
            'problem': {'id': 'ecdsa.fail', 'release': 'v1', 'contract_sha256': digest(self.body['problem_set'])},
        }]}
        def reply(base, route, bearer, *, document=None):
            if route.startswith('/local-evidence/'):
                return json.dumps({'protocol': EVIDENCE_PROTOCOL, 'digest': route.split('/')[-1], 'private': True})
            self.assertEqual(route, '/evaluations')
            self.assertEqual(document['track_id'], 'ecdsa-sprint')
            self.assertEqual(document['problem_set'], self.body['problem_set'])
            self.assertEqual(document['evaluation']['limits']['max_seconds'], 1200)
            self.assertIn('local_evidence', document)
            return json.dumps({'evaluation_id': 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
                               'request_id': document['request_id']})
        with (patch('openrsi_space.client.transport.endpoint', return_value=self.base),
              patch('openrsi_space.client.transport.solver_token', return_value='synthetic'),
              patch('openrsi_space.client.transport.fetch', return_value=json.dumps(catalog)) as lookup,
              patch('openrsi_space.client.transport.solver_fetch', side_effect=reply) as send,
              patch('openrsi_space.client.funding.preflight') as funding,
              redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO())):
            remote_command(args, self.state)
            funding.assert_called_once()
            lookup.assert_called_once()
            self.assertEqual(send.call_count, 2)

    def test_track_is_optional_and_bound_to_retries(self):
        self.assertNotIn('track_id', self.body)
        with self.assertRaisesRegex(OpenRSIError, 'Invalid track_id'):
            request_body(self.harness, self.base, track_id='bad/track')
        self.body['track_id'] = 'ecdsa-sprint'
        name = digest({'base': self.base, 'body': self.body}) + '.json'
        write_json(self.state / 'remote/pending' / name, {**self.body, 'request_id': 'saved-request'})
        self.assertEqual(self.check()['status'], 'resuming')
        del self.body['track_id']
        with self.assertRaises(OpenRSIError):
            self.check()

    def test_source_change_after_check_fails_before_network(self):
        self.save()
        decision = self.check()
        (self.harness / 'extra.txt').write_text('changed after credential prompt')
        with patch('openrsi_space.client.transport.endpoint', return_value=self.base):
            client = RemoteClient(self.state, bearer='synthetic')
        with patch('openrsi_space.client.transport.solver_fetch') as network:
            with self.assertRaisesRegex(OpenRSIError, 'changed after its local check'):
                client.submit(self.harness, local_check=decision)
            network.assert_not_called()

    def test_decision_stays_local_and_retries_keep_request_id(self):
        self.save()
        decision = self.check()
        with patch('openrsi_space.client.transport.endpoint', return_value=self.base):
            client = RemoteClient(self.state, bearer='synthetic')
        requests = []
        def accept(base, route, bearer, *, document, **kwargs):
            requests.append(document)
            self.assertNotIn('local_check', document)
            return json.dumps({'evaluation_id': 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
                               'request_id': document['request_id']}).encode()
        with patch('openrsi_space.client.transport.solver_fetch', side_effect=accept):
            accepted = client.submit(self.harness, local_check=decision)
            self.assertEqual(client.session(accepted['evaluation_id'])['local_check']['status'], 'passed')
            self.path.unlink()
            retry = self.check()
            self.assertEqual(retry['status'], 'resuming')
            client.submit(self.harness, local_check=retry)
        self.assertEqual(requests[0]['request_id'], requests[1]['request_id'])
        self.assertEqual(client.session(accepted['evaluation_id'])['local_check']['status'], 'passed')

    def test_skip_flag_is_no_longer_accepted(self):
        parser, _ = build_parser()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['remote', 'submit', str(self.harness), '--skip-local-check'])
