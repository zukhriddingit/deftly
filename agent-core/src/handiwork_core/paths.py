"""Where Handiwork keeps its files on this Mac: settings, the API token, data and logs.

Every function takes an optional environment mapping so tests can point it at temporary folders.
The API token is never printed, logged or returned by an API; this module only reads and creates it.
"""

import os
import secrets
from pathlib import Path


def _env(env):
    return os.environ if env is None else env


def config_dir(env=None):
    """~/.config/handiwork, or HANDIWORK_CONFIG_DIR."""
    return Path(_env(env).get("HANDIWORK_CONFIG_DIR") or "~/.config/handiwork").expanduser()


def data_dir(env=None):
    """~/Library/Application Support/Handiwork, or HANDIWORK_DATA_DIR."""
    return Path(_env(env).get("HANDIWORK_DATA_DIR") or "~/Library/Application Support/Handiwork").expanduser()


def logs_dir(env=None):
    """~/Library/Logs/Handiwork, or HANDIWORK_LOGS_DIR."""
    return Path(_env(env).get("HANDIWORK_LOGS_DIR") or "~/Library/Logs/Handiwork").expanduser()


def token_file(env=None):
    return config_dir(env) / "token"


def core_env_file(env=None):
    """The core's settings and model keys (dotenv, 0600)."""
    return config_dir(env) / "core.env"


def default_db(env=None):
    return data_dir(env) / "handiwork.db"


def private_dir(path):
    """Create `path` (and parents) readable by this user only; tighten it if it already exists."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private(path, text):
    """Write `text` to `path` with mode 0600, atomically (a temporary file renamed into place)."""
    path = Path(path)
    private_dir(path.parent)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return path


def read_token(env=None):
    """HANDIWORK_API_TOKEN, else the token file's first line, else None."""
    if token := (_env(env).get("HANDIWORK_API_TOKEN") or "").strip():
        return token
    try:
        return token_file(env).read_text().strip() or None
    except (FileNotFoundError, NotADirectoryError):
        return None


def ensure_token(env=None):
    """The token in use, creating the token file (0600, in a 0700 folder) when there is none.

    An existing token is never overwritten, and a token given in HANDIWORK_API_TOKEN is never written
    to disk. If another process creates the file at the same moment, its token wins.
    """
    if token := read_token(env):
        return token
    path = token_file(env)
    private_dir(path.parent)
    token = secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if existing := read_token(env):
            return existing
        raise
    with os.fdopen(fd, "w") as handle:
        handle.write(token + "\n")
    return token
