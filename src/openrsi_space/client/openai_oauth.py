"""OpenAI OAuth and private session custody for local package runs."""
from base64 import urlsafe_b64encode
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import errno, fcntl, json, os, re, secrets, socket, ssl, stat, sys, threading, time, webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
from openrsi_space.client.state import export_private_json
from openrsi_space.common import OpenRSIError
from openrsi_space.credentials import OPENAI_OAUTH_PROVIDER as PROVIDER, validate_session_access
ISSUER = "https://auth.openai.com"
AUTHORIZE, TOKEN, JWKS = ISSUER + "/api/accounts/authorize", ISSUER + "/api/accounts/oauth/token", ISSUER + "/.well-known/jwks.json"
RESOURCE, DYNAMIC_CLIENT, CALLBACK_PATH = "https://api.openai.com/v1", "dynamic_agent_client", "/auth/callback"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = frozenset({"offline_access", "resource.invoke", "chatgpt.tokens.use.direct"})
SIGN_IN_SECONDS, REQUEST_TIMEOUT_SECONDS, REFRESH_BEFORE = 600, 15, timedelta(minutes=5)
CLIENT_ID, ACCOUNT_LABEL = re.compile(r"oaiapp_[A-Za-z0-9_-]+"), re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
class _InvalidGrant(OpenRSIError): pass
class _CallbackServer(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, handler, lock, sockets):
        self._lock, self._sockets = lock, sockets; super().__init__(address, handler)
    def get_request(self):
        sock, addr = super().get_request()
        with self._lock: self._sockets.add(sock)
        return sock, addr
    def handle_error(self, request, client_address): pass
def _request_json(url, fields=None, *, deadline=None):
    target = urlsplit(url)
    path = target.path + (f"?{target.query}" if target.query else "")
    body = None if fields is None else urlencode({**fields, "resource": RESOURCE}).encode()
    headers = {"Accept": "application/json", **({"Content-Type": "application/x-www-form-urlencoded"} if fields is not None else {})}
    if not ((target.scheme == "https" and target.hostname) or (target.scheme == "http" and target.hostname == "127.0.0.1")):
        raise OpenRSIError("Could not read the OpenAI authorization service response.")
    port = target.port or (443 if target.scheme == "https" else 80)
    deadline = min(time.monotonic() + REQUEST_TIMEOUT_SECONDS, deadline) if deadline is not None else time.monotonic() + REQUEST_TIMEOUT_SECONDS
    if (budget := deadline - time.monotonic()) <= 0: raise OpenRSIError("OpenAI sign-in timed out. Run the command again to retry.")
    expired, active, conn = threading.Event(), [], None
    def abort():
        expired.set()
        for sock in list(active):
            with suppress(OSError): socket.socket.shutdown(sock, socket.SHUT_RDWR)
    timer = threading.Timer(budget, abort); timer.daemon = True; timer.start()
    try:
        sock, addrs = None, socket.getaddrinfo(target.hostname, port, 0, socket.SOCK_STREAM)
        for idx, (af, st, pr, _, sa) in enumerate(addrs):
            remaining = deadline - time.monotonic()
            if expired.is_set() or remaining <= 0: raise TimeoutError
            cand = None
            try:
                cand = socket.socket(af, st, pr); active.append(cand)
                cand.settimeout(remaining / (len(addrs) - idx)); cand.connect(sa); sock = cand; break
            except OSError:
                with suppress(OSError): cand and cand.close()
        if sock is None: raise OSError
        sock.settimeout(max(0.05, deadline - time.monotonic()))
        if target.scheme == "https":
            ctx = ssl.create_default_context(); ctx.keylog_filename = None; ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            sock = ctx.wrap_socket(sock, server_hostname=target.hostname, do_handshake_on_connect=False)
            active.append(sock)
            if expired.is_set(): raise TimeoutError
            sock.do_handshake()
        if expired.is_set(): raise TimeoutError
        conn = HTTPConnection(target.hostname, port, timeout=max(0.05, deadline - time.monotonic()))
        conn.default_port, conn.sock = port, sock
        conn.request("POST" if body is not None else "GET", path, body=body, headers=headers)
        response = conn.getresponse()
        limit = 1024 * 1024 if response.status == 200 else 64 * 1024
        raw = response.read(limit + 1)
        if expired.is_set() or time.monotonic() > deadline: raise TimeoutError
        if len(raw) > limit or response.length not in (None, 0): raise ValueError
        if response.status == 200:
            if not isinstance(result := json.loads(raw), dict): raise ValueError
            return result
        if url == TOKEN and response.status == 400:
            try: problem = json.loads(raw)
            except ValueError: problem = None
            if isinstance(problem, dict) and problem.get("error") == "invalid_grant":
                raise _InvalidGrant("OpenAI OAuth sign-in expired or was already used. Try again.") from None
        raise OpenRSIError("OpenAI rejected the OAuth authorization request.")
    except OpenRSIError: raise
    except (OSError, HTTPException, ValueError):
        raise OpenRSIError("Could not read the OpenAI authorization service response.") from None
    finally:
        timer.cancel()
        if conn is not None: conn.close()
        for sock in list(active):
            with suppress(OSError): sock.close()
