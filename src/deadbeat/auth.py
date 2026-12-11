"""Where the token lives, and how it is read back.

A personal access token is minted in the dashboard and pasted in here. The
CLI never performs a browser sign-in: that would mean running a local
callback server and handling a session, for a credential the dashboard
already hands out in one click.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

TOKEN_PREFIX = "dbt_"
ENV_VAR = "DEADBEAT_TOKEN"


def config_dir() -> Path:
    """XDG if set, ~/.config otherwise. DEADBEAT_CONFIG_DIR overrides both,
    which is what makes the tests able to run without touching a real home."""
    override = os.environ.get("DEADBEAT_CONFIG_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg else Path.home() / ".config"
    return root / "deadbeat"


def credentials_path() -> Path:
    return config_dir() / "credentials.json"


def looks_like_token(value: str) -> bool:
    """A shape check, not a validity check.

    It exists to catch the two things people actually paste by accident: an
    empty line, and something that is not a deadbeat token at all. Whether
    the token is live is the server's answer to give, and asking it is what
    `login` does next.
    """
    value = value.strip()
    return value.startswith(TOKEN_PREFIX) and len(value) > len(TOKEN_PREFIX)


def load_token() -> str | None:
    """The environment wins over the file.

    That ordering is what makes this usable in CI: a workflow sets
    DEADBEAT_TOKEN from its own secret store and never runs `login`, and a
    developer's own stored token can never leak into a shared runner by
    being found first.
    """
    from_env = os.environ.get(ENV_VAR, "").strip()
    if from_env:
        return from_env

    path = credentials_path()
    try:
        stored = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    token = stored.get("token")
    return token.strip() if isinstance(token, str) and token.strip() else None


def save_token(token: str) -> Path:
    """Write the token 0600, inside a directory this creates 0700.

    The file is opened through os.open so the restrictive mode applies at
    creation: a file that is briefly world-readable on a shared machine is
    still a file that was world-readable.

    An existing directory is left exactly as it is. The earlier version
    chmod'd it, which was wrong twice over. DEADBEAT_CONFIG_DIR can name any
    directory, so `DEADBEAT_CONFIG_DIR=$HOME` meant chmod 0700 on a home
    directory, and the comment claimed a guarantee the mkdir-then-chmod
    sequence did not provide anyway.
    """
    directory = config_dir()
    if not directory.exists():
        # mode on mkdir is applied at creation and masked by umask, so the
        # explicit chmod below covers a umask that would have widened it.
        directory.mkdir(parents=True, exist_ok=True, mode=stat.S_IRWXU)
        if directory.exists():
            os.chmod(directory, stat.S_IRWXU)

    path = credentials_path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as handle:
        json.dump({"token": token.strip()}, handle)
        handle.write("\n")
    return path


def clear_token() -> bool:
    path = credentials_path()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
