"""API-key handoff and separate local-only subscription credential helpers."""
from openrsi_space.compatibility import MODEL_TOKEN_HEADER
import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from openrsi_space.common import OpenRSIError, canonical
from openrsi_space.protocol import APIError

TEMPORARY_GRANT = "grant_temporary_provider"
PLATFORM_GRANT = "grant_platform_funded"

def platform_access(evaluation):
    return evaluation["llm_access"]["grant_id"] == PLATFORM_GRANT

TOKEN_HEADER = MODEL_TOKEN_HEADER
MAX_TOKEN_BYTES = 8192
# Credential serialization/staging formats, not the service admission policy.
# Provider availability is discovered from the selected Dungeness runtime.
PROVIDER_ENV = {"openai": "TESTBED_OPENAI_API_KEY", "anthropic": "TESTBED_ANTHROPIC_API_KEY",
                "openrouter": "TESTBED_OPENROUTER_API_KEY",
                "google": "TESTBED_GEMINI_API_KEY", "xai": "TESTBED_XAI_API_KEY"}
LOCAL_ONLY_ENV = {"amazon-bedrock-claude": "TESTBED_AWS_BEARER_TOKEN_BEDROCK"}
LOCAL_PLAN_KEYS = {"minimax-subscription": "TESTBED_MINIMAX_CODING_PLAN_KEY"}
LOCAL_SESSION_ENV = {"claude-subscription": "TESTBED_CLAUDE_ACCESS_TOKEN",
                     "grok-subscription": "TESTBED_GROK_SUBSCRIPTION_TOKEN"}
PROVIDERS = frozenset(PROVIDER_ENV) | LOCAL_ONLY_ENV.keys() | LOCAL_PLAN_KEYS.keys() | LOCAL_SESSION_ENV.keys() | {"openai-chatgpt", "google-vertex"}
OPENAI_OAUTH_PROVIDER = "openai-oauth"
OPENAI_OAUTH_ENV = {OPENAI_OAUTH_PROVIDER: "TESTBED_OPENAI_OAUTH_ACCESS_TOKEN"}
SUBSCRIPTION_PROVIDERS = frozenset(LOCAL_SESSION_ENV) | LOCAL_PLAN_KEYS.keys() | {"openai-chatgpt", OPENAI_OAUTH_PROVIDER}
# Read historical configurations without re-enabling their credentials or execution.
RETIRED_PROVIDERS = frozenset({"kimi-code", "moonshot", "grok-subscription", "minimax-subscription"})

def require_active_models(models):
    for model in models:
        if model["provider"] in RETIRED_PROVIDERS:
            raise OpenRSIError("This provider integration is retired; choose a provider supported by the selected Dungeness runtime.")

def require_remote_models(models):
    """Subscription credentials are local-only, never a remote handoff."""
    require_active_models(models)
    if any(model['provider'] in LOCAL_ONLY_ENV for model in models):
        raise OpenRSIError('Bedrock credentials are local-only. Use platform-funded OpenRouter for remote verification.')
    if any(model['provider'] == 'google-vertex' for model in models):
        raise OpenRSIError('Vertex OAuth credentials are local-only. Use platform-funded OpenRouter for remote verification.')
    if any(model['provider'] in SUBSCRIPTION_PROVIDERS for model in models):
        raise OpenRSIError('Remote subscription-token submission has been removed. Use platform-funded API access.')

PREFIX = "chatgpt_"
ACCESS_PREFIX = "providers_"

def temporary_access(evaluation):
    return evaluation["llm_access"]["grant_id"] == TEMPORARY_GRANT

def validate_token(token):
    if (not isinstance(token, str) or not 8 <= len(token) <= MAX_TOKEN_BYTES
            or any(ord(character) < 33 or ord(character) > 126 for character in token)):
        raise APIError(400, "Supply a provider access token through the private token prompt.")

def validate_access(access):
    if (not isinstance(access, dict) or set(access) != {"access_token", "id_token", "account_id", "last_refresh"}
            or any(not isinstance(v, str) or not v or len(v) > 8192 for v in access.values())):
        raise OpenRSIError("A valid ChatGPT Codex login is required.")

