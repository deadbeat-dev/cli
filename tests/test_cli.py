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


def test_deploy_says_so_when_the_job_still_installs_undeclared_requirements(
    monkeypatch, signed_in, linked, capsys
):
    """A null requirements_txt means "leave unchanged" on this endpoint, so
    deleting requirements.txt cannot clear what is stored. Saying nothing
    would leave the old packages installing invisibly."""
    install(monkeypatch, [dict(JOB, requirements_txt="requests==2.32.0\n")])
    assert cli.main(["deploy"]) == 0
    out = capsys.readouterr().out
    assert "still installs" in out
    assert "requests==2.32.0" in out


def test_deploy_is_quiet_when_the_project_declares_its_requirements(
    monkeypatch, signed_in, linked, capsys
):
    (linked / "requirements.txt").write_text("requests\n")
    config = json.loads((linked / project.FILENAME).read_text())
    config["requirements"] = "requirements.txt"
    (linked / project.FILENAME).write_text(json.dumps(config))

    fake = install(monkeypatch, [dict(JOB, requirements_txt="requests\n")])
    assert cli.main(["deploy"]) == 0
    assert "still installs" not in capsys.readouterr().out
    assert fake.body_for("PATCH", "/v1/jobs/")["requirements_txt"] == "requests\n"


def test_deploy_is_quiet_when_the_job_has_no_requirements_either(
    monkeypatch, signed_in, linked, capsys
):
    install(monkeypatch, [dict(JOB, requirements_txt=None)])
    assert cli.main(["deploy"]) == 0
    assert "still installs" not in capsys.readouterr().out


# --------------------------------------------------------------------------
# the bug that made the first command a new user runs impossible


def test_deploy_sends_a_requirements_file_that_appeared_after_init(
    monkeypatch, signed_in, linked
):
    """The ordinary order of work: init, write a script, then add the
    dependency it needs. deadbeat.json never mentions requirements.txt,
    because it did not exist when init ran.

    Before this, deploy sent requirements_txt: None, the server refused the
    script for importing a package it was not told about, and creating the
    file changed nothing on the next attempt. Any script importing requests
    could not be deployed, forever.
    """
    (linked / "main.py").write_text("import requests\nprint(requests)\n")
    (linked / "requirements.txt").write_text("requests==2.32.0\n")
    config = json.loads((linked / project.FILENAME).read_text())
    assert "requirements" not in config  # the whole point

    fake = install(monkeypatch, [JOB])
    assert cli.main(["deploy"]) == 0
    assert fake.body_for("PATCH", "/v1/jobs/")["requirements_txt"] == "requests==2.32.0\n"


def test_deploy_sends_none_when_there_is_genuinely_no_requirements_file(
    monkeypatch, signed_in, linked
):
    fake = install(monkeypatch, [JOB])
    assert cli.main(["deploy"]) == 0
    assert fake.body_for("PATCH", "/v1/jobs/")["requirements_txt"] is None


def test_init_does_not_record_requirements_even_when_one_exists(monkeypatch, tmp_path):
    """Recording it is what created the trap: the key was written only if the
    file happened to exist at init time. Disk decides at deploy instead."""
    (tmp_path / "requirements.txt").write_text("requests\n")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    assert "requirements" not in json.loads((tmp_path / project.FILENAME).read_text())


# --------------------------------------------------------------------------
# exit codes, which the readme promises CI can trust


def test_the_watch_giving_up_does_not_report_success(monkeypatch, signed_in, linked):
    """A hung run that passes CI silently is worse than a failing one."""
    running = {"id": "r1", "status": "running", "timeout_seconds": None}
    install(monkeypatch, [{"id": "r1", "status": "queued"}] + [running] * 40)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run", "--wait", "0"]) == cli.EXIT_WAIT_EXPIRED
    assert cli.EXIT_WAIT_EXPIRED != 0


def test_the_watch_does_not_give_up_on_a_run_inside_its_own_cap(monkeypatch, signed_in, linked):
    """The cap is stamped on the run at claim time, so once it is known the
    deadline follows it rather than the client's patience."""
    claimed = {"id": "r1", "status": "running", "timeout_seconds": 300}
    done = {"id": "r1", "status": "succeeded", "exit_code": 0, "duration_ms": 10,
            "stdout_tail": "ok", "stderr_tail": None}
    install(monkeypatch, [{"id": "r1", "status": "queued"}, claimed, claimed, done])
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run", "--wait", "0"]) == 0


def test_logs_follow_on_an_already_finished_failure_exits_nonzero(
    monkeypatch, signed_in, linked
):
    """Reading a finished failure and exiting 0 makes `logs -f || ...`
    quietly useless, which is the one promise CI depends on."""
    failed = {"id": "r1", "status": "failed", "exit_code": 1, "duration_ms": 50,
              "stdout_tail": "", "stderr_tail": "boom", "requested_at": None}
    install(monkeypatch, [[failed], failed])
    assert cli.main(["logs", "-f"]) == cli.EXIT_REFUSED


def test_logs_without_follow_is_a_read_and_exits_zero(monkeypatch, signed_in, linked):
    failed = {"id": "r1", "status": "failed", "exit_code": 1, "duration_ms": 50,
              "stdout_tail": "", "stderr_tail": "boom", "requested_at": None}
    install(monkeypatch, [[failed], failed])
    assert cli.main(["logs"]) == 0


def test_a_transient_server_error_mid_watch_does_not_fail_a_healthy_run(
    monkeypatch, signed_in, linked
):
    """One 502 while the api restarts must not turn a succeeding run into a
    failed command, which in CI is a false job failure."""
    done = {"id": "r1", "status": "succeeded", "exit_code": 0, "duration_ms": 10,
            "stdout_tail": "ok", "stderr_tail": None}
    install(
        monkeypatch,
        [
            {"id": "r1", "status": "queued"},
            api.ApiError(502, "Bad Gateway"),
            api.NetworkError("connection reset"),
            done,
        ],
    )
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run"]) == 0


