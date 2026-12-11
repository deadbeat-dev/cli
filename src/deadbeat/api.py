"""The HTTP layer: one function that makes a request, and the errors it maps.

Deliberately not a class with a session. Every command here makes one or two
requests and exits, so connection reuse buys nothing and a client object
would only be somewhere to hide state.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from deadbeat import __version__

DEFAULT_BASE_URL = "https://api.deadbeat.dev"

# Long enough for a cold start on the API, short enough that a hung network
# does not look like a hung CLI. Run polling passes its own value.
DEFAULT_TIMEOUT_SECONDS = 30


def base_url() -> str:
    """Where to send requests. Overridable so the CLI can be pointed at a
    local backend during development without a rebuild."""
    return os.environ.get("DEADBEAT_API_URL", DEFAULT_BASE_URL).rstrip("/")


class ApiError(Exception):
    """A request that reached the server and came back refused.

    Carries the status so callers can say something specific about the few
    codes that mean something particular (409 means a run is already going,
    404 means the job is gone), and falls back to the server's own message
    for everything else. The server's 422 bodies already name the field and
    the bound, so repeating that logic here would only let the two drift.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class NetworkError(Exception):
    """The request never got an answer: DNS, TLS, refused connection, timeout."""


def request(
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    url = base_url() + path
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)

    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")

    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    # Generic by design. A user agent is a header sent to a server on every
    # call, so it carries the tool and its version and nothing about whoever
    # is running it.
    req.add_header("User-Agent", f"deadbeat-cli/{__version__}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            if response.status == 204 or not raw:
                return None
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, _message_from(exc)) from None
    except urllib.error.URLError as exc:
        raise NetworkError(f"could not reach {base_url()}: {exc.reason}") from None
    except TimeoutError:
        raise NetworkError(f"{base_url()} did not answer in {timeout:g}s") from None


def _message_from(exc: urllib.error.HTTPError) -> str:
    """Pull the server's own sentence out of an error body.

    FastAPI returns {"detail": ...} where detail is a string for a raised
    HTTPException and a list of per-field objects for a validation failure.
    Both are handled because the second one is what a bad script size or a
    bad cron expression produces, and that is exactly when the detail is
    worth reading.
    """
    try:
        payload = json.loads(exc.read())
    except Exception:
        return f"HTTP {exc.code}"

    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        parts = []
        for item in detail:
            if not isinstance(item, dict):
                continue
            where = ".".join(str(p) for p in item.get("loc", []) if p != "body")
            msg = item.get("msg", "invalid")
            parts.append(f"{where}: {msg}" if where else str(msg))
        if parts:
            return "; ".join(parts)
    return f"HTTP {exc.code}"
