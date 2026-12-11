from __future__ import annotations

import json

import pytest

from deadbeat import api, auth, cli, project


class FakeApi:
    """Records every call and answers from a scripted queue.

    No HTTP here on purpose: what these tests are pinning is the REQUEST
    BODIES this CLI builds, which is where the destructive mistakes live.
    """

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, path, *, token=None, body=None, params=None, timeout=30):
        self.calls.append({"method": method, "path": path, "body": body})
        if not self.responses:
            raise AssertionError(f"unexpected call: {method} {path}")
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def body_for(self, method, path_contains):
        for call in self.calls:
            if call["method"] == method and path_contains in call["path"]:
                return call["body"]
        raise AssertionError(f"no {method} containing {path_contains!r} in {self.calls}")


JOB = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "demo",
    "env_var_keys": ["API_KEY", "DATABASE_URL"],
    "timeout_seconds": 120,
    "cron_expression": None,
    "enabled": False,
    "next_run_at": None,
    "alert_on_failure": True,
    "total_runs": 3,
}


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setenv(auth.ENV_VAR, "dbt_test")


@pytest.fixture
def linked(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print('hi')\n")
    (tmp_path / project.FILENAME).write_text(
        json.dumps({"name": "demo", "entry": "main.py", "job_id": JOB["id"]})
    )
    monkeypatch.chdir(tmp_path)
    return tmp_path


def install(monkeypatch, responses):
    fake = FakeApi(responses)
    monkeypatch.setattr(api, "request", fake)
    return fake


# --------------------------------------------------------------------------


def test_deploy_never_sends_env_vars(monkeypatch, signed_in, linked):
    """The one that matters most.

    env_vars is a full replacement on this endpoint, and nothing can read a
    value back out. If a deploy ever sent a dict it had built from what it
    knew, it would silently delete every secret the job needs, and the
    person deploying a one-line fix would find out at 3am.
    """
    fake = install(monkeypatch, [JOB])
    assert cli.main(["deploy"]) == 0
    body = fake.body_for("PATCH", "/v1/jobs/")
    assert "env_vars" not in body
    assert body["script_content"] == "print('hi')\n"


def test_deploy_without_a_job_id_creates_and_records_it(monkeypatch, signed_in, tmp_path):
    (tmp_path / "main.py").write_text("print('new')\n")
    (tmp_path / project.FILENAME).write_text(json.dumps({"name": "fresh", "entry": "main.py"}))
    monkeypatch.chdir(tmp_path)

    fake = install(monkeypatch, [dict(JOB, id="22222222-2222-2222-2222-222222222222")])
    assert cli.main(["deploy"]) == 0
    assert fake.calls[0]["method"] == "POST"
    written = json.loads((tmp_path / project.FILENAME).read_text())
    assert written["job_id"] == "22222222-2222-2222-2222-222222222222"


def test_deploy_is_idempotent_once_linked(monkeypatch, signed_in, linked):
    """A second deploy must update the same job, never make another one.
    This is the entire reason the id is stored."""
    fake = install(monkeypatch, [JOB])
    cli.main(["deploy"])
    assert [c["method"] for c in fake.calls] == ["PATCH"]
    assert JOB["id"] in fake.calls[0]["path"]


def test_env_set_keeps_the_secrets_it_cannot_see(monkeypatch, signed_in, linked):
    """Every existing key goes back as null, which the API reads as "keep
    what is stored". That is what lets someone add one secret without having
    the other two to hand."""
    fake = install(monkeypatch, [JOB, JOB])
    assert cli.main(["env", "set", "NEW_KEY=value"]) == 0
    body = fake.body_for("PATCH", "/v1/jobs/")["env_vars"]
    assert body == {"API_KEY": None, "DATABASE_URL": None, "NEW_KEY": "value"}


def test_env_set_accepts_a_value_containing_equals(monkeypatch, signed_in, linked):
    fake = install(monkeypatch, [JOB, JOB])
    cli.main(["env", "set", "DSN=postgres://u:p@h/db?x=1"])
    assert fake.body_for("PATCH", "/v1/jobs/")["env_vars"]["DSN"] == "postgres://u:p@h/db?x=1"


def test_env_set_refuses_a_pair_with_no_equals(monkeypatch, signed_in, linked):
    install(monkeypatch, [])
    assert cli.main(["env", "set", "JUST_A_KEY"]) == 1


def test_env_rm_drops_only_the_named_key(monkeypatch, signed_in, linked):
    fake = install(monkeypatch, [JOB, JOB])
    assert cli.main(["env", "rm", "API_KEY"]) == 0
    assert fake.body_for("PATCH", "/v1/jobs/")["env_vars"] == {"DATABASE_URL": None}


def test_env_rm_refuses_a_key_that_is_not_set(monkeypatch, signed_in, linked):
    """Rather than sending a replacement that silently changes nothing and
    reporting success."""
    fake = install(monkeypatch, [JOB])
    assert cli.main(["env", "rm", "NOT_THERE"]) == 1
    assert not [c for c in fake.calls if c["method"] == "PATCH"]


# --------------------------------------------------------------------------


def test_run_exits_nonzero_when_the_run_fails(monkeypatch, signed_in, linked):
    """So `deadbeat run || ...` works, and so CI fails when the job does."""
    queued = {"id": "r1", "status": "queued"}
    failed = {"id": "r1", "status": "failed", "exit_code": 1, "duration_ms": 900,
              "stdout_tail": "", "stderr_tail": "boom"}
    install(monkeypatch, [queued, failed])
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run"]) == 1


def test_run_exits_zero_when_the_run_succeeds(monkeypatch, signed_in, linked):
    done = {"id": "r1", "status": "succeeded", "exit_code": 0, "duration_ms": 400,
            "stdout_tail": "hello", "stderr_tail": None}
    install(monkeypatch, [{"id": "r1", "status": "queued"}, done])
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run"]) == 0


def test_a_conflict_follows_the_run_already_going(monkeypatch, signed_in, linked):
    """409 means one is active. Refusing would be correct and useless: the
    thing the person wanted to watch is right there."""
    active = {"id": "r9", "status": "running"}
    done = {"id": "r9", "status": "succeeded", "exit_code": 0, "duration_ms": 10,
            "stdout_tail": "ok", "stderr_tail": None}
    install(monkeypatch, [api.ApiError(409, "already running"), [active], done])
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run"]) == 0


def test_no_token_tells_you_to_log_in(monkeypatch, linked, tmp_path):
    monkeypatch.delenv(auth.ENV_VAR, raising=False)
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "empty"))
    install(monkeypatch, [])
    assert cli.main(["run"]) == 1


