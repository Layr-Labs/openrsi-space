"""Exercise local OpenAI OAuth login and package runs with signed fixtures and no live service."""
from base64 import urlsafe_b64encode
from contextlib import ExitStack, redirect_stderr, redirect_stdout, suppress
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key

from openrsi_space.cli import main
from openrsi_space.client import openai_oauth as oauth
from openrsi_space.client.local_check import package_record
from openrsi_space.client.state import export_private_json
from openrsi_space.common import OpenRSIError, write_json
from openrsi_space.credentials import OPENAI_OAUTH_ENV, OPENAI_OAUTH_PROVIDER
from openrsi_space.integrations.dungeness import local_package
from test_local_package import _make_dungeness_checkout, _make_harness_dir, _make_problem_dir, _write_stub_tools_checkout


ACCESS = "synthetic-access-bearer"
REFRESH = "synthetic-rotating-refresh-token"
CLIENT = "oaiapp_fixture"
SUBJECT = "synthetic-account-subject"


class OpenAIOAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
        cls.jwks = {"keys": [{**jwk, "kid": "fixture", "alg": "RS256", "use": "sig"}]}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.home), OPENAI_OAUTH_ENV[OPENAI_OAUTH_PROVIDER]: "inherited-should-not-reach-runner"})
        env.start()
        self.addCleanup(env.stop)

    def token(self, **changes):
        now = int(datetime.now(timezone.utc).timestamp())
        claims = {"iss": oauth.ISSUER, "aud": CLIENT, "sub": SUBJECT, "iat": now, "exp": now + 600,
                  "nonce": "expected", **changes}
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "fixture"})

    def test_rejects_wrong_signed_nonce(self):
        with patch.object(oauth, "_request_json", return_value=self.jwks):
            token = self.token(nonce="wrong")
            self.assertEqual(oauth._verified_subject(token, CLIENT, "wrong"), SUBJECT)
            with self.assertRaisesRegex(OpenRSIError, "verify the OpenAI sign-in identity"):
                oauth._verified_subject(token, CLIENT, "expected")

    def test_signature_issuer_audience_expiry_subject_and_algorithm_are_checked(self):
        other = generate_private_key(public_exponent=65537, key_size=2048)
        wrong_key = jwt.encode(jwt.decode(self.token(), options={"verify_signature": False}), other,
                               algorithm="RS256", headers={"kid": "fixture"})
        now = int(datetime.now(timezone.utc).timestamp())
        with patch.object(oauth, "_request_json", return_value=self.jwks):
            self.assertEqual(oauth._verified_subject(self.token(iat=now + 30), CLIENT, "expected"), SUBJECT)
            for token in (wrong_key, self.token(iss="https://example.invalid"), self.token(aud="oaiapp_wrong"),
                          self.token(exp=now - 61), self.token(sub=""),
                          self.token(aud=[CLIENT, "oaiapp_wrong"]),
                          self.token(aud=[CLIENT, "oaiapp_wrong"], azp=CLIENT),
                          self.token(azp="oaiapp_wrong"),
                          jwt.encode({}, "x" * 32, algorithm="HS256", headers={"kid": "fixture"})):
                with self.assertRaisesRegex(OpenRSIError, "verify the OpenAI sign-in identity"):
                    oauth._verified_subject(token, CLIENT, "expected")

    def test_local_login_uses_loopback_and_reuses_the_host_and_issued_client(self):
        requests, callback_status, workers = [], [], []
        client = CLIENT
        granted = oauth.SCOPES
        subject = SUBJECT

        def browser(url):
            authorization = urlsplit(url)
            self.assertEqual(f"{authorization.scheme}://{authorization.netloc}{authorization.path}", oauth.AUTHORIZE)
            parameters = {key: values[0] for key, values in parse_qs(authorization.query).items()}
            requests.append(parameters)
            redirect = urlsplit(parameters["redirect_uri"])
            self.assertEqual((redirect.scheme, redirect.hostname, redirect.path), ("http", "127.0.0.1", oauth.CALLBACK_PATH))

            def finish():
                for state in ("wrong-state", parameters["state"]):
                    query = urlencode({"state": state, "code": "fixture-code", "client_id": client})
                    try:
                        with urlopen(f'{parameters["redirect_uri"]}?{query}', timeout=3) as response:
                            callback_status.append(response.status)
                    except HTTPError as error:
                        callback_status.append(error.code)
                        error.close()

            worker = threading.Thread(target=finish)
            worker.start()
            workers.append(worker)
            return True

        def openai(url, fields=None, **_kwargs):
            if url == oauth.JWKS:
                return self.jwks
            self.assertEqual(url, oauth.TOKEN)
            parameters = requests[-1]
            self.assertEqual(fields["client_id"], client)
            self.assertEqual(fields["redirect_uri"], parameters["redirect_uri"])
            self.assertEqual(fields["code"], "fixture-code")
            challenge = urlsafe_b64encode(sha256(fields["code_verifier"].encode()).digest()).decode().rstrip("=")
            self.assertEqual(parameters["code_challenge"], challenge)
            self.assertEqual(parameters["code_challenge_method"], "S256")
            self.assertEqual(parameters["resource"], oauth.RESOURCE)
            return {"id_token": self.token(nonce=parameters["nonce"], aud=client, sub=subject),
                    "access_token": ACCESS, "refresh_token": REFRESH, "scope": granted,
                    "expires_in": 900, "token_type": "Bearer"}

        with patch.object(oauth.webbrowser, "open", side_effect=browser), patch.object(oauth, "_request_json", side_effect=openai):
            terminal = io.StringIO()
            with redirect_stderr(terminal):
                self.assertEqual(main(["local", "login-openai", "--account", "first"]), 0)
                self.assertEqual(main(["local", "login-openai", "--account", "first"]), 0)
                client = "oaiapp_other"
                self.assertEqual(main(["local", "login-openai", "--account", "second"]), 0)
                before = oauth.session_path("second").read_bytes()
                subject = "different-subject"
                self.assertEqual(main(["local", "login-openai", "--account", "second"]), 1)
                self.assertEqual(oauth.session_path("second").read_bytes(), before)
                granted = "openid profile email"
                self.assertEqual(main(["local", "login-openai", "--account", "denied"]), 1)
        for worker in workers:
            worker.join(timeout=3)
        self.assertEqual(callback_status, [400, 200] * 5)
        self.assertEqual([request["client_id"] for request in requests],
                         [oauth.DYNAMIC_CLIENT, CLIENT, oauth.DYNAMIC_CLIENT, "oaiapp_other", oauth.DYNAMIC_CLIENT])
        self.assertEqual(len({request["ext_agent_host_id"] for request in requests}), 1)
        self.assertEqual(len({request["state"] for request in requests}), 5)
        self.assertEqual(len({request["nonce"] for request in requests}), 5)
        self.assertEqual(requests[0]["agent_name_hint"], "OpenRSI")
        self.assertNotIn("agent_name_hint", requests[1])
        self.assertIn("id_token_hint", requests[1])
        self.assertNotIn("id_token_hint", requests[2])
        self.assertTrue(all(secret not in terminal.getvalue() for secret in (ACCESS, REFRESH, SUBJECT, "fixture-code")))
        self.assertIn("plan usage was not granted", terminal.getvalue())
        self.assertEqual(stat.S_IMODE(oauth.session_path("first").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(oauth.session_path("first").parent.stat().st_mode), 0o700)
        self.assertFalse(oauth.session_path("denied").exists())

    def test_callback_rejects_cancellation_wrong_client_and_missing_issued_client(self):
        with self.assertRaisesRegex(OpenRSIError, "did not complete"):
            oauth._callback("state=expected&error=access_denied&error_description=private", "expected", oauth.DYNAMIC_CLIENT)
        with self.assertRaisesRegex(OpenRSIError, "selected registration"):
            oauth._callback("state=expected&code=present", "expected", oauth.DYNAMIC_CLIENT)
        with self.assertRaisesRegex(OpenRSIError, "selected registration"):
            oauth._callback("state=expected&code=present&client_id=oaiapp_other", "expected", CLIENT)
        with self.assertRaises(ValueError):
            oauth._callback("state=expected&state=another&code=present", "expected", CLIENT)

    def test_request_json_refuses_redirects_parses_invalid_grant_and_bounds_slow_bodies(self):
        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/ok")
                    self.end_headers()
                    return
                if self.path == "/delayed-ok":
                    time.sleep(0.18)
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/truncated-chunked":
                    payload = b'{"ok":true}' + b" " * (1024 * 1024 - 11)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(f"{len(payload):x}\r\n".encode() + payload + b"\r\n")
                    self.wfile.flush()
                    return
                if self.path == "/slow-headers":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                    self.wfile.flush()
                    for _ in range(25):
                        time.sleep(0.04)
                        try:
                            self.wfile.write(b"X-Slow: 1\r\n")
                            self.wfile.flush()
                        except OSError:
                            break
                    return
                if self.path == "/slow-chunked":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for _ in range(25):
                        time.sleep(0.04)
                        try:
                            self.wfile.write(b"0")
                            self.wfile.flush()
                        except OSError:
                            break
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "1024")
                self.end_headers()
                for _ in range(25):
                    time.sleep(0.04)
                    try:
                        self.wfile.write(b" ")
                        self.wfile.flush()
                    except OSError:
                        break

            def do_POST(self):
                body_in = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
                if self.path == "/ok":
                    reply = json.dumps({"ok": True, "form": {k: v[0] for k, v in parse_qs(body_in).items()}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply)))
                    self.end_headers()
                    self.wfile.write(reply)
                    return
                if self.path == "/invalid-grant":
                    body = b'{"error": "invalid_grant"}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "1024")
                self.end_headers()
                for _ in range(50):
                    time.sleep(0.04)
                    try:
                        self.wfile.write(b" ")
                        self.wfile.flush()
                    except OSError:
                        break

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        with Server(("127.0.0.1", 0), Stub) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()
            try:
                ok = oauth._request_json(f"{base}/ok", {"grant_type": "authorization_code"})
                self.assertEqual(ok["form"], {"grant_type": "authorization_code", "resource": oauth.RESOURCE})
                with self.assertRaisesRegex(OpenRSIError, "rejected"):
                    oauth._request_json(f"{base}/redirect")
                with self.assertRaisesRegex(OpenRSIError, "Could not read"):
                    oauth._request_json(f"{base}/truncated-chunked")
                with patch.object(oauth, "TOKEN", f"{base}/invalid-grant"):
                    with self.assertRaises(oauth._InvalidGrant):
                        oauth._request_json(f"{base}/invalid-grant", {"grant_type": "authorization_code"})
                with patch.object(oauth, "REQUEST_TIMEOUT_SECONDS", 0.3), \
                     patch.object(oauth.socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.server_port))] * 3):
                    self.assertEqual(oauth._request_json(f"{base}/delayed-ok"), {"ok": True})
                with patch.object(oauth, "REQUEST_TIMEOUT_SECONDS", 0.2):
                    for path in ("/slow-headers", "/slow-200", "/slow-chunked"):
                        t0 = time.monotonic()
                        with self.assertRaisesRegex(OpenRSIError, "Could not read"):
                            oauth._request_json(f"{base}{path}")
                        self.assertLess(time.monotonic() - t0, 0.7)
                    with patch.object(oauth, "TOKEN", f"{base}/slow-400"):
                        t1 = time.monotonic()
                        with self.assertRaisesRegex(OpenRSIError, "Could not read"):
                            oauth._request_json(f"{base}/slow-400", {"grant_type": "authorization_code"})
                        self.assertLess(time.monotonic() - t1, 1.5)
            finally:
                server.shutdown()
                worker.join(timeout=2)

        seen_contexts = []
        real_ctx = oauth.ssl.create_default_context
        def record_ctx(*args, **kwargs):
            ctx = real_ctx(*args, **kwargs)
            seen_contexts.append(ctx)
            return ctx
        with socket.create_server(("127.0.0.1", 0)) as stalled_tls:
            port = stalled_tls.getsockname()[1]
            def hold_tls():
                with suppress(OSError):
                    c, _ = stalled_tls.accept()
                    time.sleep(1.5)
                    c.close()
            threading.Thread(target=hold_tls, daemon=True).start()
            with patch.object(oauth, "REQUEST_TIMEOUT_SECONDS", 0.2), \
                 patch.object(oauth.ssl, "create_default_context", side_effect=record_ctx):
                t2 = time.monotonic()
                with self.assertRaisesRegex(OpenRSIError, "Could not read"):
                    oauth._request_json(f"https://127.0.0.1:{port}/token")
                self.assertLess(time.monotonic() - t2, 1.0)
            self.assertEqual(len(seen_contexts), 1)
            self.assertEqual(seen_contexts[0].minimum_version, oauth.ssl.TLSVersion.TLSv1_2)
            self.assertIsNone(seen_contexts[0].keylog_filename)

        attempts = []
        class StallingSocket:
            def __init__(self, *_a):
                self.timeout = None
            def settimeout(self, timeout):
                self.timeout = timeout
                attempts.append(timeout)
            def connect(self, _sa):
                time.sleep(min(self.timeout, 0.2))
                raise OSError("timed out")
            def shutdown(self, *_a):
                pass
            def close(self):
                pass
        fake_addrs = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 1)),
                      (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 2))]
        with patch.object(oauth, "REQUEST_TIMEOUT_SECONDS", 0.3), \
             patch.object(oauth.socket, "getaddrinfo", return_value=fake_addrs), \
             patch.object(oauth.socket, "socket", side_effect=StallingSocket):
            t3 = time.monotonic()
            with self.assertRaisesRegex(OpenRSIError, "Could not read"):
                oauth._request_json("http://127.0.0.1:1/token")
            self.assertLess(time.monotonic() - t3, 0.6)
            self.assertEqual(len(attempts), 2)
            self.assertLess(attempts[0], 0.2)
            self.assertLess(attempts[1], 0.2)

    def test_blocked_browser_launcher_cannot_extend_sign_in_deadline(self):
        release = threading.Event()
        try:
            started = time.monotonic()
            with patch.object(oauth, "SIGN_IN_SECONDS", 0.2), patch.object(oauth.webbrowser, "open", side_effect=lambda _u: release.wait(timeout=3)):
                with self.assertRaisesRegex(OpenRSIError, "timed out"):
                    oauth._browser_callback({"client_id": CLIENT, "state": "s", "nonce": "n"}, verifier="v" * 43)
            self.assertLess(time.monotonic() - started, 0.7)
        finally:
            release.set()

    def test_slow_header_connection_cannot_extend_sign_in_deadline(self):
        stalled, statuses = [], []

        def browser(url):
            params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            redirect = urlsplit(params["redirect_uri"])

            def trickle():
                sock = socket.create_connection((redirect.hostname, redirect.port), timeout=2)
                stalled.append(sock)
                sock.sendall(b"GET /auth/callback HTTP/1.1\r\n")
                for _ in range(40):
                    time.sleep(0.05)
                    try:
                        sock.sendall(b"X-Slow: 1\r\n")
                    except OSError:
                        break

            def complete():
                time.sleep(0.05)
                query = urlencode({"state": params["state"], "code": "ok-code", "client_id": CLIENT})
                with urlopen(f'{params["redirect_uri"]}?{query}', timeout=3) as response:
                    statuses.append(response.status)

            threading.Thread(target=trickle, daemon=True).start()
            if params["state"] == "valid-parallel":
                threading.Thread(target=complete, daemon=True).start()
            return True

        try:
            with patch.object(oauth, "SIGN_IN_SECONDS", 2), patch.object(oauth.webbrowser, "open", side_effect=browser):
                code, issued, _ = oauth._browser_callback({"client_id": CLIENT, "state": "valid-parallel", "nonce": "n"}, verifier="v" * 43)
                self.assertEqual((code, issued), ("ok-code", CLIENT))
            self.assertEqual(statuses, [200])
            started = time.monotonic()
            with patch.object(oauth, "SIGN_IN_SECONDS", 0.25), patch.object(oauth.webbrowser, "open", side_effect=browser):
                with self.assertRaisesRegex(OpenRSIError, "timed out"):
                    oauth._browser_callback({"client_id": CLIENT, "state": "s", "nonce": "n"}, verifier="v" * 43)
            self.assertLess(time.monotonic() - started, 0.8)
            for sock in stalled:
                sock.settimeout(0.5)
                try:
                    self.assertEqual(sock.recv(16), b"")
                except (ConnectionResetError, BrokenPipeError):
                    pass
        finally:
            for sock in stalled:
                sock.close()

    def test_reconnect_refuses_to_recreate_removed_or_replaced_session_file(self):
        path = self.save_account("gone")

        def remove_file(_host, current):
            self.assertIsNotNone(current)
            path.unlink()
            return {**current, "access_token": "recreated-token"}

        with patch.object(oauth, "_authorize", side_effect=remove_file):
            with self.assertRaisesRegex(OpenRSIError, "changed while sign-in"):
                oauth.login("gone")
        self.assertFalse(path.exists())

        replaced = self.save_account("replaced")
        raw = replaced.read_bytes()

        def recreate_same_bytes(_host, current):
            replaced.unlink()
            export_private_json(replaced, json.loads(raw))
            return {**current, "access_token": "overwritten-token"}

        with patch.object(oauth, "_authorize", side_effect=recreate_same_bytes):
            with self.assertRaisesRegex(OpenRSIError, "changed while sign-in"):
                oauth.login("replaced")
        self.assertEqual(json.loads(replaced.read_text())["access_token"], ACCESS)

    def test_authorize_enforces_sign_in_deadline_across_token_exchange(self):
        with patch.object(oauth, "SIGN_IN_SECONDS", 0.1), \
             patch.object(oauth, "_browser_callback", side_effect=lambda *_a, **_kw: (time.sleep(0.12), ("c", CLIENT, "http://127.0.0.1:9/auth/callback"))[1]):
            with self.assertRaisesRegex(OpenRSIError, "timed out"):
                oauth._authorize("urn:uuid:00000000-0000-0000-0000-000000000000", None)

    def test_authorize_retries_once_on_invalid_grant_with_issued_client(self):
        calls, attempts = [], 0

        def callback(params, *, verifier, deadline=None):
            calls.append(dict(params))
            return "code-" + str(len(calls)), CLIENT, "http://127.0.0.1:9/auth/callback"

        def request_json(url, fields=None, **_kwargs):
            nonlocal attempts
            if url == oauth.JWKS:
                return self.jwks
            attempts += 1
            if attempts == 1:
                raise oauth._InvalidGrant("expired")
            return {"id_token": self.token(nonce=calls[-1]["nonce"], aud=CLIENT, sub=SUBJECT),
                    "access_token": ACCESS, "refresh_token": REFRESH, "scope": oauth.SCOPES,
                    "expires_in": 900, "token_type": "Bearer"}

        with patch.object(oauth, "_browser_callback", side_effect=callback), patch.object(oauth, "_request_json", side_effect=request_json):
            updated = oauth._authorize("urn:uuid:00000000-0000-0000-0000-000000000000", None)
        self.assertEqual(updated["client_id"], CLIENT)
        self.assertEqual([c["client_id"] for c in calls], [oauth.DYNAMIC_CLIENT, CLIENT])
        self.assertIn("agent_name_hint", calls[0])
        self.assertNotIn("agent_name_hint", calls[1])
        self.assertNotEqual(calls[0]["state"], calls[1]["state"])
        self.assertNotEqual(calls[0]["nonce"], calls[1]["nonce"])

    def test_credential_paths_reject_raw_labels_and_custody_inside_sources(self):
        with self.assertRaisesRegex(OpenRSIError, "account label"):
            oauth.session_path("../profile")
        with self.assertRaisesRegex(OpenRSIError, "outside all package source"):
            oauth.session_path("personal", self.root)
        loose = self.save_account("loose")
        loose.chmod(0o644)
        with self.assertRaisesRegex(OpenRSIError, "owner-only"):
            oauth.access_token("loose")
        pipe_path = oauth.session_path("fifo")
        pipe_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.mkfifo(pipe_path, 0o600)
        with self.assertRaisesRegex(OpenRSIError, "owner-only"):
            oauth.access_token("fifo")
        lock_fifo = oauth.session_path("lockfifo").with_suffix(".lock")
        os.mkfifo(lock_fifo, 0o600)
        with self.assertRaisesRegex(OpenRSIError, "owner-only"):
            oauth.access_token("lockfifo")
        target = self.save_account("real")
        link_acct = oauth.session_path("linkacct")
        link_acct.symlink_to(target)
        with self.assertRaisesRegex(OpenRSIError, "owner-only"):
            oauth.access_token("linkacct")
        link_lock = oauth.session_path("linklock").with_suffix(".lock")
        link_lock.symlink_to(target)
        with self.assertRaisesRegex(OpenRSIError, "owner-only"):
            oauth.access_token("linklock")

    def test_refresh_proactively_renews_when_remaining_life_is_below_run_limit(self):
        self.save_account("short", seconds=600)
        response = {"access_token": "longer-access-bearer", "expires_in": 3600, "token_type": "Bearer"}
        with patch.object(oauth, "_request_json", return_value=response) as request:
            cached = oauth.access_token("short", min_remaining_seconds=120)
            self.assertEqual(cached["access_token"], ACCESS)
            request.assert_not_called()
            renewed = oauth.access_token("short", min_remaining_seconds=1800)
            self.assertEqual(renewed["access_token"], response["access_token"])
            request.assert_called_once()
        self.assertEqual(json.loads(oauth.session_path("short").read_text())["refresh_token"], REFRESH)
        with patch.object(oauth, "_request_json", return_value={**response, "refresh_token": ""}):
            with self.assertRaisesRegex(OpenRSIError, "incomplete"):
                oauth.access_token("short", min_remaining_seconds=7200)

    def save_account(self, label, *, seconds=1200):
        path = oauth.session_path(label)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        export_private_json(path, {
            "client_id": CLIENT, "issuer": oauth.ISSUER, "subject": SUBJECT, "id_token": "private-id-token",
            "access_token": ACCESS, "refresh_token": REFRESH, "scope": oauth.SCOPES,
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(),
        })
        return path

    def test_refresh_serializes_and_atomically_replaces_renewable_tokens(self):
        path = self.save_account("renew", seconds=-1)
        self.save_account("other", seconds=1200)
        entered, release = threading.Event(), threading.Event()
        response = {"access_token": "new-access-bearer", "refresh_token": "new-refresh-secret",
                    "expires_in": 900, "token_type": "Bearer"}

        def refresh(url, fields):
            self.assertEqual(url, oauth.TOKEN)
            self.assertEqual(fields, {"grant_type": "refresh_token", "client_id": CLIENT, "refresh_token": REFRESH})
            entered.set()
            self.assertTrue(release.wait(timeout=3))
            return response

        results = []
        with patch.object(oauth, "_request_json", side_effect=refresh) as request:
            worker = threading.Thread(target=lambda: results.append(oauth.access_token("renew")))
            worker.start()
            try:
                self.assertTrue(entered.wait(timeout=3))
                self.assertEqual(oauth.access_token("other")["access_token"], ACCESS)
                second = threading.Thread(target=lambda: results.append(oauth.access_token("renew")))
                second.start()
            finally:
                release.set()
            worker.join(timeout=3)
            second.join(timeout=3)
            request.assert_called_once()
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        access = results[0]
        stored = json.loads(path.read_text())
        self.assertEqual(access["access_token"], response["access_token"])
        self.assertEqual(stored["refresh_token"], response["refresh_token"])
        self.assertEqual(stored["scope"], oauth.SCOPES)
        self.assertEqual(set(access), {"access_token", "expires_at"})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_local_package_runs_stage_only_bearer_and_expiry_for_runtime_process(self):
        profile = self.save_account("solver")
        harness = _make_harness_dir(self.root / "harness")
        problem = _make_problem_dir(self.root / "problem")
        tools = _write_stub_tools_checkout(self.root / "tools")
        dungeness = _make_dungeness_checkout(self.root / "dungeness", capabilities=["package-runner-v1", local_package.OPENAI_OAUTH_CAPABILITY])
        state = self.root / "run-state"
        (dungeness / "dungeness").write_text("""
import json
import os
from pathlib import Path
import stat
import sys
assert sys.argv[1] == "run-package"
spec_path = Path(sys.argv[2])
spec = json.loads(spec_path.read_text())
access = spec["model_access"]
assert access["primary_model"]["provider"] == "openai-oauth"
assert access["allowed_models"] == [["openai-oauth", "gpt-6.2-sol"]]
assert access["max_parallel_requests"] == 1 and access["codex_auth_file"] is None
assert access["credentials_file"] is None and access["model_https_proxy"] is None
assert not any(k.startswith("TESTBED_OPENAI_OAUTH") for k in os.environ)
assert not any(t in spec_path.read_text() for t in ("synthetic-access-bearer", "synthetic-rotating-refresh-token", "private-id-token"))
if "--validate-only" in sys.argv:
    assert access["provider_env"] is None
else:
    staging = Path(access["provider_env"])
    assert stat.S_IMODE(staging.stat().st_mode) == 0o600
    assert stat.S_IMODE(staging.parent.stat().st_mode) == 0o700
    assert os.environ.get("TMPDIR") == str(staging.parent / "tmp")
    assert stat.S_IMODE(spec_path.stat().st_mode) == 0o600
    env = dict(line.split("=", 1) for line in staging.read_text().splitlines())
    assert env.pop("TESTBED_OPENAI_OAUTH_ACCESS_TOKEN") == "synthetic-access-bearer"
    assert len(env) == 1 and "TESTBED_OPENAI_OAUTH_ACCESS_TOKEN_EXPIRES_AT" in env
    output = Path(spec["output"])
    output.mkdir(parents=True)
    (output / "record.json").write_text('{"data": {"status": "completed"}}')
    (output / "temporary-path").write_text(str(staging))
""")
        argv = ["--state", str(state), "local", "run", str(harness), "--problem-dir", str(problem),
                "--openrsi-problems", str(tools), "--dungeness", str(dungeness), "--provider", oauth.PROVIDER,
                "--model", local_package.OPENAI_OAUTH_MODEL, "--openai-oauth", "solver", "--budget", "1", "--max-seconds", "300"]
        image = "sha256:" + "a" * 64
        with ExitStack() as contexts:
            for fn, value in (
                ("resolve_target_architecture", "arm64"), ("ensure_evaluator_image", image), ("ensure_gateway_image", image),
                ("build_harness_image", (image, ["python", "agent.py"], {"id": "stub", "version": "stub", "document": {}})),
            ):
                contexts.enter_context(patch.object(local_package, fn, return_value=value))
            contexts.enter_context(patch.object(local_package.shutil, "which", return_value="/synthetic/docker"))
            contexts.enter_context(patch.object(local_package.managed_runtime, "checkout_revision", return_value="a" * 40))
            contexts.enter_context(patch.object(oauth, "_request_json", side_effect=AssertionError("unexpected network")))
            err = contexts.enter_context(redirect_stderr(io.StringIO()))
            with patch.object(oauth, "_account_snapshot", side_effect=AssertionError("dry run read credentials")):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main([*argv, "--prepare-only"]), 0, err.getvalue())
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(argv), 0, err.getvalue())

            metadata = json.loads(stdout.getvalue())
            self.assertEqual(metadata["runtime_record_status"], "completed")
            self.assertFalse(metadata["local_evidence_eligible"])
            with self.assertRaisesRegex(ValueError, "not eligible"):
                package_record(Path(metadata["record_path"]), {}, metadata,
                               {"problem_set": [{"adapter": "openrsi-problem-v1"}]}, "test-tools")
            self.assertIn("Using the selected OpenAI OAuth account", err.getvalue())
            self.assertTrue(Path(metadata["spec_path"]).is_file())
            retained = json.loads(Path(metadata["spec_path"]).read_text())
            self.assertIsNone(retained["model_access"]["provider_env"])
            temporary = Path((Path(metadata["output"]) / "temporary-path").read_text())
            self.assertFalse(temporary.exists())
            for secret in (ACCESS, REFRESH, "private-id-token", SUBJECT):
                self.assertNotIn(secret, err.getvalue())
                self.assertNotIn(secret, stdout.getvalue())
            for artifact in Path(metadata["artifacts"]).rglob("*"):
                if artifact.is_file():
                    for secret in (ACCESS, REFRESH, "private-id-token", SUBJECT):
                        self.assertNotIn(secret.encode(), artifact.read_bytes())

            write_json(dungeness / "runtime-contract.json", {
                "schema_version": 1, "runtime": "dungeness", "capabilities": ["package-runner-v1"],
            })
            with patch.object(oauth, "access_token", side_effect=AssertionError("unsupported runtime read credentials")):
                self.assertEqual(main(argv), 1)
            self.assertIn(local_package.OPENAI_OAUTH_CAPABILITY, err.getvalue())

            dg_tmp = dungeness / "tmp"
            dg_tmp.mkdir()
            write_json(dungeness / "runtime-contract.json", {
                "schema_version": 1, "runtime": "dungeness", "capabilities": ["package-runner-v1", local_package.OPENAI_OAUTH_CAPABILITY],
            })
            with patch.object(local_package.legacy_local.sys, "platform", "darwin"), patch.object(tempfile, "tempdir", None), patch.dict(os.environ, {"TMPDIR": str(dg_tmp)}):
                self.assertEqual(main(argv), 1)
            self.assertIn("temporary directory outside", err.getvalue())
