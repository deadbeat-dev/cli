"""Printing. Lowercase, aligned, colour only when a human is looking."""

from __future__ import annotations

import datetime as dt
import os
import sys

# The statuses a run can end on. Anything else means it is still moving, so
# polling keeps going. Mirrors the API's own terminal set.
TERMINAL = frozenset(
    {"succeeded", "failed", "timeout", "build_failed", "build_timeout", "error"}
)
_BAD = frozenset({"failed", "timeout", "build_failed", "build_timeout", "error"})

_GREEN = "\033[32m"
_RED = "\033[31m"
_AMBER = "\033[33m"
_DIM = "\033[2m"
_RESET = "\033[0m"


def colour_enabled() -> bool:
    """NO_COLOR is honoured because it is the convention, and a pipe gets no
    escape codes because the commonest thing done to this output is grep."""
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _paint(text: str, code: str) -> str:
    return f"{code}{text}{_RESET}" if colour_enabled() else text


def status(value: str) -> str:
    if value == "succeeded":
        return _paint(value, _GREEN)
    if value in _BAD:
        return _paint(value, _RED)
    return _paint(value, _AMBER)


def dim(text: str) -> str:
    return _paint(text, _DIM)


def err(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def duration(ms: int | None) -> str:
    if ms is None:
        return "-"
    seconds = ms / 1000
    if seconds < 1:
        return f"{ms}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest}s"


def when(value: str | None) -> str:
    """A timestamp as an age, because "4m ago" is the question being asked
    and an ISO string in UTC is never the answer anyone wanted."""
    moment = parse_time(value)
    if moment is None:
        return "-"
    delta = dt.datetime.now(dt.timezone.utc) - moment
    seconds = delta.total_seconds()
    future = seconds < 0
    seconds = abs(seconds)

    if seconds < 45:
        text = "just now" if not future else "in a moment"
        return text
    if seconds < 5400:
        amount, unit = round(seconds / 60), "m"
    elif seconds < 86400 * 2:
        amount, unit = round(seconds / 3600), "h"
    else:
        amount, unit = round(seconds / 86400), "d"
    return f"in {amount}{unit}" if future else f"{amount}{unit} ago"


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment


def table(headers: list[str], rows: list[list[str]]) -> None:
    """Two spaces between columns, header dimmed, nothing drawn.

    Box characters would make this wider and no clearer, and they break the
    moment somebody pastes a row into a chat window.
    """
    if not rows:
        return
    widths = [len(h) for h in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], _visible_length(cell))

    print(dim("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()))
    for row in rows:
        cells = []
        for index, cell in enumerate(row):
            pad = widths[index] - _visible_length(cell)
            cells.append(cell + " " * max(pad, 0))
        print("  ".join(cells).rstrip())


def _visible_length(text: str) -> int:
    """Width as printed, not as stored.

    A coloured status is nine characters longer than it looks, and padding to
    len() is what turns a table into a staircase.
    """
    out = 0
    in_escape = False
    for char in text:
        if in_escape:
            in_escape = char != "m"
            continue
        if char == "\033":
            in_escape = True
            continue
        out += 1
    return out
