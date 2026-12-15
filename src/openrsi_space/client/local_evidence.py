"""Export a private readiness transcript, separate from public harness source.

This is a solver-authored claim. It is not an attestation or a replay proof.
"""
from openrsi_space.compatibility import EVIDENCE_PROTOCOL
import hashlib
import io
import json
import sys
import uuid
from pathlib import Path
from openrsi_space.common import OpenRSIError, canonical
from openrsi_space.contracts.local_evidence import KINDS
from openrsi_space.contracts.results import digest
from .local_check import _check_calls, _check_record_metadata, _check_usage

MAX_BYTES = 192 * 1024 * 1024
READINESS_MAX_BYTES = 192 * 1024 * 1024
EXPORT_LINE_ERROR = 'A local event exceeds 192 MiB. Use a shorter readiness test.'
EXPORT_LIMIT_ERROR = ('Private local evidence exceeds the upload limit. Run a shorter local readiness test; '
                      'logs are not silently truncated.')
PAYLOAD_KEYS = {
    'model.request': {'model', 'provider', 'operation', 'request'},
    'model.response': {'model', 'provider', 'operation', 'status', 'content_type', 'response'},
    'model.accounting': {'model', 'provider', 'status', 'accounting_method', 'total_tokens',
                         'input_tokens', 'output_tokens', 'normalized_usd', 'billed_usd', 'billing_source',
                         'upstream_request_id'},
    'evaluation.completed': {'status', 'score', 'metrics'},
}


def _project(event):
    keys = PAYLOAD_KEYS[event['kind']]
    return {'kind': event['kind'], 'request_id': event.get('request_id'), 'sequence': event.get('sequence'),
            'data': {k: v for k, v in event.get('data', {}).items() if k in keys}}


def _text_event(raw):
    """Parse one transcript line as UTF-8 text.

    Text mode also ends a line at a bare carriage return, which JSON bytes take as white space.
    A line it would split is refused: a piece fails to parse, or more than one event is left.
    """
    text = raw.decode()
    if '\r' not in text:
        return json.loads(text)
    event, = map(json.loads, io.StringIO(text, newline=None))
    return event


def _read_and_validate_once(record_path, data, models):
    run_id = data['run_id']
    events, raw_size, export_size, export_error = [], 0, 0, None
    # Bytes, so no locale or newline setting changes what is read. Nothing opens the file again.
    with (record_path.parent / 'usage/events.jsonl').open('rb') as stream:
        while raw := stream.readline(READINESS_MAX_BYTES + 1):
            if len(raw) > READINESS_MAX_BYTES:
                raise OpenRSIError('Local evidence exceeds 192 MiB; use a shorter readiness run.')
            if export_error is None and len(raw) > MAX_BYTES:
                export_error = OpenRSIError(EXPORT_LINE_ERROR)
            try:
                event = _text_event(raw)
            except ValueError as error:
                # Readiness parses bytes. Its errors take precedence over text export errors.
                event = json.loads(raw)
                if export_error is None:
                    export_error = error
            if not isinstance(event, dict):
                raise OpenRSIError('A retained local event is malformed.')
            if event.get('run_id') != run_id or event.get('kind') not in KINDS:
                continue
            event_data = event.get('data')
            raw_item = {'kind': event['kind'], 'request_id': event.get('request_id'),
                        'sequence': event.get('sequence'), 'data': event_data}
            if isinstance(event_data, dict):
                item = _project(event)
                item_size = len(canonical(item))
                raw_item_size = item_size if len(item['data']) == len(event_data) else len(canonical(raw_item))
            else:
                item = raw_item
                item_size = raw_item_size = len(canonical(raw_item))
            raw_size += raw_item_size
            if raw_size > READINESS_MAX_BYTES:
                raise OpenRSIError('Local evidence exceeds 192 MiB; use a shorter readiness run.')
            if len(events) >= 6000:
                raise OpenRSIError('Local evidence exceeds 6000 events; use a shorter readiness run.')
            export_size += item_size
            if export_error is None and export_size > MAX_BYTES:
                export_error = OpenRSIError(EXPORT_LIMIT_ERROR)
            events.append(item)
    _check_calls(data, events, models)
    if export_error is not None:
        raise export_error
    return events, export_size


