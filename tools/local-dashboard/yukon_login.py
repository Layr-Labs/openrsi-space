"""Manager-owned Yukon device login. Browser receives only public status and approval code."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import jobs


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def origin(value):
    if not isinstance(value, str) or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError('Invalid sign-in service address.')
    p = urlsplit(value)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/'):
        raise ValueError('Sign-in requires a trusted HTTPS service origin.')
    return value.rstrip('/')


def call(url, body=None, token=None, key=None):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if key:
        headers['apikey'] = key
    if body is not None:
        headers['Content-Type'] = 'application/json'
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError('Sign-in response exceeded its size limit.')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Invalid sign-in response.')
        return data
    except HTTPError as error:
        # Do not echo provider bodies, URLs or credential-bearing headers.
        raise ValueError(f'Yukon sign-in request failed (HTTP {error.code}). Try signing in again.') from None
    except (URLError, OSError, json.JSONDecodeError):
        raise ValueError('Could not reach the sign-in service. Check your connection and try again.') from None


def secret(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 4096 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError('Invalid sign-in session.')
    return value


def positive(value, maximum):
    if type(value) not in (int, float) or not 0 < value <= maximum:
        raise ValueError('Invalid sign-in lifetime.')
    return value


class YukonLogin:
    def __init__(self, directory, api=None, verifier=None, request=call, clock=time.time):
        self.directory = Path(directory) / 'yukon-account'
        self.api = origin(api or os.environ.get('OPENRSI_YUKON_API_URL', 'https://api-dev.yukon.org'))
        self.verifier = origin(verifier or os.environ.get('OPENRSI_EVALUATOR_URL', 'https://3.21.93.126'))
        self.request, self.clock = request, clock
        self.lock = threading.RLock()
        self.pending = None
        self.cancel = threading.Event()
        self.message = ''
        self.session_file = self.directory / 'session.json'

    def saved(self):
        value = jobs.read(self.session_file, {})
        if not isinstance(value, dict) or value.get('api') != self.api:
            return {}
        account = value.get('account')
        if (not isinstance(account, dict) or set(account) != {'id', 'username'}
                or not isinstance(account['id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', account['id'])
                or not isinstance(account['username'], str)
                or type(value.get('expires_at')) not in (int, float)
                or not all(isinstance(value.get(k), str) for k in ('auth', 'key', 'refresh'))):
            return {}
        return value

    def token_path(self, account):
        identity = hashlib.sha256((self.api + '\0' + account['id']).encode()).hexdigest()
        return self.directory / (identity + '.token')

    def avatar(self, account):
        """Display metadata only; identity is verified by /api/cli/account at sign-in."""
        try:
            # Reuse the account's saved token so existing sign-ins get their
            # GitHub picture without another login or profile network request.
            with self.token_path(account).open() as stream:
                token = stream.read(16385)
            if len(token) > 16384:
                return None
            parts = token.split('.')
            if len(parts) != 3:
                return None
            payload = base64.b64decode(parts[1] + '=' * (-len(parts[1]) % 4),
                                       altchars=b'-_', validate=True)
            value = json.loads(payload).get('user_metadata', {}).get('avatar_url')
            if (not isinstance(value, str) or len(value) > 2048
                    or any(ord(c) < 33 or ord(c) == 127 for c in value)):
                return None
            url = urlsplit(value)
            if (url.scheme == 'https' and url.hostname == 'avatars.githubusercontent.com'
                    and url.port in (None, 443) and not url.username and not url.password and not url.fragment):
                return value
        except (OSError, ValueError, AttributeError):
            pass
        return None

    def status(self):
        with self.lock:
            session = self.saved()
            account = session.get('account')
            state = 'signed_in' if account else 'signed_out'
            if self.pending is not None:
                state = 'pending'
            # An expired access token is renewed privately when needed; the
            # saved refresh session keeps the user connected between visits.
            return {'state': state, 'account': account, 'avatar_url': self.avatar(account) if account else None,
                    'message': self.message,
                    'api': self.api, 'verifier': self.verifier, **(self.pending or {})}

    def start(self):
        with self.lock:
            if self.pending is not None:
                return self.status()  # An uncertain/repeated click reuses this attempt.
            self.cancel = threading.Event()
            self.pending, self.message = {}, ''
            threading.Thread(target=self._login, args=(self.cancel,), daemon=True).start()
            return self.status()

    def _login(self, cancel):
        try:
            verifier = secrets.token_urlsafe(32)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            config = self.request(self.api + '/cli/auth/device', {'codeChallenge': challenge})
            device = config.get('deviceCode', '')
            code = config.get('userCode', '')
            if not re.fullmatch(r'[a-f0-9]{64}', device) or not re.fullmatch(r'[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}', code):
                raise ValueError('Invalid Yukon approval code.')
            url = config.get('verificationUri', '')
            if not isinstance(url, str) or not url.endswith('/cli/auth/verify'):
                raise ValueError('Invalid Yukon sign-in link.')
            origin(url[:-len('/cli/auth/verify')])
            auth = origin(config.get('supabaseUrl'))
            key = secret(config.get('publishableKey'))
            deadline = self.clock() + min(positive(config.get('expiresIn'), 86400), 600)
            interval = min(positive(config.get('interval'), 60), 20)
            with self.lock:
                if cancel.is_set():
                    return
                self.pending = {'verification_url': url, 'user_code': code, 'expires_at': deadline}
            while self.clock() < deadline and not cancel.wait(interval):
                try:
                    value = self.request(self.api + '/cli/auth/device/poll', {'deviceCode': device})
                except ValueError:
                    interval = min(20, interval * 2)
                    continue
                state = value.get('status')
                if state == 'pending':
                    continue
                if state in ('denied', 'expired'):
                    raise ValueError('Yukon sign-in was declined or expired. Sign in again when ready.')
                if state != 'approved':
                    raise ValueError('Invalid Yukon approval response.')
                credentials = self.request(auth + '/auth/v1/token?grant_type=pkce',
                    {'auth_code': secret(value.get('authorizationCode')), 'code_verifier': verifier}, key=key)
                account = self._account(secret(credentials.get('access_token')))
                with self.lock:
                    if cancel.is_set():
                        return
                    self._save(credentials, account, auth, key)
                    self.pending, self.message = None, ''
                return
            if not cancel.is_set():
                raise ValueError('Yukon sign-in timed out. Sign in again when ready.')
        except (ValueError, TypeError, OSError):
            with self.lock:
                if not cancel.is_set():
                    # A generic message cannot accidentally reveal provider payloads.
                    self.pending = None
                    self.message = 'Sign-in did not complete. Check your connection, then try again.'

    def _account(self, token):
        result = self.request(self.api + '/api/cli/account', token=token).get('account', {})
        if not isinstance(result, dict):
            raise ValueError('Yukon did not return a valid account.')
        identifier, username = result.get('id'), result.get('username')
        if (not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier)
                or not isinstance(username, str) or not 1 <= len(username) <= 120
                or any(ord(c) < 32 or ord(c) == 127 for c in username)):
            raise ValueError('Yukon did not return a valid account.')
        return {'id': identifier, 'username': username}

    def _save(self, credentials, account, auth, key):
        token = secret(credentials.get('access_token'))
        refresh = secret(credentials.get('refresh_token'))
        expires = self.clock() + positive(credentials.get('expires_in'), 86400 * 365)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        previous = self.saved().get('account')
        path = self.token_path(account)
        temporary = path.with_suffix('.tmp')
        with open(temporary, 'w', opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            os.chmod(temporary, 0o600)
            stream.write(token)
        temporary.replace(path)
        # Refresh updates the same account-specific path used by retained runs.
        jobs.write(self.session_file, {'api': self.api, 'account': account, 'auth': auth,
                   'key': key, 'refresh': refresh, 'expires_at': expires})
        os.chmod(self.session_file, 0o600)
        if previous and previous['id'] != account['id']:
            self.token_path(previous).unlink(missing_ok=True)

    def credentials(self):
        with self.lock:
            if self.pending is not None:
                raise ValueError('Finish Yukon sign-in before making or submitting an attested run.')
            session = self.saved()
            account = session.get('account')
            if not account:
                raise ValueError('Sign in to Yukon before making an attested run.')
            path = self.token_path(account)
            if session.get('expires_at', 0) <= self.clock() + 60 or not path.is_file():
                value = self.request(origin(session['auth']) + '/auth/v1/token?grant_type=refresh_token',
                    {'refresh_token': secret(session['refresh'])}, key=secret(session['key']))
                actual = self._account(secret(value.get('access_token')))
                if actual['id'] != account['id']:
                    raise ValueError('Yukon account changed. Sign in again before continuing.')
                self._save(value, actual, session['auth'], session['key'])
            return {'endpoint': self.verifier, 'token_file': str(path.resolve())}

    def refresh_for_submission(self, target):
        # Refresh only a manager-owned token for the original run's account.
        if not isinstance(target, dict) or not isinstance(target.get('token_file', ''), str):
            raise ValueError('The saved submission account is invalid. Check the retained run files.')
        path = Path(target.get('token_file', '')).resolve()
        if path.parent != self.directory.resolve():
            return
        with self.lock:
            account = self.saved().get('account')
            if not account or path != self.token_path(account).resolve() or target.get('endpoint') != self.verifier:
                raise ValueError('Sign in to the Yukon account that started this run before submitting.')
            self.credentials()

    def disconnect(self):
        with self.lock:
            self.cancel.set()
            session = self.saved()
            if session.get('account'):
                self.token_path(session['account']).unlink(missing_ok=True)
            self.session_file.unlink(missing_ok=True)
            self.pending, self.message = None, ''
            return self.status()
