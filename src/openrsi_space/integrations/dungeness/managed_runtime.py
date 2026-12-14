"""Fetch the CLI's tested runtime, without modifying user checkouts or old runs."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from openrsi_space.common import OpenRSIError


REPOSITORY = 'https://github.com/Layr-Labs/dungeness.git'
# Release pin, shared by all supported problems. Update only after compatibility tests.
# Always pin public source, never a deployment-local snapshot that solvers
# cannot fetch from REPOSITORY.
REVISION = '7954e5adbd8d9b4e42243338db5fdd86c7e6f3bf'


def _git(root, *args):
    try:
        result = subprocess.run(
            ['git', '-C', str(root), *args], capture_output=True, text=True,
            timeout=180, env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OpenRSIError('Cannot prepare managed Dungeness. Check Git and network access, then retry; '
                           'no model calls were started by runtime preparation.') from error
    if result.returncode:
        # Git diagnostics may include credentials from local URL rewriting; do not echo them.
        raise OpenRSIError('Cannot prepare managed Dungeness. Check Git/network access and cache permissions, '
                           'then retry, or supply a clean compatible checkout with --dungeness PATH.')
    return result.stdout.strip()


def _validate(root):
    if (not (root / 'dungeness').is_file()
            or _git(root, 'rev-parse', 'HEAD') != REVISION
            or _git(root, 'status', '--porcelain', '--untracked-files=all')):
        raise OpenRSIError(f'Managed Dungeness cache is incomplete or modified: {root}. '
                           'Move that cache directory aside and retry, or use --dungeness PATH. '
                           'No older runtime was selected.')


def checkout_revision(root):
    """Return the commit of a clean checkout at root when Git can verify it."""
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='')
    git = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', str(root)]
    options = dict(stderr=subprocess.DEVNULL, text=True, errors='surrogateescape', timeout=15, env=env)
    try:
        top = subprocess.check_output([*git, 'rev-parse', '--show-toplevel'], **options).removesuffix('\n')
        if not os.path.samefile(top, root):
            return None
        if subprocess.check_output(
            [*git, 'status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none'], **options
        ):
            return None
        revision = subprocess.check_output([*git, 'rev-parse', 'HEAD'], **options).removesuffix('\n')
        return revision if re.fullmatch(r'[0-9a-f]{40}', revision) else None
    except subprocess.TimeoutExpired:
        print("Could not read the gateway checkout's version in time. Its revision will be unrecorded.",
              file=sys.stderr, flush=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return None


@contextmanager
def _locked(path):
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def resolve(override=None):
    """An explicit checkout wins; otherwise reuse or atomically install the pin."""
    if override is not None:
        return Path(override).expanduser().resolve()
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache').expanduser()
    parent = cache / 'openrsi-space' / 'runtimes' / 'dungeness'
    target = parent / REVISION
    try:
        parent.mkdir(parents=True, exist_ok=True)
        with _locked(parent / f'{REVISION}.lock'):
            if target.exists():
                _validate(target)
                return target
            print(f'Preparing managed Dungeness {REVISION[:12]} (no model calls)…',
                  file=sys.stderr, flush=True)
            with tempfile.TemporaryDirectory(prefix='.download-', dir=parent) as temporary:
                root = Path(temporary) / 'checkout'
                root.mkdir()
                _git(root, 'init', '--quiet')
                _git(root, 'fetch', '--quiet', '--depth=1', REPOSITORY, REVISION)
                _git(root, 'checkout', '--quiet', '--detach', 'FETCH_HEAD')
                _validate(root)
                root.rename(target)
        return target
    except OSError as error:
        raise OpenRSIError(f'Cannot use Dungeness cache at {parent}. Check cache permissions and disk space, '
                           'then retry, or use --dungeness PATH.') from error