def _callback(query, state, client_id):
    fields = parse_qs(query, keep_blank_values=True, max_num_fields=24)
    if fields.get("state") != [state] or any(len(values) != 1 for values in fields.values()): raise ValueError
    if "error" in fields: raise OpenRSIError("OpenAI OAuth authorization did not complete. Try again when ready.")
    issued = fields.get("client_id", [client_id])[0]
    if not CLIENT_ID.fullmatch(issued) or (client_id != DYNAMIC_CLIENT and issued != client_id):
        raise OpenRSIError("The OpenAI OAuth callback did not identify the selected registration.")
    code = fields.get("code", [""])[0]
    if not code: raise OpenRSIError("The OpenAI OAuth callback did not supply an authorization code.")
    return code, issued
def _browser_callback(parameters, *, verifier, deadline=None):
    result, lock, done, sockets = [], threading.Lock(), threading.Event(), set()
    deadline = time.monotonic() + SIGN_IN_SECONDS if deadline is None else deadline

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(min(2, max(0.05, deadline - time.monotonic()))); super().setup()
        def finish(self):
            try: super().finish()
            finally:
                with lock: sockets.discard(self.request)
        def log_message(self, *_args): pass
        def do_GET(self):
            if time.monotonic() > deadline: return
            outcome = None
            try:
                target = urlsplit(self.path)
                if (target.path != CALLBACK_PATH or target.netloc or target.scheme
                        or self.headers.get("Host") != f"127.0.0.1:{server.server_port}"): raise ValueError
                outcome = _callback(target.query, parameters["state"], parameters["client_id"])
                code, message = 200, b"Return to the OpenRSI terminal to finish sign-in."
            except OpenRSIError as error: outcome, code, message = error, 400, b"OpenAI sign-in stopped. Return to the OpenRSI terminal."
            except ValueError: code, message = 400, b"This callback does not match the pending sign-in."
            won = False
            if outcome is not None:
                with lock:
                    if not result and time.monotonic() <= deadline: result.append(outcome); won = True
            try:
                with suppress(BrokenPipeError, ConnectionResetError, OSError):
                    self.send_response(code)
                    for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")):
                        self.send_header(name, value)
                    self.end_headers(); self.wfile.write(message)
            finally:
                if won: done.set()
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    with _CallbackServer(("127.0.0.1", 0), Handler, lock, sockets) as server:
        redirect = f"http://127.0.0.1:{server.server_port}{CALLBACK_PATH}"
        query = urlencode({**parameters, "redirect_uri": redirect, "scope": SCOPES, "resource": RESOURCE,
                           "response_type": "code", "code_challenge_method": "S256", "code_challenge": challenge})
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True); thread.start()
        def open_browser():
            if not webbrowser.open(AUTHORIZE + "?" + query):
                with lock:
                    if not result: result.append(OpenRSIError("OpenRSI could not open a browser for OpenAI sign-in.")); done.set()
        try:
            print("Continue with OpenAI in your browser to authorize OpenRSI.", file=sys.stderr, flush=True)
            threading.Thread(target=open_browser, daemon=True).start()
            done.wait(timeout=max(0.0, deadline - time.monotonic()))
        finally:
            server.shutdown()
            with lock: open_sockets = list(sockets)
            for sock in open_sockets:
                with suppress(OSError): sock.shutdown(socket.SHUT_RDWR)
                with suppress(OSError): sock.close()
            thread.join(timeout=2)
    if not result: raise OpenRSIError("OpenAI sign-in timed out. Run the command again to retry.")
    if isinstance(result[0], OpenRSIError): raise result[0]
    return (*result[0], redirect)
