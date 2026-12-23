"""Private evidence export uses only a selected local run's recorded events."""
import json
from pathlib import Path
from unittest.mock import patch
from test_local_check import LocalCheckTests
from openrsi_space.client.local_check import recorded_events
from openrsi_space.client.local_evidence import bundle
from openrsi_space.common import OpenRSIError, canonical


class EvidenceExportTests(LocalCheckTests):
    def test_funded_package_uses_recorded_source_models_cap_and_events(self):
        self.check_funded_package("consensus-fast-full")

    def test_sprint_resolves_funded_package_and_binds_track(self):
        self.check_funded_package("ecdsa.fail", track="ecdsa-sprint")

    def check_funded_package(self, problem, track=None):
        from contextlib import redirect_stderr, redirect_stdout
        import io
        from openrsi_space.common import write_json
        from openrsi_space.contracts.results import digest
        from openrsi_space.client.evaluations import funded_package
        from openrsi_space.client.local_check import validate_record
        task = dict(adapter="openrsi-problem-v1", id=problem, judge={"policies": []},
                    release="draft-v1", source_sha256="a" * 64)
        tools = "b" * 64
        catalog = {"problems": [task], "funded_packages": {digest([task]): {"tools_sha256": tools}}}
        if track:
            catalog["tracks"] = [{"id": track, "problem": {"id": problem, "release": task["release"],
                                  "contract_sha256": digest([task])},
                                  "run_limits": {"max_seconds": 1200, "max_model_credits": 20}}]
        with patch("openrsi_space.client.transport.fetch", return_value=json.dumps(catalog)):
            self.assertEqual(funded_package(self.base, task["id"]), (task, tools))
            with self.assertRaises(OpenRSIError):
                funded_package(self.base, "other")
            if track:
                with self.assertRaisesRegex(OpenRSIError, "differ"):
                    funded_package(self.base, "other", track_id=track)
                with self.assertRaisesRegex(OpenRSIError, "1200"):
                    funded_package(self.base, problem, track_id=track,
                                   evaluation={"limits": {"max_seconds": 1201}, "max_model_credits": 2})
                self.assertEqual(funded_package(self.base, problem, track_id=track), (task, tools))
                with self.assertRaisesRegex(OpenRSIError, "1200"):
                    funded_package(self.base, problem, track_id=track,
                                   evaluation={"limits": {"max_seconds": 1200}, "max_model_credits": 21})
                for invalid in ({**catalog, "funded_packages": {}},
                                {**catalog, "problems": [{**task, "release": "other"}]}):
                    with patch("openrsi_space.client.transport.fetch", return_value=json.dumps(invalid)):
                        with self.assertRaisesRegex(OpenRSIError, "unique platform-funded package"):
                            funded_package(self.base, None, track_id=track)
        folder = self.path.parent
        self.path = folder / "output/record.json"
        self.body["problem_set"] = [task]
        self.body["evaluation"].update(model=dict(provider="openrouter", name="openai/gpt-5.6-sol"),
                                       max_model_credits=2)
        model = dict(provider="openai", name="gpt-5.6-sol")
        self.record = dict(type="package-run", id="local-test", data=dict(run_id="local-test",
            status="completed", problem={**task, "tools_sha256": tools},
            usage=dict(model_requests=1, model_accounting_state="settled")))
        self.save()
        write_json(folder / "spec.json", dict(run_id="local-test", package=self.record["data"]["problem"],
            model_access=dict(mode="live", primary_model={**model, "reasoning_effort": "none"},
                              allowed_models=[["openai", "gpt-5.6-sol"]]), limits=dict(max_model_credits=2)))
        meta = dict(id="local-test", runner="dungeness-run-package", evidence="local-development",
                    local_evidence_eligible=True, status="completed", record_path=str(self.path),
                    harness=dict(version=self.body["source"]["digest"]), dungeness_commit="c" * 40,
                    evaluation=dict(model=model, max_model_credits=2))
        write_json(folder / "run.json", meta)
        exported = bundle(folder, self.body, tools_sha256=tools)
        self.assertEqual(exported["problem_digest"], digest([task]))
        self.assertEqual(exported["runtime_revision"], "c" * 40)
        self.assertEqual(exported["local_budget_cap_usd"], 2)
        self.assertEqual(exported["models"], [model])
        self.assertEqual(len(exported["events"]), 3)
        from openrsi_space.cli import build_parser, remote_command
        from openrsi_space.client.local_evidence import EVIDENCE_PROTOCOL
        args = build_parser()[0].parse_args([
            "remote", "submit", str(self.harness), "--platform-funded",
            *(["--track", track, "--max-seconds", "1200"] if track else ["--problem", problem]),
            "--provider", "openrouter", "--model", "openai/gpt-5.6-sol", "--budget", "2",
            "--local-run", str(folder / "run.json"),
        ])
        sent = []
        def submit(base, route, bearer, *, document=None):
            if route == "/local-evidence/" + digest(exported):
                return json.dumps(dict(protocol=EVIDENCE_PROTOCOL, digest=digest(exported), private=True))
            self.assertEqual(route, "/evaluations")
            sent.append(document)
            return json.dumps(dict(evaluation_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
                                   request_id=document["request_id"]))
        with (patch("openrsi_space.client.transport.endpoint", return_value=self.base),
              patch("openrsi_space.client.transport.solver_token", return_value="synthetic"),
              patch("openrsi_space.client.transport.fetch", return_value=json.dumps(catalog)),
              patch("openrsi_space.client.funding.preflight"),
              patch("openrsi_space.client.transport.solver_fetch", side_effect=submit),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            remote_command(args, self.state)
            # Retirement can remove both the contract and its track from discovery.
            with patch("openrsi_space.client.transport.fetch", side_effect=AssertionError("new catalog")):
                remote_command(args, self.state)
                args.local_run = None
                remote_command(args, self.state)
            self.assertEqual(sent, [sent[0]] * 3)
        self.assertEqual(sent[0]["problem_set"], [task])
        self.assertEqual(sent[0].get("track_id"), track)
        self.assertEqual(sent[0]["judge"], task["judge"])
        self.assertEqual(sent[0]["local_evidence"], digest(exported))
        with self.assertRaisesRegex(ValueError, "tools"):
            validate_record(folder, self.body, tools_sha256="d" * 64)
        self.body["evaluation"]["max_model_credits"] = 3
        with self.assertRaisesRegex(ValueError, "below"):
            validate_record(folder, self.body, tools_sha256=tools)
        task["source_sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "release"):
            validate_record(folder, self.body, tools_sha256=tools)

    def rejection_trace(self):
        from copy import deepcopy
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.record['data']['usage']['model_requests'] = 2
        self.save()
        success = self.exchanges(self.event)
        failed = deepcopy(success)
        for event in failed:
            event['request_id'] = 'rejected-call'
            event['sequence'] += 3
        failed[1]['data'].update(status='provider_error', response={
            'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'Try later.'}})
        failed[2]['data'].update(status='provider_error', total_tokens=0, normalized_usd=0)
        return success + failed

    def test_export_keeps_settled_rejections_and_successful_exchanges(self):
        events = self.rejection_trace()
        log = self.path.parent / 'usage/events.jsonl'
        for tokens, spent in ((0, 0), (10, .01)):
            events[-1]['data'].update(total_tokens=tokens, normalized_usd=spent)
            log.write_text(''.join(json.dumps(e)+'\n' for e in events))
            exported = bundle(self.path, self.body)
            self.assertEqual(len(exported['events']), 6)
            self.assertEqual(exported['events'][-1]['data']['status'], 'provider_error')
            self.assertEqual(exported['events'][-1]['data']['normalized_usd'], spent)

    def test_failed_exchange_needs_complete_settled_accounting_and_a_success(self):
        from copy import deepcopy
        from openrsi_space.contracts.local_evidence import validate_exchanges
        raw = self.rejection_trace()
        models = [{'provider': 'openai', 'name': 'gpt-5.6-sol'}]
        events = [{k:v for k,v in e.items() if k != 'run_id'} for e in raw]
        validate_exchanges(events, models)
        invalid = [events[3:], events[:-1]]
        for change in ({'accounting_method': 'unavailable'}, {'total_tokens': None},
                       {'total_tokens': -1}, {'total_tokens': True}, {'normalized_usd': None},
                       {'normalized_usd': -1}, {'normalized_usd': float('nan')}, {'status': 'unknown'},
                       {'status': []}, {'status': {}}, {'provider': []}, {'model': {}}):
            bad = deepcopy(events)
            bad[-1]['data'].update(change)
            invalid.append(bad)
        bad = deepcopy(events)
        for event in bad[3:]:
            event['data']['model'] = 'undeclared-model'
        invalid.append(bad)
        for bad in invalid:
            with self.subTest(events=bad), self.assertRaises(OpenRSIError):
                validate_exchanges(bad, models)

    def test_export_preserves_recorded_cap_even_when_spending_and_remote_cap_are_lower(self):
        self.record['data']['configuration']['resolved']['limits']['max_usd'] = 2
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.event['data']['normalized_usd'] = 1.73
        self.body['evaluation']['max_model_credits'] = 1.9
        self.save()
        self.assertEqual(bundle(self.path, self.body)['local_budget_cap_usd'], 2)

    def test_failed_upload_retains_safe_diagnostics_without_claiming_a_saved_request(self):
        from unittest.mock import Mock
        from openrsi_space.client.local_evidence import attach
        from openrsi_space.client.transport import HTTPFailure
        client=Mock(state=self.state,base='https://example.invalid',bearer='private-token')
        failure=HTTPFailure(400,{'code':'local_evidence_not_private',
            'evidence_findings':[{'event_index':0,'line':1,'rule':'embedded-credential','value':'private-token'}]})
        with patch('openrsi_space.client.local_evidence.bundle',return_value={}), \
                patch('openrsi_space.client.transport.solver_fetch',side_effect=failure):
            with self.assertRaises(HTTPFailure) as error:
                attach(client,self.body,{'record_path':str(self.path)})
        self.assertIn('before evaluation submission',str(error.exception))
        self.assertNotIn('saved request',str(error.exception))
        saved=json.loads(error.exception.diagnostic_path.read_text())
        self.assertEqual(saved['operation'],'local_evidence_upload')
        self.assertIsNone(saved['request_id'])
        self.assertNotIn('private-token',json.dumps(saved))
        self.assertFalse((self.state/'remote/pending').exists())

    def test_retry_with_explicit_local_run_reuses_original_binding(self):
        from types import SimpleNamespace
        from openrsi_space.client.local_evidence import attach
        client = SimpleNamespace(state=self.state, base='https://example.invalid', bearer='synthetic')
        with patch('openrsi_space.client.local_check.pending_request', return_value={'local_evidence': 'a'*64}), \
                patch('openrsi_space.client.local_evidence.bundle') as bundle_mock, \
                patch('openrsi_space.client.transport.solver_fetch') as network:
            attach(client, self.body, {'record_path': str(self.path)})
        self.assertEqual(self.body['local_evidence'], 'a'*64)
        bundle_mock.assert_not_called()
        network.assert_not_called()

    def test_lookup_reuses_uploaded_bundle_after_lost_response_or_changed_budget(self):
        from types import SimpleNamespace
        from openrsi_space.client.local_evidence import attach
        from openrsi_space.contracts.results import digest
        from openrsi_space.client.transport import HTTPFailure
        client = SimpleNamespace(state=self.state, base='https://example.invalid', bearer='synthetic')
        doc = {'synthetic': True}
        binding = {'protocol': 'catalyst-local-evidence-v1', 'digest': digest(doc), 'private': True}
        for exists in (True, False):
            calls = []
            def fetch(base, route, bearer, **kwargs):
                calls.append((route, kwargs))
                if route.endswith('/'+digest(doc)) and not exists:
                    raise HTTPFailure(404)
                return json.dumps(binding).encode()
            with patch('openrsi_space.client.local_evidence.bundle', return_value=doc), \
                    patch('openrsi_space.client.local_evidence.canonical', wraps=canonical) as encode, \
                    patch('openrsi_space.client.transport.solver_fetch', side_effect=fetch):
                attach(client, self.body, {'record_path': str(self.path)})
            encode.assert_called_once_with(doc)
            self.assertEqual(len(calls), 1 if exists else 2)
            self.assertEqual(calls[0], ('/local-evidence/' + digest(doc), {}))
            if not exists:
                self.assertEqual(calls[1], ('/local-evidence', {'document': doc}))
            self.assertEqual(self.body['local_evidence'], digest(doc))

    def test_old_skipped_decision_cannot_omit_evidence_upload(self):
        from openrsi_space.client.local_evidence import attach
        from unittest.mock import Mock
        with patch('openrsi_space.client.transport.solver_fetch') as network:
            with self.assertRaisesRegex(OpenRSIError, 'no local evidence'):
                attach(Mock(), self.body, {'status': 'skipped'})
            network.assert_not_called()

    def test_subscription_export_keeps_local_identity_for_funded_equivalent(self):
        self.record['data']['model'] = {'provider': 'openai-chatgpt', 'request_model': 'gpt-6-astra',
                                         'defaults': {'reasoning_effort': 'high'}}
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.body['evaluation'].update(model={'provider': 'openrouter', 'name': 'openai/gpt-6-astra',
                                              'reasoning_effort': 'high'}, max_model_credits=10)
        self.event.update(sequence=3, request_id='req-1')
        self.event['data'].update(provider='openai-chatgpt', model='gpt-6-astra', normalized_usd=10,
                                  billed_usd=0)
        self.save()
        exported = bundle(self.path, self.body)
        self.assertEqual(exported['models'], [{'provider': 'openai-chatgpt', 'name': 'gpt-6-astra',
                                               'reasoning_effort': 'high'}])
        self.assertEqual(exported['events'][0]['data']['provider'], 'openai-chatgpt')
        self.body['evaluation']['max_model_credits'] = 10.000001
        self.assertEqual(bundle(self.path, self.body)['models'], exported['models'])
        self.body['evaluation']['model']['reasoning_effort'] = 'medium'
        with self.assertRaisesRegex(ValueError, 'reasoning'):
            bundle(self.path, self.body)

    def test_exports_only_same_run_known_events_with_model_payloads(self):
        self.record['data']['configuration']['repository']={'commit':'1'*40}
        self.event['data']['normalized_usd']=100
        self.event['data']['credentials'] = 'DO-NOT-UPLOAD'
        self.save()
        events=[*self.exchanges(self.event),
                {**self.event,'run_id':'other-run','sequence':4},
                {'run_id':'local-test','kind':'private.env','data':{'value':'DO-NOT-UPLOAD'},'sequence':5}]
        (self.path.parent/'usage/events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
        result=bundle(self.path,self.body)
        self.assertEqual(len(result['events']),3)
        self.assertNotIn('DO-NOT-UPLOAD',json.dumps(result))
        self.assertEqual(result['events'][2]['sequence'],3)

    def test_changed_source_cannot_export_as_matching_readiness(self):
        self.save()
        self.body['source']['digest']='b'*64
        with self.assertRaises(ValueError):
            bundle(self.path,self.body)

    def test_openrouter_export_preserves_charge_without_matching_remote_budget(self):
        model = {'provider': 'openrouter', 'name': 'example/model'}
        self.body['evaluation'].update(model=model, max_model_credits=20)
        self.record['data']['model'] = {'provider': 'openrouter', 'request_model': model['name']}
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.event.update(sequence=3, request_id='req-1')
        self.event['data'].update(provider='openrouter', model=model['name'], normalized_usd=100,
                                  billed_usd=19.999999, billing_source='openrouter_usage', upstream_request_id='gen-one')
        self.save()
        exported = bundle(self.path, self.body)
        self.assertEqual(exported['events'][2]['data']['billed_usd'], 19.999999)
        self.event['data']['billed_usd'] = 20
        self.save()
        exported = bundle(self.path, self.body)
        self.assertEqual(exported['events'][2]['data']['billed_usd'], 20)
        del self.event['data']['billing_source']
        self.save()
        with self.assertRaisesRegex(OpenRSIError, 'provider-reported cost'):
            bundle(self.path, self.body)

    def test_private_bundle_limit_includes_envelope_and_rejects_overflow(self):
        from openrsi_space.client.local_evidence import MAX_BYTES
        self.assertEqual(MAX_BYTES, 192 * 1024 * 1024)
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.event['data']['normalized_usd'] = 100
        self.save()
        document = bundle(self.path, self.body)
        size = len(canonical(document))
        with patch('openrsi_space.client.local_evidence.MAX_BYTES', size):
            self.assertEqual(len(canonical(bundle(self.path, self.body))), size)
        with patch('openrsi_space.client.local_evidence.MAX_BYTES', size - 1):
            with self.assertRaisesRegex(OpenRSIError, '^Private local evidence exceeds 192 MiB'):
                bundle(self.path, self.body)
        event_size = sum(len(canonical(event)) for event in document['events'])
        with patch('openrsi_space.client.local_evidence.MAX_BYTES', event_size - 1):
            with self.assertRaisesRegex(OpenRSIError, '^Private local evidence exceeds the upload limit'):
                bundle(self.path, self.body)

    def test_standard_bundle_opens_each_input_once(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        with patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opens:
            bundle(self.path.parent, self.body)
        self.assertEqual([call.args[0] for call in opens.call_args_list], [
            self.path.parent / 'run.json', self.path, self.path.parent / 'usage/events.jsonl',
        ])

    def test_large_log_preserves_projection_and_exact_event_limit(self):
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.record['data']['usage']['model_requests'] = 1000
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        response = 'Recorded response • ' * 500
        with log.open('w', encoding='utf-8', newline='\r\n') as stream:
            for i in range(1000):
                request, reply, accounting = self.exchanges({
                    **self.event, 'request_id': f'call-{i}', 'sequence': 3 * i + 3,
                })
                reply['data'].update(response=response, unexported='drop me')
                for event in (request, reply, accounting):
                    stream.write(json.dumps(event, ensure_ascii=False) + '\n')
            for sequence in range(3001, 6001):
                stream.write(json.dumps({
                    'run_id': self.event['run_id'], 'kind': 'evaluation.completed', 'sequence': sequence,
                    'data': {'score': 1, 'internal': 'drop me'},
                }) + '\n')
        retained = recorded_events(self.path, self.event['run_id'])
        exported = bundle(self.path.parent, self.body)['events']
        self.assertEqual(len(exported), 6000)
        self.assertEqual(exported[1]['data']['response'], response)
        self.assertEqual(retained[1]['data']['unexported'], 'drop me')
        self.assertEqual(exported[-1]['data'], {'score': 1})
        for raw, projected in zip(retained, exported):
            self.assertEqual(projected, {**raw, 'data': {
                key: value for key, value in raw['data'].items() if key not in ('unexported', 'internal')
            }})
        with log.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({**self.event, 'kind': 'evaluation.completed', 'sequence': 6001}) + '\n')
        with self.assertRaisesRegex(OpenRSIError, '^Local evidence exceeds 6000 events;'):
            bundle(self.path, self.body)

    def test_export_line_limit_checks_ignored_events_after_readiness(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        with log.open('ab') as stream:
            stream.write(b'{"run_id":"other","padding":"' + b'x' * 3000 + b'"}\n')
        with patch('openrsi_space.client.local_evidence.MAX_BYTES', 2000):
            with self.assertRaisesRegex(OpenRSIError, '^A local event exceeds 192 MiB'):
                bundle(self.path, self.body)
            self.record['data']['usage']['model_requests'] = 2
            self.path.write_text(json.dumps(self.record))
            with self.assertRaisesRegex(ValueError, '^retained exchanges do not match'):
                bundle(self.path, self.body)

    def test_binary_ready_log_can_fail_legacy_text_decoding(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        original = log.read_bytes()
        for extra, error, message in (
            (b'\xef\xbb\xbf{"run_id":"other"}\n', json.JSONDecodeError, 'Unexpected UTF-8 BOM'),
            (b'{"run_id":"other","raw":"\xed\xa0\x80"}\n', UnicodeDecodeError, 'invalid continuation byte'),
            (b'{"run_id":"other"}\r\r\n', json.JSONDecodeError, 'Expecting value'),
        ):
            with self.subTest(extra=extra):
                log.write_bytes(original + extra)
                self.assertEqual(len(recorded_events(self.path, self.event['run_id'])), 3)
                with self.assertRaisesRegex(error, message):
                    bundle(self.path, self.body)

    def test_readiness_failure_precedes_text_only_parse_errors(self):
        self.record['data']['usage']['model_requests'] = 2
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        original = log.read_bytes()
        for extra in (b'\xef\xbb\xbf{"run_id":"other"}\n', b'{"run_id":"other"}\r\r\n'):
            with self.subTest(extra=extra):
                log.write_bytes(original + extra)
                with self.assertRaisesRegex(ValueError, '^retained exchanges do not match'):
                    bundle(self.path, self.body)

    def test_usage_failure_precedes_missing_run_id(self):
        del self.record['data']['run_id']
        self.record['data']['usage']['model_requests'] = 0
        self.save()
        with self.assertRaisesRegex(ValueError, '^no model requests were accounted'):
            bundle(self.path, self.body)

    def test_non_object_payload_fails_exchange_validation(self):
        self.save()
        events = self.exchanges(self.event)
        events[1]['data'] = None
        log = self.path.parent / 'usage/events.jsonl'
        log.write_text(''.join(json.dumps(event) + '\n' for event in events))
        with self.assertRaisesRegex(OpenRSIError, 'Local evidence contains an unsupported event'):
            bundle(self.path, self.body)

    def test_bare_carriage_returns_do_not_split_readiness_records(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        log.write_bytes(log.read_bytes().replace(b'\n', b'\r'))
        with self.assertRaisesRegex(json.JSONDecodeError, 'Extra data'):
            bundle(self.path, self.body)

    def test_export_encoding_does_not_override_binary_readiness(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        with log.open('ab') as stream:
            stream.write(b'{"run_id":"other","text":"\xe9"}\n')
        original_open = Path.open

        def open_latin1(path, mode='r', *args, **kwargs):
            if path == log and mode == 'r':
                kwargs['encoding'] = 'latin-1'
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, 'open', open_latin1):
            with self.assertRaises(UnicodeDecodeError):
                bundle(self.path, self.body)

    def test_export_resolves_record_link_before_selecting_log(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        wrapper = self.path.parent / 'run.json'
        log = self.path.parent / 'usage/events.jsonl'
        alias = self.path.parent / 'alias'
        (alias / 'usage').mkdir(parents=True)
        (alias / 'record.json').symlink_to(self.path)
        metadata = json.loads(wrapper.read_text())
        metadata['record_path'] = str(alias / 'record.json')
        wrapper.write_text(json.dumps(metadata))
        events = self.exchanges(self.event)
        events[1]['data']['response'] = 'Readiness log alongside the alias'
        (alias / 'usage/events.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in events))
        expected = bundle(self.path, self.body)
        selections = {wrapper: [wrapper, self.path, log], alias: [self.path, log],
                      alias / 'record.json': [self.path, log]}
        for selected, inputs in selections.items():
            with self.subTest(selected=selected):
                with patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opens:
                    self.assertEqual(bundle(selected, self.body), expected)
                self.assertEqual([call.args[0] for call in opens.call_args_list], inputs)

        # The log beside the link is valid, but it is not the record's own.
        log.write_text('')
        for selected in selections:
            with self.subTest(selected=selected), self.assertRaisesRegex(OpenRSIError, 'complete model exchanges'):
                bundle(selected, self.body)

    def two_exchanges(self):
        return self.exchanges(self.event) + self.exchanges({**self.event, 'request_id': 'req-2', 'sequence': 6})

    def test_non_utf8_locale_exports_the_validated_log_after_replacement(self):
        from openrsi_space.client import local_evidence
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        events = self.exchanges(self.event)
        events[1]['data']['response'] = {'content': 'Réponse enregistrée • 記録'}
        log.write_text(''.join(json.dumps(event, ensure_ascii=False) + '\n' for event in events), encoding='utf-8')
        expected = bundle(self.path, self.body)
        self.assertEqual(expected['events'][1]['data']['response'], events[1]['data']['response'])
        original_open, check_calls = Path.open, local_evidence._check_calls

        def open_latin1(path, mode='r', *args, **kwargs):
            if 'b' not in mode:
                kwargs['encoding'] = 'latin-1'
            return original_open(path, mode, *args, **kwargs)

        def check_then_replace(*args):
            calls = check_calls(*args)
            log.write_bytes(''.join(json.dumps(event) + '\n' for event in self.two_exchanges()).encode())
            return calls

        with patch.object(Path, 'open', open_latin1), patch.object(local_evidence, '_check_calls', check_then_replace):
            self.assertEqual(bundle(self.path, self.body), expected)
        self.assertEqual(len(recorded_events(self.path, self.event['run_id'])), 6)

    def test_carriage_returns_do_not_reopen_the_log(self):
        self.record['data']['configuration']['repository'] = {}
        self.save()
        log = self.path.parent / 'usage/events.jsonl'
        original = log.read_bytes()
        expected = bundle(self.path, self.body)
        for content, error in ((original[:-1] + b'\r', None), (b'{\r' + original[1:], json.JSONDecodeError)):
            with self.subTest(content=content):
                log.write_bytes(content)
                self.assertEqual(len(recorded_events(self.path, self.event['run_id'])), 3)
                with patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opens:
                    if error is None:
                        self.assertEqual(bundle(self.path, self.body), expected)
                    else:
                        with self.assertRaises(error):
                            bundle(self.path, self.body)
                self.assertEqual([call.args[0] for call in opens.call_args_list], [self.path, log])

    def test_record_naming_another_record_exports_only_itself(self):
        from copy import deepcopy
        self.record['data']['configuration']['repository'] = {'commit': '1'*40}
        self.save()
        other = self.root / 'other/record.json'
        newer = deepcopy(self.record)
        newer['data']['configuration']['repository'] = {'commit': '2'*40}
        newer['data']['usage']['model_requests'] = 2
        (other.parent / 'usage').mkdir(parents=True)
        other.write_text(json.dumps(newer))
        (other.parent / 'usage/events.jsonl').write_text(
            ''.join(json.dumps(event) + '\n' for event in self.two_exchanges()))
        expected = bundle(self.path, self.body)
        self.path.write_text(json.dumps({**self.record, 'id': 'local-test', 'status': 'completed',
                                         'record_path': str(other)}))
        wrapper = self.path.parent / 'run.json'
        with patch.object(Path, 'open', autospec=True, side_effect=Path.open) as opens:
            exported = bundle(wrapper, self.body)
        self.assertEqual(exported, expected)
        self.assertEqual(exported['runtime_revision'], '1'*40)
        self.assertEqual([call.args[0] for call in opens.call_args_list],
                         [wrapper, self.path, self.path.parent / 'usage/events.jsonl'])