def bundle(path, body, *, tools_sha256=None):
    record_path, record, check = _check_record_metadata(Path(path), body, tools_sha256=tools_sha256)
    data = record['data']
    _check_usage(data)
    events, size = _read_and_validate_once(record_path, data, check['models'])
    document = {'protocol':EVIDENCE_PROTOCOL, 'source_digest':body['source']['digest'],
                'problem_digest':digest(body['problem_set']), 'models':check['models'],
                'run_id':check['run_id'], 'runtime_revision':check.get('runtime_revision') or record['data']['configuration']['repository'].get('commit') or 'unknown',
                'status':check['local_run_status'], 'events':[], 'local_budget_cap_usd':check['local_budget_cap_usd']}
    # The empty array already accounts for the brackets. Add its items and commas.
    if len(canonical(document)) + size + len(events) - 1 > MAX_BYTES:
        raise OpenRSIError('Private local evidence exceeds 192 MiB. Use a shorter local readiness run.')
    document['events'] = events
    return document


def attach(client, body, local_check):
    if not local_check:
        raise OpenRSIError('Platform funding requires a local readiness record. Use --local-run PATH; no remote run was submitted.')
    from .local_check import pending_request
    saved = pending_request(client.state, body, client.base) if local_check.get('record_path') else None
    if saved is not None and saved.get('local_evidence'):
        # Explicit --local-run on a retry must not upload the same evidence again.
        body['local_evidence'] = saved['local_evidence']
        return
    if local_check.get('local_evidence'):
        # Resume the same operation with the same immutable uploaded evidence.
        body['local_evidence'] = local_check['local_evidence']
        return
    if not local_check.get('record_path'):
        raise OpenRSIError('The saved request has no local evidence. Supply --local-run PATH; no new run was submitted.')
    from . import transport
    print('Preparing local-run evidence; no remote inference has started.',file=sys.stderr,flush=True)
    tools_sha256 = local_check.get('tools_sha256')
    document = bundle(local_check.get('local_run_path') or local_check['record_path'], body,
                      **({'tools_sha256': tools_sha256} if tools_sha256 is not None else {}))
    raw_document = canonical(document)
    size = len(raw_document)
    expected = hashlib.sha256(raw_document).hexdigest()
    del raw_document
    reused = False
    try:
        try:
            reply = json.loads(transport.solver_fetch(client.base, '/local-evidence/' + expected, client.bearer))
            reused = True
        except transport.HTTPFailure as error:
            if error.status != 404:
                raise
            print(f'Uploading local-run evidence ({size/1048576:.1f} MiB)...',
                  file=sys.stderr, flush=True)
            reply = json.loads(transport.solver_fetch(client.base, '/local-evidence', client.bearer, document=document))
    except transport.HTTPFailure as error:
        from .state import private_json
        from openrsi_space.common import now
        error.before_evaluation = True
        diagnostic = client.state / 'remote/diagnostics' / ('upload-' + str(uuid.uuid4()) + '.json')
        try:
            private_json(diagnostic, {'schema_version':1, 'at':now(), 'operation':'local_evidence_upload',
                'request_id':None, 'http_status':error.status, 'details':error.details})
            error.diagnostic_path = diagnostic
        except OSError:
            error.diagnostic_write_failed = True
        raise
    if reply != {'protocol':EVIDENCE_PROTOCOL,'digest':expected,'private':True}:
        raise OpenRSIError('Local evidence upload returned an invalid binding.')
    body['local_evidence'] = expected
    print(('Reusing retained local-run evidence' if reused else 'Local-run evidence uploaded') +
          '; submission screening has not started yet.', file=sys.stderr, flush=True)
