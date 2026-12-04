"""Export a private readiness transcript, separate from public harness source.

This is a solver-authored claim. It is not an attestation or a replay proof.
"""
from openrsi_space.compatibility import EVIDENCE_PROTOCOL
import hashlib
import json
import sys
import uuid
from pathlib import Path
from openrsi_space.common import OpenRSIError, canonical
from openrsi_space.contracts.local_evidence import KINDS, validate_exchanges
from openrsi_space.contracts.results import digest
from .local_check import _EventLog, _record, _validate_record

MAX_BYTES = 192 * 1024 * 1024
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


def _check_line_limit():
    raise OpenRSIError('A local event exceeds 192 MiB. Use a shorter readiness test.')


def _text_events(path, run_id):
    with (path.parent / 'usage/events.jsonl').open() as stream:
        for line in stream:
            if len(line.encode()) > MAX_BYTES:
                _check_line_limit()
            event = json.loads(line)
            if event.get('run_id') == run_id and event.get('kind') in KINDS:
                item = _project(event)
                yield item, len(canonical(item))


def _validated_events(log):
    # Exchange checks use only the allowed keys. Readiness already checked each full event.
    for index, (event, size) in enumerate(zip(log.events, log.sizes)):
        if index == log.oversized_at:
            _check_line_limit()
        item = _project(event)
        if len(item['data']) != len(event['data']):
            size = len(canonical(item))
        yield item, size
    if log.oversized_at == len(log.events):
        _check_line_limit()


def bundle(path, body):
    log = _EventLog(MAX_BYTES)
    check, record = _validate_record(log, Path(path), body)
    record_path = Path(check['record_path'])
    export_path = record_path.expanduser().resolve()
    if 'record_path' in record or export_path.parent != record_path.parent.resolve():
        export_path, record = _record(record_path)
        log.needs_text_read = True
    source = (_text_events(export_path, check['run_id']) if log.needs_text_read else _validated_events(log))
    events, size = [], 0
    for item, item_size in source:
        size += item_size
        if size > MAX_BYTES or len(events) >= 6000:
            raise OpenRSIError('Private local evidence exceeds the upload limit. Run a shorter local readiness test; logs are not silently truncated.')
        events.append(item)
    document = {'protocol':EVIDENCE_PROTOCOL, 'source_digest':body['source']['digest'],
                'problem_digest':digest(body['problem_set']), 'models':check['models'],
                'run_id':check['run_id'], 'runtime_revision':record['data']['configuration']['repository'].get('commit') or 'unknown',
                'status':check['local_run_status'], 'events':[], 'local_budget_cap_usd':check['local_budget_cap_usd']}
    if log.needs_text_read:
        validate_exchanges(events, check['models'])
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
    document = bundle(local_check.get('local_run_path') or local_check['record_path'], body)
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
