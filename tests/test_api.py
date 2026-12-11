from __future__ import annotations

import io
import json
import urllib.error

from deadbeat import api


def http_error(code, payload):
    body = json.dumps(payload).encode() if payload is not None else b"not json"
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(body))


def test_a_raised_server_message_is_shown_verbatim():
    """The API's own sentences are good. Re-deriving them here would only let
    the two drift."""
    assert api._message_from(http_error(409, {"detail": "A run is already active"})) == (
        "A run is already active"
    )


def test_a_validation_failure_names_the_field_and_the_bound():
    """This is the shape a script over the size cap or a bad cron produces,
    which is exactly when the detail is the useful part."""
    message = api._message_from(
        http_error(
            422,
            {
                "detail": [
                    {"loc": ["body", "cron_expression"], "msg": "invalid cron expression"},
                    {"loc": ["body", "timeout_seconds"], "msg": "must be between 1 and 800"},
                ]
            },
        )
    )
    assert "cron_expression: invalid cron expression" in message
    assert "timeout_seconds: must be between 1 and 800" in message


def test_a_body_that_is_not_json_still_produces_a_message():
    assert api._message_from(http_error(502, None)) == "HTTP 502"


def test_base_url_is_overridable_for_local_development(monkeypatch):
    monkeypatch.setenv("DEADBEAT_API_URL", "http://localhost:8000/")
    assert api.base_url() == "http://localhost:8000"
    monkeypatch.delenv("DEADBEAT_API_URL")
    assert api.base_url() == api.DEFAULT_BASE_URL