def _verified_subject(token, client_id, nonce, *, deadline=None):
    import jwt
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not header["kid"]: raise ValueError
        matches = [key for key in jwt.PyJWKSet.from_dict(_request_json(JWKS, deadline=deadline)).keys
                   if key.key_id == header["kid"] and key.public_key_use in ("sig", None) and key.algorithm_name == "RS256"]
        if len(matches) != 1: raise ValueError
        claim = jwt.decode(token, matches[0], algorithms=["RS256"], issuer=ISSUER, audience=client_id, leeway=60,
                           options={"require": ["iss", "aud", "exp", "iat", "nonce", "sub"]})
        if (not claim["sub"].strip() or type(claim["iat"]) is not int or type(claim["exp"]) is not int
                or not isinstance(claim["nonce"], str) or not secrets.compare_digest(claim["nonce"].encode(), nonce.encode())
                or claim["aud"] not in (client_id, [client_id]) or claim.get("azp", client_id) != client_id):
            raise ValueError
        return claim["sub"]
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, OverflowError):
        raise OpenRSIError("Could not verify the OpenAI sign-in identity.") from None
def _access(session): return {key: session[key] for key in ("access_token", "expires_at")}
def _replace_tokens(current, response):
    expires, refresh, scope = response.get("expires_in"), response.get("refresh_token", current.get("refresh_token")), response.get("scope", current.get("scope"))
    if not isinstance(scope, str) or not PLAN_SCOPES <= set(scope.split()):
        raise OpenRSIError("OpenAI plan usage was not granted. Enable plan usage in your OpenAI account and try again.")
    if (not isinstance(response.get("token_type"), str) or response["token_type"].lower() != "bearer"
            or type(expires) is not int or expires <= 0 or not isinstance(refresh, str) or not refresh):
        raise OpenRSIError("OpenAI returned an incomplete OAuth session.")
    try:
        expiry = datetime.now(timezone.utc) + timedelta(seconds=expires)
        updated = {**current, "access_token": response.get("access_token"), "expires_at": expiry.isoformat(),
                   "refresh_token": refresh, "scope": scope}
        validate_session_access(_access(updated))
    except (ValueError, OverflowError):
        raise OpenRSIError("OpenAI returned unusable OAuth session credentials.") from None
    return updated
def _authorize(host, current):
    client_id, deadline = current["client_id"] if current else DYNAMIC_CLIENT, time.monotonic() + SIGN_IN_SECONDS
    for may_retry in (True, False):
        verifier, state, nonce = (secrets.token_urlsafe(48) for _ in range(3))
        parameters = {"client_id": client_id, "ext_agent_host_id": host, "state": state, "nonce": nonce,
                      **({"id_token_hint": current["id_token"]} if current else {}),
                      **({"agent_name_hint": "OpenRSI"} if client_id == DYNAMIC_CLIENT else {})}
        code, client_id, redirect = _browser_callback(parameters, verifier=verifier, deadline=deadline)
        try:
            result = _request_json(TOKEN, {"grant_type": "authorization_code", "client_id": client_id, "code": code, "code_verifier": verifier, "redirect_uri": redirect}, deadline=deadline)
            break
        except _InvalidGrant:
            if not may_retry or time.monotonic() >= deadline: raise
    token = result.get("id_token")
    if not isinstance(token, str) or not token: raise OpenRSIError("OpenAI did not return an identity token.")
    updated = _replace_tokens({"client_id": client_id, "issuer": ISSUER, "id_token": token}, result)
    updated["subject"] = _verified_subject(token, client_id, nonce, deadline=deadline)
    if time.monotonic() > deadline: raise OpenRSIError("OpenAI sign-in timed out. Run the command again to retry.")
    if current and updated["subject"] != current["subject"]:
        raise OpenRSIError("OpenAI returned a different account. Select the account already connected to OpenRSI.")
    return updated
def session_path(label, *forbidden):
    if not ACCOUNT_LABEL.fullmatch(label):
        raise OpenRSIError("Use an OpenAI account label with 1 to 64 lowercase letters, digits or hyphens, starting with a letter or digit.")
    root = Path.home() / ".config" / "openrsi-space" / "openai-oauth"
    if any(root.resolve().is_relative_to(Path(folder).resolve()) for folder in forbidden):
        raise OpenRSIError("Keep the OpenAI OAuth login outside all package source and run directories.")
    return root / f"account-{label}.json"
