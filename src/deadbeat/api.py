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

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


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
    """The request never got an answer, or got an answer that was not ours:
    DNS, TLS, refused connection, timeout, a captive portal's HTML."""


class ConfigError(Exception):
    """The CLI was pointed somewhere it refuses to send a credential."""


def base_url() -> str:
    """Where to send requests, and a refusal rather than a default if that
    place is not safe to send a bearer token to.

    DEADBEAT_API_URL exists so the CLI can be pointed at a local backend
    during development. Unvalidated it is a credential redirect: anything
    that can set an environment variable, which includes a .envrc, a
    Makefile, a compose file or a CI config in a repository you cloned, could
    send your token to a host of its choosing in cleartext. So plain http is
    allowed only for loopback, where there is no network to read it off.
    """
    raw = os.environ.get("DEADBEAT_API_URL")
    if not raw:
        return DEFAULT_BASE_URL

    url = raw.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "https":
        return url
    if parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS:
        return url
    raise ConfigError(
        f"DEADBEAT_API_URL is set to {raw!r}, which this will not send a token to. "
        "it must be https, or http on localhost"
    )


def seg(value: str) -> str:
    """Escape a value going into a URL path.

    Job ids come out of deadbeat.json and run ids come off the command line,
    so neither is ours. Unescaped, `--run ../jobs/abc` reaches a different
    endpoint than the one the command names.
    """
    return urllib.parse.quote(str(value), safe="")


class _NoCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that changes host.

    urllib copies request headers onto the redirected request, Authorization
    included, so a 302 to another origin hands over the bearer token.
    requests and httpx strip credentials on a host change; urllib does not,
    and this is the price of having no dependencies. Same-host redirects are
    still followed, since those are ordinary.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_host = urllib.parse.urlsplit(req.full_url).netloc
        new_host = urllib.parse.urlsplit(newurl).netloc
        if old_host != new_host:
            raise NetworkError(
                f"{old_host} tried to redirect to {new_host}. "
                "not following that with a token attached"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_NoCrossHostRedirect)


def request(
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    root = base_url()
    url = root + path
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
        with _opener.open(req, timeout=timeout) as response:
            raw = response.read()
            if response.status == 204 or not raw:
                return None
            try:
                return json.loads(raw)
            except ValueError:
                # A 200 carrying something that is not ours. A captive portal
                # and a CDN interstitial both do exactly this, and a raw
                # JSONDecodeError traceback tells nobody what happened.
                raise NetworkError(
                    f"{root} answered with something that is not json. "
                    "if you are behind a proxy or a captive portal, that is the "
                    "likely reason"
                ) from None
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, _message_from(exc)) from None
    except urllib.error.URLError as exc:
        # A NetworkError raised inside the redirect handler surfaces wrapped
        # in a URLError, so it has to be unwrapped rather than relabelled.
        if isinstance(exc.reason, NetworkError):
            raise exc.reason from None
        raise NetworkError(f"could not reach {root}: {exc.reason}") from None
    except TimeoutError:
        raise NetworkError(f"{root} did not answer in {timeout:g}s") from None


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
