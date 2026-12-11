"""Tests that go over a real socket.

Everything else in this suite fakes the api layer, which cannot see how
urllib itself behaves. These can: the redirect test below is the only thing
that would have caught urllib forwarding a bearer token to another host.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from deadbeat import api

RECORDED: list[dict] = []
MODE = {"value": "ok"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        RECORDED.append({"path": self.path, "headers": dict(self.headers)})
        mode = MODE["value"]
        if mode == "redirect_other_host":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/moved")
            self.end_headers()
        elif mode == "redirect_same_host":
            if self.path != "/moved":
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{self.server.server_port}/moved"
                )
                self.end_headers()
            else:
                self._json({"arrived": True})
        elif mode == "html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>captive portal</html>")
        else:
            self._json({"ok": True})

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture
def server(monkeypatch):
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    RECORDED.clear()
    MODE["value"] = "ok"
    monkeypatch.setenv("DEADBEAT_API_URL", f"http://127.0.0.1:{httpd.server_port}")
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def test_the_token_is_not_forwarded_to_another_host(server):
    """urllib copies request headers onto a redirect, Authorization included,
    so a 302 to another origin hands over the credential. requests and httpx
    strip it; urllib does not. This is the whole reason for the custom
    opener."""
    MODE["value"] = "redirect_other_host"
    with pytest.raises(api.NetworkError) as caught:
        api.request("GET", "/v1/jobs", token="dbt_SUPERSECRET")
    assert "redirect" in str(caught.value)

    # And prove it by what reached the wire: exactly one request, to us.
    assert len(RECORDED) == 1
    assert RECORDED[0]["path"] == "/v1/jobs"


def test_an_ordinary_same_host_redirect_is_still_followed(server):
    MODE["value"] = "redirect_same_host"
    assert api.request("GET", "/v1/jobs", token="dbt_x") == {"arrived": True}


def test_the_user_agent_carries_the_tool_and_nothing_else(server):
    """It is sent to a server on every call. The project rule is that nothing
    about the person running it goes in a header."""
    api.request("GET", "/v1/jobs", token="dbt_x")
    agent = RECORDED[0]["headers"]["User-Agent"]
    assert agent.startswith("deadbeat-cli/")
    for leak in ("Python", "urllib", "Linux", "Darwin", "Windows"):
        assert leak not in agent


def test_a_200_that_is_not_json_is_a_message_not_a_traceback(server):
    """A captive portal and a CDN interstitial both answer 200 with HTML."""
    MODE["value"] = "html"
    with pytest.raises(api.NetworkError) as caught:
        api.request("GET", "/v1/jobs", token="dbt_x")
    assert "not json" in str(caught.value)


def test_a_run_id_from_the_command_line_cannot_change_the_endpoint(server):
    """Unescaped, `--run ../jobs/abc` reaches a different route than the one
    the command names."""
    api.request("GET", f"/v1/runs/{api.seg('../jobs/abc')}", token="dbt_x")
    assert RECORDED[0]["path"] == "/v1/runs/..%2Fjobs%2Fabc"


# --------------------------------------------------------------------------
# where the CLI is willing to send a credential


def test_plain_http_to_a_remote_host_is_refused(monkeypatch):
    """Anything that can set an environment variable, which includes a .envrc
    or a compose file in a repository you cloned, could otherwise send the
    token to a host of its choosing in cleartext."""
    monkeypatch.setenv("DEADBEAT_API_URL", "http://evil.example.com")
    with pytest.raises(api.ConfigError):
        api.base_url()


def test_https_to_any_host_is_allowed(monkeypatch):
    monkeypatch.setenv("DEADBEAT_API_URL", "https://api.staging.example.com/")
    assert api.base_url() == "https://api.staging.example.com"


def test_plain_http_to_loopback_is_allowed_for_local_development(monkeypatch):
    for url in ("http://localhost:8000", "http://127.0.0.1:8000"):
        monkeypatch.setenv("DEADBEAT_API_URL", url)
        assert api.base_url() == url


def test_a_nonsense_scheme_is_refused(monkeypatch):
    for url in ("file:///etc/passwd", "ftp://example.com", "evil.example.com"):
        monkeypatch.setenv("DEADBEAT_API_URL", url)
        with pytest.raises(api.ConfigError):
            api.base_url()