_PRIVATE_ERROR = "The OpenAI OAuth login requires owner-only local files and directory (chmod 700/600 or remove the corrupted file)."
def _check_private_mode(info, kind):
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077: raise OpenRSIError(_PRIVATE_ERROR)
def _read_private(path):
    try: fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        if error.errno == errno.ENOENT: raise FileNotFoundError from None
        if error.errno == errno.ELOOP: raise OpenRSIError(_PRIVATE_ERROR) from None
        raise
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno()); _check_private_mode(info, stat.S_ISREG); return stream.read(), info
def _host(path):
    try:
        raw, _ = _read_private(path)
        host = json.loads(raw)["host"]
        if not isinstance(host, str) or re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", host) is None: raise ValueError
        return host
    except FileNotFoundError:
        host = uuid4().urn; export_private_json(path, {"host": host}); return host
    except OpenRSIError: raise
    except (ValueError, KeyError, TypeError):
        raise OpenRSIError("Could not read the saved OpenAI OAuth host registration.") from None
def _account_snapshot(path):
    try:
        raw, info = _read_private(path)
        account = json.loads(raw)
        fields = ("issuer", "client_id", "subject", "id_token", "refresh_token", "scope", "access_token", "expires_at")
        if (not isinstance(account, dict) or account.get("issuer") != ISSUER
                or any(not isinstance(account.get(key), str) or not account[key] for key in fields)
                or not CLIENT_ID.fullmatch(account["client_id"]) or not PLAN_SCOPES <= set(account["scope"].split())
                or datetime.fromisoformat(account["expires_at"]).tzinfo is None):
            raise ValueError
        return {k: account[k] for k in fields}, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, raw)
    except FileNotFoundError: return None, None
    except OpenRSIError: raise
    except (ValueError, KeyError, TypeError):
        raise OpenRSIError("Could not read the saved OpenAI OAuth session.") from None
@contextmanager
def _locked_path(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_private_mode(path.parent.lstat(), stat.S_ISDIR)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try: fd = os.open(path.with_suffix(".lock"), flags, 0o600)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENXIO): raise OpenRSIError(_PRIVATE_ERROR) from None
        raise
    try:
        _check_private_mode(os.fstat(fd), stat.S_ISREG)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(fd, fcntl.LOCK_UN)
    finally: os.close(fd)
def login(label):
    path = session_path(label)
    with _locked_path(path.parent / "host.json"): host = _host(path.parent / "host.json")
    with _locked_path(path): current, before = _account_snapshot(path)
    print(f"Connecting OpenAI account: {label}.", file=sys.stderr, flush=True)
    updated = _authorize(host, current)
    with _locked_path(path):
        if _account_snapshot(path)[1] != before:
            raise OpenRSIError("The saved OpenAI OAuth session changed while sign-in was in progress. Run the command again.")
        export_private_json(path, updated)
    print(f"Connected OpenAI account: {label}.", file=sys.stderr, flush=True)
def access_token(label, *forbidden, min_remaining_seconds=0):
    path = session_path(label, *forbidden)
    reconnect = f"Run `openrsi-space local login-openai --account {label}` to connect this OpenAI account."
    if not path.parent.exists(): raise OpenRSIError(reconnect)
    minimum = timedelta(seconds=max(0, min_remaining_seconds or 0))
    with _locked_path(path):
        account, _ = _account_snapshot(path)
        if account is None: raise OpenRSIError(reconnect)
        if datetime.fromisoformat(account["expires_at"]) > datetime.now(timezone.utc) + minimum + REFRESH_BEFORE:
            validate_session_access(_access(account))
            return _access(account)
        try:
            rotated = _request_json(TOKEN, {"grant_type": "refresh_token", "client_id": account["client_id"], "refresh_token": account["refresh_token"]})
        except _InvalidGrant: raise OpenRSIError(reconnect) from None
        updated = _replace_tokens(account, rotated)
        export_private_json(path, updated)
        if minimum and datetime.fromisoformat(updated["expires_at"]) <= datetime.now(timezone.utc) + minimum:
            print(f"Warning: refreshed OpenAI OAuth token expires before the {int(minimum.total_seconds())}s run limit.", file=sys.stderr, flush=True)
        return _access(updated)