def test_a_refused_token_is_reported_as_a_token_problem(monkeypatch, signed_in, linked, capsys):
    install(monkeypatch, [api.ApiError(401, "Invalid token")])
    assert cli.main(["ls"]) == 1
    assert "deadbeat login" in capsys.readouterr().err


def test_a_deleted_job_says_how_to_recover(monkeypatch, signed_in, linked, capsys):
    install(monkeypatch, [api.ApiError(404, "Not Found")])
    assert cli.main(["status"]) == 1
    assert "job_id" in capsys.readouterr().err


def test_schedule_off_preserves_the_expression(monkeypatch, signed_in, linked):
    """So turning it back on does not mean remembering what it used to be."""
    scheduled = dict(JOB, cron_expression="0 9 * * *", enabled=True)
    fake = install(monkeypatch, [scheduled, scheduled])
    assert cli.main(["schedule", "--off"]) == 0
    body = fake.body_for("PATCH", "/schedule")
    assert body == {"cron_expression": "0 9 * * *", "enabled": False, "alert_on_failure": True}


def test_schedule_set_carries_the_current_alert_setting(monkeypatch, signed_in, linked):
    """alert_on_failure is required by the API and is a full replacement. A
    hardcoded True would turn a user's deliberate False back on behind them."""
    quiet = dict(JOB, alert_on_failure=False)
    fake = install(monkeypatch, [quiet, dict(quiet, cron_expression="0 9 * * *", enabled=True)])
    assert cli.main(["schedule", "0 9 * * *"]) == 0
    assert fake.body_for("PATCH", "/schedule")["alert_on_failure"] is False


def test_setting_a_schedule_records_it_in_the_project_file(monkeypatch, signed_in, linked):
    fake = install(monkeypatch, [JOB, dict(JOB, cron_expression="*/5 * * * *", enabled=True)])
    cli.main(["schedule", "*/5 * * * *"])
    written = json.loads((linked / project.FILENAME).read_text())
    assert written["schedule"] == "*/5 * * * *"


def test_network_failure_is_a_message_not_a_traceback(monkeypatch, signed_in, linked, capsys):
    install(monkeypatch, [api.NetworkError("could not reach the api")])
    assert cli.main(["ls"]) == 1
    assert "could not reach" in capsys.readouterr().err
