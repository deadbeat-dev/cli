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


def read_entry(path: Path, data: dict[str, Any]) -> tuple[str, str | None]:
    """Read the script, and the requirements file if one is named and present.

    A named-but-missing requirements file is an error, not a shrug: it means
    the deploy would quietly install nothing and the job would fail on an
    import at 3am. A requirements file that is simply not configured is
    fine, and so is an empty one.
    """
    root = path.parent
    entry_name = data.get("entry") or "main.py"
    entry = root / entry_name
    if not entry.is_file():
        raise ProjectError(f"entry script not found: {entry}")
    script = entry.read_text()
    if not script.strip():
        raise ProjectError(f"{entry} is empty")

    requirements = None
    requirements_name = data.get("requirements")
    if requirements_name:
        requirements_path = root / requirements_name
        if not requirements_path.is_file():
            raise ProjectError(
                f"requirements file named in {FILENAME} but not found: {requirements_path}"
            )
        requirements = requirements_path.read_text()

    return script, requirements
