"""Dungeness recovery adapter for stock Responses and Messages clients.

Buffer each response until protocol completion. This deliberately trades streaming
latency for atomic delivery: partial tool calls never become executable CLI history.
The proxy never edits history or fabricates a successful provider response.
"""
from __future__ import annotations
import copy
import os
import signal
import subprocess
import email.utils
import http.server
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_BODY = 8 * 1024 * 1024
MAX_RESPONSE = 32 * 1024 * 1024
SAFE_FIELDS = ('error_schema_version', 'code', 'category', 'action', 'run_action',
               'retryable', 'request_id', 'path', 'validation_rule', 'upstream_request_sent', 'recovery_failure')


def client_timeout_ms(task):
    """Let recovery/the run supervisor expire first, including buffered replies."""
    return task['budget']['max_elapsed_ms'] + 30_000


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def diagnostic(body):
    """Stop wins across either documented envelope, even contradictory hints."""
    if not isinstance(body, dict):
        return {}
    options = [body.get('diagnostic'), body.get('error'), body]
    options = [x for x in options if isinstance(x, dict) and 'run_action' in x]
    return next((x for x in options if x.get('run_action') == 'stop'), options[0] if options else {})


class AdapterFailure(Exception):
    def __init__(self, info):
        self.info = {k: v for k, v in info.items() if k in SAFE_FIELDS}
        super().__init__(str(self.info.get('code', 'adapter_error')))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Recovery:
    def __init__(self, base_url, key, model, deadline, trace, *, attempts=4,
                 sleeper=time.sleep, clock=time.monotonic):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.query or parsed.fragment or parsed.username:
            raise ValueError('Invalid assigned gateway URL')
        self.base_url, self.key, self.model = base_url.rstrip('/'), key, model
        self.deadline, self.trace = deadline, Path(trace)
        self.trace.mkdir(parents=True, exist_ok=True)
        self.attempts, self.sleep, self.clock = attempts, sleeper, clock
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.failure = None
        self.calls = 0
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def record(self, info):
        safe = {k: v for k, v in info.items() if k in SAFE_FIELDS}
        with (self.trace / 'gateway-errors.jsonl').open('a') as f:
            f.write(json.dumps(safe) + '\n')

    def fail(self, code, info=None):
        info = info or {'code': code, 'run_action': 'stop', 'retryable': False,
                        'action': 'preserve_and_report', 'category': 'harness_stopping',
                        'error_schema_version': 1}
        self.record(info)
        self.failure = {k: v for k, v in info.items() if k in SAFE_FIELDS}
        self.stop.set()
        atomic_json(self.trace / 'recovery-stop.json', {k: v for k, v in info.items() if k in SAFE_FIELDS})
        raise AdapterFailure(info)

    def check(self):
        if self.stop.is_set():
            raise AdapterFailure(self.failure or {'code': 'harness_stopped'})
        if self.clock() >= self.deadline:
            self.fail('research_deadline')

    def pause(self, headers, attempt):
        wait = min(8, 2 ** attempt)
        raw = headers.get('Retry-After')
        if raw is not None:
            try:
                wait = max(wait, float(raw))
            except ValueError:
                try:
                    wait = max(wait, email.utils.parsedate_to_datetime(raw).timestamp() - time.time())
                except (ValueError, TypeError, OverflowError):
                    self.fail('invalid_retry_after')
        if wait >= self.deadline - self.clock():
            self.fail('retry_exceeds_deadline')
        self.sleep(wait)

    def correct(self, payload, info):
        # Only explicit, undispatched output reservations may be corrected.
        # Never alter opaque reasoning, signatures, messages, or tool history.
        if info.get('action') != 'correct_request' or info.get('upstream_request_sent') is not False:
            return None
        field = 'max_tokens' if 'max_tokens' in payload else 'max_output_tokens'
        current = payload.get(field)
        if type(current) is not int or current < 2:
            return None
        if info.get('code') == 'output_token_limit':
            limit = info.get('maximum')
            if type(limit) is not int or not 0 < limit < current:
                return None
        elif info.get('code') in ('model_reservation_exceeds_remaining_budget', 'model_token_reservation_rejected'):
            limit = max(1, current // 2)
        else:
            return None
        corrected = copy.deepcopy(payload)
        corrected[field] = limit
        return corrected

    def call(self, operation, payload, headers=None):
        if operation not in ('responses', 'responses/compact', 'messages', 'messages/count_tokens'):
            self.fail('unsupported_cli_operation')
        if payload.get('model') != self.model:
            self.fail('unassigned_model')
        with self.lock:
            payload = copy.deepcopy(payload)
            if operation == 'responses' and 'client_metadata' in payload:
                # Stock Codex always adds session telemetry for its own backend.
                # It is not model input and Dungeness does not accept it. Drop only
                # this known transport field, never reasoning or tool history.
                metadata = payload.pop('client_metadata')
                if not isinstance(metadata, dict) or any(not isinstance(v, str) for v in metadata.values()):
                    self.fail('invalid_codex_client_metadata')
            for attempt in range(self.attempts):
                self.check()
                data = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()
                if len(data) > MAX_BODY:
                    self.fail('request_too_large')
                self.calls += 1
                with (self.trace / 'gateway-requests.jsonl').open('a') as log:
                    log.write(json.dumps({'attempt': self.calls, 'operation': operation,
                        'request_bytes': len(data)}) + '\n')
                forwarded = {k: v for k, v in (headers or {}).items()
                             if k.lower() in ('anthropic-version', 'anthropic-beta')}
                if urllib.parse.urlsplit(self.base_url).path.endswith('/model/claude-subscription/v1'):
                    # The CLI has a gateway placeholder key, so it cannot infer
                    # the selected subscription's OAuth protocol headers itself.
                    betas = next((v for k, v in forwarded.items() if k.lower() == 'anthropic-beta'), '')
                    forwarded = {k: v for k, v in forwarded.items() if k.lower() != 'anthropic-beta'}
                    forwarded['anthropic-beta'] = ','.join(dict.fromkeys(
                        [b.strip() for b in betas.split(',') if b.strip()] +
                        ['oauth-2025-04-20', 'claude-code-20250219']))
                request = urllib.request.Request(self.base_url + '/' + operation, data=data,
                    headers={**forwarded, 'Content-Type': 'application/json',
                             'Authorization': 'Bearer ' + self.key, 'x-api-key': self.key,
                             'Accept': 'text/event-stream' if payload.get('stream') else 'application/json'})
                try:
                    response = self.opener.open(request, timeout=max(.1, self.deadline - self.clock()))
                except urllib.error.HTTPError as error:
                    with error:
                        body = error.read(MAX_BODY + 1)
                        error_headers = error.headers
                    try:
                        info = diagnostic(json.loads(body))
                    except (ValueError, UnicodeDecodeError):
                        info = {}
                    if not info or info.get('error_schema_version') != 1:
                        self.fail('unrecognized_gateway_error')
                    self.record(info)
                    if info.get('run_action') == 'stop':
                        self.fail(str(info.get('code', 'gateway_stop')), info)
                    if info.get('run_action') != 'continue':
                        self.fail('unsupported_recovery_action', info)
                    if attempt + 1 >= self.attempts:
                        self.fail('recovery_attempts_exhausted', {**info, 'recovery_failure': 'attempts_exhausted'})
                    if info.get('retryable') is True:
                        self.pause(error_headers, attempt)
                        continue
                    if info.get('retryable') is False:
                        correction = self.correct(payload, info)
                        if correction is not None and correction != payload:
                            payload = correction
                            continue
                    self.fail('request_requires_operator_correction', info)
                except (OSError, urllib.error.URLError):
                    # No gateway recovery receipt means dispatch/accounting is unknown.
                    self.fail('transport_accounting_unknown')
                else:
                    with response:
                        pieces, size = [], 0
                        try:
                            while True:
                                self.check()
                                piece = response.read1(65536)
                                if not piece:
                                    break
                                size += len(piece)
                                if size > MAX_RESPONSE:
                                    self.fail('response_too_large')
                                pieces.append(piece)
                        except (OSError, ValueError):
                            self.fail('stream_accounting_unknown')
                        body = b''.join(pieces)
                        content_type = response.headers.get('Content-Type', '')
                    self.validate_completion(body, content_type, operation)
                    return body, content_type
            self.fail('recovery_attempts_exhausted')

    def validate_completion(self, body, content_type, operation):
        try:
            if 'text/event-stream' in content_type:
                complete = False
                # SSE supports LF and CRLF; preserve the original bytes on delivery.
                for block in body.decode('utf-8').replace('\r\n', '\n').split('\n\n'):
                    data = '\n'.join(l[5:].lstrip(' ') for l in block.split('\n') if l.startswith('data:'))
                    if not data or data == '[DONE]':
                        continue
                    event = json.loads(data)
                    info = diagnostic(event)
                    if info:
                        self.fail(str(info.get('code', 'stream_recovery_required')), info)
                    if event.get('type') in ('error', 'response.failed', 'response.incomplete'):
                        self.fail('incomplete_model_response')
                    if operation == 'messages' and event.get('type') == 'message_stop':
                        if complete:
                            self.fail('duplicate_completion')
                        complete = True
                    if operation == 'responses' and event.get('type') == 'response.completed':
                        if event.get('response', {}).get('status') != 'completed':
                            self.fail('incomplete_model_response')
                        if complete:
                            self.fail('duplicate_completion')
                        complete = True
                if not complete:
                    self.fail('stream_missing_completion')
            else:
                result = json.loads(body)
                info = diagnostic(result)
                if info:
                    self.fail(str(info.get('code', 'gateway_stop')), info)
                if operation == 'responses/compact':
                    if result.get('object') != 'response.compaction' or not isinstance(result.get('output'), list):
                        self.fail('invalid_compaction_response')
                elif operation == 'messages/count_tokens':
                    if type(result.get('input_tokens')) is not int:
                        self.fail('invalid_token_count')
                elif operation == 'messages':
                    if result.get('type') != 'message' or not result.get('stop_reason'):
                        self.fail('response_missing_completion')
                elif result.get('status') != 'completed':
                    self.fail('response_missing_completion')
        except (ValueError, UnicodeDecodeError, AttributeError):
            self.fail('invalid_model_response')


def serve(recovery):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body, content_type='application/json'):
            try:
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('x-should-retry', 'false')
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Complete upstream response already drained and settled.

        def do_POST(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_BODY or self.path.split('?')[0] not in ('/v1/responses', '/v1/responses/compact', '/v1/messages', '/v1/messages/count_tokens'):
                    recovery.fail('invalid_cli_request')
                payload = json.loads(self.rfile.read(length))
                body, content_type = recovery.call(self.path.split('?')[0][len('/v1/'):], payload, self.headers)
                self.reply(200, body, content_type)
            except AdapterFailure as error:
                self.reply(400, json.dumps({'error': {'message': 'Harness stopped; see recovery-stop.json', **error.info}}).encode())
            except (ValueError, TypeError, AttributeError):
                self.reply(400, b'{"error":{"message":"Invalid local request"}}')

        def do_GET(self):
            # Discovery is local and restricted to the assigned model.
            if self.path == '/v1/models':
                self.reply(200, json.dumps({'object': 'list', 'data': [{'id': recovery.model, 'object': 'model'}]}).encode())
            else:
                self.reply(404, b'{}')

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_cli(command, prompt, environment, task):
    """Keep the CLI stock; stop inference on the gateway's recovery contract."""
    deadline = time.monotonic() + task['budget']['max_elapsed_ms'] / 1000
    recovery = Recovery(task['gateway'], 'testbed', task['model'], deadline,
                        Path(task['workspace']) / '.openrsi')
    server = serve(recovery)
    base = 'http://127.0.0.1:' + str(server.server_port)
    environment = {**environment, 'OPENAI_BASE_URL': base + '/v1', 'ANTHROPIC_BASE_URL': base}
    command = [part.replace('{gateway}', base + '/v1') for part in command]
    process = None
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, env=environment, start_new_session=True)
        process.stdin.write(prompt.encode())
        process.stdin.close()
        while process.poll() is None:
            if recovery.stop.wait(.1) or time.monotonic() >= deadline:
                if not recovery.stop.is_set():
                    try:
                        recovery.fail('research_deadline')
                    except AdapterFailure:
                        pass
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                break
        if recovery.failure:
            print('Dungeness: ' + json.dumps(recovery.failure), flush=True)
            return 2
        return process.returncode
    finally:
        if process and process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        server.shutdown()
        server.server_close()
