from __future__ import annotations

import json
import stat

from deadbeat import auth


def test_stored_token_is_not_readable_by_anyone_else(tmp_path, monkeypatch):
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv(auth.ENV_VAR, raising=False)
    path = auth.save_token("dbt_secret")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert json.loads(path.read_text())["token"] == "dbt_secret"


def test_the_environment_wins_over_the_stored_file(tmp_path, monkeypatch):
    """So a CI runner uses its own secret and can never pick up a token that
    happens to be sitting in the image's home directory."""
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv(auth.ENV_VAR, raising=False)
    auth.save_token("dbt_from_file")
    monkeypatch.setenv(auth.ENV_VAR, "dbt_from_env")
    assert auth.load_token() == "dbt_from_env"


def test_a_blank_environment_variable_does_not_mask_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "cfg"))
    auth.save_token("dbt_from_file")
    monkeypatch.setenv(auth.ENV_VAR, "   ")
    assert auth.load_token() == "dbt_from_file"


def test_no_token_anywhere_is_none_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "nothing-here"))
    monkeypatch.delenv(auth.ENV_VAR, raising=False)
    assert auth.load_token() is None


def test_shape_check_rejects_what_people_actually_paste_by_mistake():
    assert auth.looks_like_token("dbt_abc")
    assert not auth.looks_like_token("")
    assert not auth.looks_like_token("   ")
    assert not auth.looks_like_token("dbt_")
    assert not auth.looks_like_token("ghp_somethingelse")
