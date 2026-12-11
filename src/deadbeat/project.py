"""deadbeat.json: the file that makes a deploy land on the same job twice.

This is the only reason the CLI can be idempotent. Without a stored job id,
`deploy` would either create a new job every time or guess by name, and
guessing by name means two people with a job called "sync" fight over one
row. Vercel and Railway solve it the same way, by writing an id next to the
code.

It is meant to be committed. The id is not a credential: nothing can be done
with it without a token, and committing it is what lets a deploy from CI or
from a second machine reach the job this directory already owns.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILENAME = "deadbeat.json"


class ProjectError(Exception):
    pass


def find(start: Path | None = None) -> Path | None:
    """Walk up from here looking for deadbeat.json, the way git finds .git.

    So `deadbeat run` works from a subdirectory of the project rather than
    only from its root, which is where people actually are.
    """
    current = (start or Path.cwd()).resolve()
    for directory in [current, *current.parents]:
        candidate = directory / FILENAME
        if candidate.is_file():
            return candidate
    return None


def load(start: Path | None = None) -> tuple[Path, dict[str, Any]]:
    path = find(start)
    if path is None:
        raise ProjectError(
            f"no {FILENAME} here or in any parent directory. run `deadbeat init` first"
        )
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise ProjectError(f"{path} is not valid json: {exc}") from None
    if not isinstance(data, dict):
        raise ProjectError(f"{path} must contain a json object")
    return path, data


def save(path: Path, data: dict[str, Any]) -> None:
    ordered = {key: data[key] for key in _KEY_ORDER if key in data}
    ordered.update({k: v for k, v in data.items() if k not in ordered})
    path.write_text(json.dumps(ordered, indent=2) + "\n")


# Written in this order so a human reading the file sees what it is before
# how it runs, and the machine-written id last.
_KEY_ORDER = ("name", "entry", "requirements", "timeout_seconds", "schedule", "job_id")


def job_id(data: dict[str, Any]) -> str | None:
    value = data.get("job_id")
    return value if isinstance(value, str) and value else None


DEFAULT_ENTRY = "main.py"
DEFAULT_REQUIREMENTS = "requirements.txt"


def _inside(root: Path, name: str, field: str) -> Path:
    """Resolve a path named in deadbeat.json, refusing to leave the project.

    deadbeat.json is designed to be committed, which means it arrives from
    every repository anyone clones. `Path("/project") / "/etc/passwd"` is
    `/etc/passwd` in pathlib, so without this a cloned repo could name an
    absolute path and have `deploy` upload a file from the machine running
    it. resolve() runs first so a symlink pointing out of the tree is caught
    too.
    """
    if not name or not isinstance(name, str):
        raise ProjectError(f"{field} in {FILENAME} must be a non-empty string")
    candidate = Path(name)
    if candidate.is_absolute():
        raise ProjectError(f"{field} in {FILENAME} must be a relative path, got {name!r}")

    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ProjectError(
            f"{field} in {FILENAME} points outside the project directory: {name!r}"
        )
    return resolved


def read_entry(path: Path, data: dict[str, Any]) -> tuple[str, str | None]:
    """Read the script, and the requirements file if there is one.

    Requirements come from DISK, not from whether deadbeat.json mentions
    them. That is the fix for the worst bug this CLI has had: `init` recorded
    the key only if requirements.txt already existed, so the ordinary order
    of work (init, write a script, then add the dependency it needs) produced
    a config that never mentioned the file. Deploy then sent nothing, the
    server refused the script for importing a package it was not told about,
    and creating requirements.txt changed nothing on the next attempt. Any
    script importing `requests` could not be deployed, forever.

    So: a requirements file named explicitly must exist, because a name that
    resolves to nothing means the deploy would silently install nothing and
    the job would die on an import at whatever hour it is scheduled for. A
    file that is simply present is used. An empty one is fine, and means
    there are none.
    """
    root = path.parent
    entry = _inside(root, data.get("entry") or DEFAULT_ENTRY, "entry")
    if not entry.is_file():
        raise ProjectError(f"entry script not found: {entry}")
    script = entry.read_text()
    if not script.strip():
        raise ProjectError(f"{entry} is empty")

    named = data.get("requirements")
    if named:
        requirements_path = _inside(root, named, "requirements")
        if not requirements_path.is_file():
            raise ProjectError(
                f"requirements file named in {FILENAME} but not found: {requirements_path}"
            )
        return script, requirements_path.read_text()

    found = root / DEFAULT_REQUIREMENTS
    if found.is_file():
        return script, found.read_text()
    return script, None