def encode_codex_access(path):
    try:
        document = json.loads(Path(path).expanduser().read_text())
        if document.get("auth_mode") != "chatgpt":
            raise ValueError
        access = {name: document["tokens"].get(name) for name in ("access_token", "id_token", "account_id")}
        # Codex recognizes the login without this metadata but omits bearer
        # authentication on Responses requests. Preserve the native timestamp.
        access["last_refresh"] = document.get("last_refresh")
        validate_access(access)
        result = PREFIX + base64.urlsafe_b64encode(canonical(access)).decode()
        validate_token(result)
        return result
    except (OSError, ValueError, KeyError, TypeError):
        raise OpenRSIError("Cannot read a valid ChatGPT login from the selected Codex auth file.") from None

def decode_codex_access(value):
    try:
        if not isinstance(value, str) or not value.startswith(PREFIX):
            raise ValueError
        access = json.loads(base64.b64decode(value[len(PREFIX):], altchars=b"-_", validate=True))
        validate_access(access)
        return access
    except (ValueError, TypeError):
        raise OpenRSIError("Invalid local Codex access; select a valid local login file.") from None

def encode_provider_access(document):
    """Encode API keys only for the optional HTTPS handoff channel."""
    validate_remote_provider_access(document)
    encoded = ACCESS_PREFIX + base64.urlsafe_b64encode(canonical(document)).decode()
    validate_token(encoded)
    return encoded

def validate_remote_provider_access(document):
    if not isinstance(document, dict) or not document or set(document) - set(PROVIDER_ENV):
        raise OpenRSIError('Remote credential maps accept API keys only; subscription-token submission has been removed.')
    validate_provider_access(document)
    for value in document.values():
        validate_api_key(value)

def validate_api_key(value):
    validate_token(value)
    if value.startswith(('chatgpt_', 'providers_', 'sk-ant-oat', 'eyJ')):
        raise OpenRSIError('Remote subscription-token submission has been removed; supply an API key.')

def remote_api_keys(token):
    """Accept a raw API key or a strictly API-key-only provider map."""
    validate_token(token)
    if not token.startswith(ACCESS_PREFIX):
        validate_api_key(token)
        return token
    try:
        access = json.loads(base64.b64decode(token[len(ACCESS_PREFIX):], altchars=b'-_', validate=True))
    except (ValueError, TypeError):
        raise OpenRSIError('Invalid remote API-key map.') from None
    validate_remote_provider_access(access)
    return access

def decode_remote_access(evaluation, token):
    """Decode API keys without any subscription-login decoding or staging."""
    from openrsi_space.contracts.accounting import evaluation_models
    models = evaluation_models(evaluation)
    require_remote_models(models)
    providers = {model['provider'] for model in models}
    access = remote_api_keys(token)
    try:
        if isinstance(access, str):
            if len(providers) != 1:
                raise ValueError
            access = {next(iter(providers)): access}
        validate_remote_provider_access(access)
        if set(access) != providers:
            raise ValueError
        return access
    except (ValueError, TypeError, AttributeError):
        raise OpenRSIError("API keys must cover exactly the run's provider set.") from None

def validate_session_access(value):
    # Exact fields deliberately exclude refresh tokens and entire login files.
    if not isinstance(value, dict) or set(value) != {"access_token", "expires_at"}:
        raise OpenRSIError("Session access requires only access_token and expires_at; refresh credentials stay local.")
    validate_token(value["access_token"])
    if any(c in value["access_token"] for c in "'\"\\$`#"):
        raise OpenRSIError("Access token contains unsupported environment-file characters.")
    try:
        stamp = value["expires_at"]
        if not isinstance(stamp, str) or len(stamp) > 64 or any(ord(c) < 33 or ord(c) > 126 for c in stamp):
            raise ValueError
        expiry = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            raise ValueError
    except (AttributeError, ValueError, TypeError, OverflowError):
        raise OpenRSIError("Session access requires a future expires_at timestamp with a timezone.") from None