def test_a_permanent_error_mid_watch_is_not_retried(monkeypatch, signed_in, linked):
    """A 4xx is an answer, not a hiccup. Retrying it would spin."""
    fake = install(
        monkeypatch, [{"id": "r1", "status": "queued"}, api.ApiError(404, "Not Found")]
    )
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    assert cli.main(["run"]) == cli.EXIT_REFUSED
    assert len(fake.calls) == 2


def test_transient_errors_do_eventually_give_up(monkeypatch, signed_in, linked):
    install(monkeypatch, [{"id": "r1", "status": "queued"}] + [api.ApiError(503, "nope")] * 200)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    clock = iter([0.0] + [float(n) for n in range(0, 4000, 7)])
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(clock))
    assert cli.main(["run"]) == cli.EXIT_REFUSED


# --------------------------------------------------------------------------
# the env var boundary, where the two dict values mean opposite things


def test_env_set_on_a_job_with_no_existing_keys_sends_no_nulls(
    monkeypatch, signed_in, linked
):
    bare = dict(JOB, env_var_keys=[])
    fake = install(monkeypatch, [bare, dict(bare, env_var_keys=["A"])])
    assert cli.main(["env", "set", "A=1"]) == 0
    assert fake.body_for("PATCH", "/v1/jobs/")["env_vars"] == {"A": "1"}


def test_env_rm_of_every_key_sends_an_empty_dict_and_never_none(
    monkeypatch, signed_in, linked
):
    """{} means "clear them all" and None means "leave them alone". Sending
    the wrong one of those is the difference between doing what was asked and
    silently doing nothing."""
    fake = install(monkeypatch, [JOB, JOB])
    assert cli.main(["env", "rm", "API_KEY", "DATABASE_URL"]) == 0
    body = fake.body_for("PATCH", "/v1/jobs/")
    assert body["env_vars"] == {}
    assert body["env_vars"] is not None


def test_env_set_with_the_same_key_twice_keeps_the_last(monkeypatch, signed_in, linked):
    fake = install(monkeypatch, [JOB, JOB])
    assert cli.main(["env", "set", "A=1", "A=2"]) == 0
    assert fake.body_for("PATCH", "/v1/jobs/")["env_vars"]["A"] == "2"


def test_env_set_reports_the_keys_that_survived(monkeypatch, signed_in, linked, capsys):
    """A read then a write cannot be made atomic from here, so a key added
    elsewhere in between is lost. Printing what came back is what makes that
    visible immediately rather than at 3am."""
    after = dict(JOB, env_var_keys=["API_KEY", "DATABASE_URL", "NEW"])
    install(monkeypatch, [JOB, after])
    cli.main(["env", "set", "NEW=1"])
    out = capsys.readouterr().out
    assert "this job now has" in out
    assert "DATABASE_URL" in out


# --------------------------------------------------------------------------
# saying true things


def test_a_paused_schedule_is_not_reported_as_unscheduled(monkeypatch, signed_in, linked, capsys):
    """Telling whoever paused it that it does not exist."""
    paused = dict(JOB, cron_expression="0 9 * * *", enabled=False)
    install(monkeypatch, [paused])
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "paused" in out
    assert "not scheduled" not in out


def test_a_conflict_whose_run_has_finished_does_not_claim_one_is_going(
    monkeypatch, signed_in, linked, capsys
):
    done = {"id": "r1", "status": "succeeded"}
    install(monkeypatch, [api.ApiError(409, "conflict"), [done]])
    assert cli.main(["run"]) == cli.EXIT_REFUSED
    assert "has since finished" in capsys.readouterr().err


def test_logout_does_not_imply_the_token_was_revoked(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DEADBEAT_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv(auth.ENV_VAR, raising=False)
    auth.save_token("dbt_x")
    assert cli.main(["logout"]) == 0
    assert "revoke" in capsys.readouterr().out


# --------------------------------------------------------------------------
# no tracebacks


def test_rm_with_nothing_to_read_from_is_a_message(monkeypatch, signed_in, linked, capsys):
    install(monkeypatch, [JOB])
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(EOFError()))
    assert cli.main(["rm"]) == cli.EXIT_REFUSED
    assert "--yes" in capsys.readouterr().err


def test_an_unwritable_project_file_still_tells_you_the_job_id(
    monkeypatch, signed_in, tmp_path, capsys
):
    """The job exists on the server by then. Losing the id means the next
    deploy makes a duplicate."""
    (tmp_path / "main.py").write_text("print(1)\n")
    (tmp_path / project.FILENAME).write_text(json.dumps({"name": "fresh", "entry": "main.py"}))
    monkeypatch.chdir(tmp_path)
    install(monkeypatch, [dict(JOB, id="33333333-3333-3333-3333-333333333333")])
    monkeypatch.setattr(
        project, "save", lambda *_: (_ for _ in ()).throw(OSError("read-only file system"))
    )
    assert cli.main(["deploy"]) == cli.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "33333333-3333-3333-3333-333333333333" in captured.out
    assert "by hand" in captured.err


def test_a_bad_api_url_is_a_message_not_a_traceback(monkeypatch, linked, capsys):
    monkeypatch.setenv("DEADBEAT_API_URL", "http://evil.example.com")
    monkeypatch.setenv(auth.ENV_VAR, "dbt_x")
    assert cli.main(["ls"]) == cli.EXIT_REFUSED
    assert "DEADBEAT_API_URL" in capsys.readouterr().err