def claude_access(package):
    """Import only temporary access from the selected local Claude login."""
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').expanduser()
    source = config / '.credentials.json'
    if source.resolve().is_relative_to(Path(package).resolve()):
        raise OpenRSIError('Keep the Claude login outside the harness source directory.')
    hint = ('Run `claude auth login`, select your Claude subscription, then retry this command. '
            'An explicit --provider-access-file remains supported.')
    try:
        raw = None
        if sys.platform == 'darwin':
            item = os.environ.get('CLAUDE_KEYCHAIN_ITEM')
            # Custom Claude configurations have distinct entries. Never read
            # another account's default entry when a custom config is selected.
            if item or not os.environ.get('CLAUDE_CONFIG_DIR'):
                result = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s',
                                         item or 'Claude Code-credentials', '-w'],
                                        capture_output=True, timeout=30, check=False)
                if result.returncode == 0:
                    raw = result.stdout
                elif result.returncode != 44:  # Item not found; Claude may use its file fallback.
                    raise OpenRSIError('Cannot access the selected Claude login. Allow credential access and retry. ' + hint)
            elif not source.is_file():
                raise OpenRSIError('For this custom Claude configuration, select its credential entry with '
                                   'CLAUDE_KEYCHAIN_ITEM or supply --provider-access-file.')
        if raw is None:
            raw = source.read_bytes()
    except (OSError, subprocess.SubprocessError):
        raise OpenRSIError('Cannot read the selected Claude login. ' + hint) from None
    try:
        login = json.loads(raw)['claudeAiOauth']
        millis = login['expiresAt']
        if type(millis) is not int:
            raise ValueError
        access = {'access_token': login['accessToken'],
                  'expires_at': datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()}
        validate_session_access(access)
        return access
    except (ValueError, KeyError, TypeError, OverflowError):
        raise OpenRSIError('Cannot read an unexpired Claude subscription login. ' + hint) from None


def grok_access(path):
    """Read an explicitly selected first-party login; never export refresh data."""
    try:
        document = json.loads(Path(path).expanduser().read_text())
        entries = [entry for key, entry in document.items()
                   if key.startswith('https://auth.x.ai::') and isinstance(entry, dict)
                   and entry.get('auth_mode') == 'oidc'
                   and entry.get('oidc_issuer') == 'https://auth.x.ai']
        if len(entries) != 1:
            raise ValueError
        access = {'access_token': entries[0]['key'], 'expires_at': entries[0]['expires_at']}
        validate_session_access(access)
        return access
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise OpenRSIError('Cannot read one unexpired first-party Grok login. Run `grok login --device-auth` locally.') from None


def validate_vertex_access(value):
    if not isinstance(value, dict) or set(value) != {'access_token', 'expires_at', 'project_id'}:
        raise OpenRSIError('Vertex access requires access_token, expires_at and project_id; keep refresh credentials local.')
    validate_session_access({k: value[k] for k in ('access_token', 'expires_at')})
    if not isinstance(value['project_id'], str) or not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{1,20}', value['project_id']):
        raise OpenRSIError('Supply a valid Vertex project ID or project number.')


def provider_environment(provider, value):
    """Shared local/remote credential staging; values go only to private tmpfs."""
    if provider == 'google-vertex':
        validate_vertex_access(value)
        return {'TESTBED_VERTEX_ACCESS_TOKEN': value['access_token'],
                'TESTBED_VERTEX_ACCESS_TOKEN_EXPIRES_AT': value['expires_at'],
                'TESTBED_VERTEX_PROJECT_ID': value['project_id']}
    if provider in LOCAL_SESSION_ENV or provider in OPENAI_OAUTH_ENV:
        validate_session_access(value)
        name = LOCAL_SESSION_ENV.get(provider) or OPENAI_OAUTH_ENV[provider]
        return {name: value["access_token"], name + "_EXPIRES_AT": value["expires_at"]}
    if provider in LOCAL_PLAN_KEYS:
        return {LOCAL_PLAN_KEYS[provider]: value}
    if provider in PROVIDER_ENV:
        return {PROVIDER_ENV[provider]: value}
    if provider in LOCAL_ONLY_ENV:
        return {LOCAL_ONLY_ENV[provider]: value}
    return {}


def validate_provider_access(document):
    if not isinstance(document, dict) or not document or set(document) - PROVIDERS:
        raise OpenRSIError("Provider access must map supported providers to temporary credentials.")
    for provider, value in document.items():
        if provider == "openai-chatgpt":
            validate_access(value)
        elif provider == 'google-vertex':
            validate_vertex_access(value)
        elif provider in LOCAL_SESSION_ENV:
            validate_session_access(value)
        else:
            validate_token(value)
            if any(c in value for c in "'\"\\$`#"):
                raise OpenRSIError("Provider token contains unsupported environment-file characters.")
