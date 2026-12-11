"""Argument parsing and the commands.

Every command returns an exit code and prints its own output. Errors from
the API and from the project file are caught in one place, in main, so no
command has to decide how a failure is phrased.
"""

from __future__ import annotations

import argparse
import getpass
import sys
import time
from pathlib import Path
from typing import Any

from deadbeat import __version__, api, auth, output, project

# Matches the dashboard, which polls a running job's detail page every 2000ms
# (src/app/JobDetail.jsx). Following the surface that already decided beats
# picking a second number for the same question.
POLL_SECONDS = 2.0

# How long `run` and `logs -f` wait before handing back control. This is
# patience, not a platform bound: a run can legally take longer than this
# (its own cap can reach several minutes, and that is before any time spent
# waiting for a build slot). Hitting it does not stop the run, and the
# deadline is extended below to cover a run's own stamped cap so the default
# never abandons one that is still inside its limit.
DEFAULT_WAIT_SECONDS = 900

# A 5xx or a dropped connection in the middle of a watch is almost always the
# API restarting, so the thing to outlast is a deploy window rather than one
# request. Only transient classes are retried: a 4xx is an answer, not a
# hiccup.
TRANSIENT_TOLERANCE_SECONDS = 60

EXIT_OK = 0
EXIT_REFUSED = 1
# What `timeout(1)` uses, so a script can tell "I stopped waiting" apart from
# "the run failed" without parsing output.
EXIT_WAIT_EXPIRED = 124
EXIT_INTERRUPTED = 130


class Stop(Exception):
    """A clean refusal: a message for the user and exit 1, no traceback."""


_GONE = (
    "that job does not exist any more. remove job_id from "
    f"{project.FILENAME} and deploy again to make a new one"
)


# --------------------------------------------------------------------------
# helpers


def _token_or_exit() -> str:
    token = auth.load_token()
    if not token:
        raise Stop("not signed in. run `deadbeat login`")
    return token


def _project_job() -> tuple[Path, dict[str, Any], str]:
    path, data = project.load()
    identifier = project.job_id(data)
    if not identifier:
        raise Stop(f"{path} has no job_id yet. run `deadbeat deploy` to create the job")
    return path, data, identifier


def _get_job(token: str, identifier: str) -> dict[str, Any]:
    try:
        return api.request("GET", f"/v1/jobs/{api.seg(identifier)}", token=token)
    except api.ApiError as exc:
        if exc.status == 404:
            raise Stop(_GONE) from None
        raise


# --------------------------------------------------------------------------
# auth


def cmd_login(_: argparse.Namespace) -> int:
    print("mint a token at https://www.deadbeat.dev/settings and paste it here.")
    # getpass so the token does not land in the terminal scrollback or in a
    # screen share. There is deliberately no --token flag: that would put a
    # credential in argv, where `ps` and the shell history can both read it.
    # Set DEADBEAT_TOKEN instead for anything non-interactive.
    try:
        token = getpass.getpass("token: ")
    except EOFError:
        raise Stop(
            "nothing to read from. set DEADBEAT_TOKEN instead when there is no terminal"
        ) from None

    token = token.strip()
    if not auth.looks_like_token(token):
        raise Stop(
            f"that does not look like a deadbeat token (they start with {auth.TOKEN_PREFIX})"
        )

    # Spend one request proving it works. Storing a token that turns out to be
    # dead just moves the error to the next command, where it is harder to
    # connect to what the person did.
    try:
        me = api.request("GET", "/auth/me", token=token)
    except api.ApiError as exc:
        if exc.status == 401:
            raise Stop("that token was refused. mint a fresh one and try again") from None
        raise

    path = auth.save_token(token)
    print(f"signed in as {me.get('email', 'unknown')}")
    print(output.dim(f"token stored in {path}"))
    return EXIT_OK


def cmd_logout(_: argparse.Namespace) -> int:
    if auth.clear_token():
        # Said explicitly, because "signed out" on its own reads as
        # revocation and this only forgets the local copy.
        print("forgot the stored token")
        print(output.dim("it still works. revoke it in your dashboard settings"))
    else:
        print("no stored token")
    return EXIT_OK


def cmd_whoami(_: argparse.Namespace) -> int:
    token = _token_or_exit()
    me = api.request("GET", "/auth/me", token=token)
    print(me.get("email", "unknown"))
    return EXIT_OK


# --------------------------------------------------------------------------
# project


def cmd_init(args: argparse.Namespace) -> int:
    path = Path.cwd() / project.FILENAME
    if path.exists() and not args.force:
        raise Stop(f"{path} already exists. pass --force to overwrite it")

    entry = args.entry or project.DEFAULT_ENTRY
    data: dict[str, Any] = {"name": args.name or Path.cwd().name, "entry": entry}
    if args.schedule:
        data["schedule"] = args.schedule
    # requirements.txt is deliberately NOT recorded here. Deploy reads it from
    # disk, so a dependency added after init is picked up without anyone
    # remembering to edit this file.

    project.save(path, data)
    print(f"wrote {path}")
    if not (Path.cwd() / entry).is_file():
        print(output.dim(f"next: create {entry}, then run `deadbeat deploy`"))
    else:
        print(output.dim("next: run `deadbeat deploy`"))
    return EXIT_OK


def cmd_deploy(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    path, data = project.load()
    script, requirements = project.read_entry(path, data)
    name = data.get("name") or path.parent.name

    body: dict[str, Any] = {
        "name": name,
        "script_content": script,
        "requirements_txt": requirements,
    }
    if data.get("timeout_seconds") is not None:
        body["timeout_seconds"] = data["timeout_seconds"]

    identifier = project.job_id(data)
    if identifier:
        # env_vars is deliberately absent. On this endpoint None means "leave
        # unchanged", so a deploy can never wipe the secrets a job needs just
        # because the person deploying does not have them to hand.
        try:
            job = api.request(
                "PATCH", f"/v1/jobs/{api.seg(identifier)}", token=token, body=body
            )
        except api.ApiError as exc:
            if exc.status == 404:
                raise Stop(_GONE) from None
            raise
        print(f"updated {name}")
        _warn_about_stale_requirements(requirements, job)
    else:
        job = api.request("POST", "/v1/jobs", token=token, body=body)
        identifier = job["id"]
        print(f"created {name}")
        # Printed BEFORE the write, so a read-only checkout or a full disk
        # leaves the id on screen rather than leaving a job on the server with
        # nothing pointing at it and the next deploy making a duplicate.
        print(output.dim(f"job id {identifier}"))
        data["job_id"] = identifier
        try:
            project.save(path, data)
        except OSError as exc:
            raise Stop(
                f"the job was created but {path} could not be written ({exc}). "
                f'add "job_id": "{identifier}" to it by hand, or the next deploy '
                "will make a second job"
            ) from None

    wanted = data.get("schedule")
    if wanted and wanted != job.get("cron_expression"):
        job = api.request(
            "PATCH",
            f"/v1/jobs/{api.seg(identifier)}/schedule",
            token=token,
            body={
                "cron_expression": wanted,
                "enabled": True,
                "alert_on_failure": job.get("alert_on_failure", True),
            },
        )
        print(f"scheduled {wanted}")

    _print_job_line(job)
    if args.run:
        return _trigger_and_maybe_watch(token, identifier, watch=True, patience=args.wait)
    return EXIT_OK


def _warn_about_stale_requirements(sent: str | None, job: dict[str, Any]) -> None:
    """Say so when the job installs requirements this directory does not have.

    On an update a null requirements_txt means "leave unchanged", so there is
    no way from here to set it back to nothing. Deleting requirements.txt and
    deploying would otherwise keep installing the old packages with no sign of
    it. Read from the PATCH response rather than a second fetch: JobOut
    already carries the field.
    """
    if sent is not None:
        return
    stored = (job.get("requirements_txt") or "").strip()
    if not stored:
        return
    print(
        output.dim(
            f"note: the job still installs {stored.splitlines()[0]} and more. "
            "there is no requirements.txt here, and an update cannot clear one. "
            "add an empty requirements.txt to drop them"
        )
    )


def _print_job_line(job: dict[str, Any]) -> None:
    cron = job.get("cron_expression")
    if cron and job.get("enabled"):
        print(output.dim(f"{cron}, next run {output.when(job.get('next_run_at'))}"))
    elif cron:
        # A paused job has a schedule. Calling it unscheduled tells whoever
        # paused it that the thing they paused does not exist.
        print(output.dim(f"{cron}, paused. `deadbeat schedule {cron}` turns it back on"))
    else:
        print(output.dim("not scheduled. runs when you ask it to"))


# --------------------------------------------------------------------------
# listing


def cmd_ls(_: argparse.Namespace) -> int:
    token = _token_or_exit()
    jobs = api.request("GET", "/v1/jobs", token=token)
    if not jobs:
        print("no jobs yet. run `deadbeat init` in a directory with a script")
        return EXIT_OK

    rows = []
    for job in jobs:
        schedule = job.get("cron_expression") or "-"
        if job.get("cron_expression") and not job.get("enabled"):
            schedule += " (paused)"
        last = job.get("last_run_status")
        rows.append(
            [
                job.get("name", "-"),
                output.status(last) if last else "-",
                output.when(job.get("last_run_at")),
                schedule,
            ]
        )
    output.table(["name", "last run", "when", "schedule"], rows)
    return EXIT_OK


def cmd_status(_: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()
    job = _get_job(token, identifier)

    print(job.get("name", "-"))
    _print_job_line(job)
    keys = job.get("env_var_keys") or []
    print(
        output.dim(
            f"timeout {job.get('timeout_seconds')}s, "
            f"{len(keys)} env var{'' if len(keys) == 1 else 's'}, "
            f"{job.get('total_runs', 0)} runs"
        )
    )
    if job.get("failure_alerts_suspended"):
        print(
            output.dim(
                "failure emails are paused for this job after repeated failures. "
                "they resume after a successful run"
            )
        )
    return EXIT_OK


def cmd_runs(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()
    # The API returns the most recent 100 and takes no limit, so -n trims what
    # is shown rather than what is fetched.
    runs = api.request("GET", f"/v1/jobs/{api.seg(identifier)}/runs", token=token) or []
    if not runs:
        print("no runs yet")
        return EXIT_OK

    rows = []
    for run in runs[: args.limit]:
        rows.append(
            [
                output.status(run["status"]),
                output.when(run.get("requested_at")),
                output.duration(run.get("duration_ms")),
                run.get("trigger_source", "-"),
                str(run["id"])[:8],
            ]
        )
    output.table(["status", "when", "took", "trigger", "id"], rows)
    return EXIT_OK


# --------------------------------------------------------------------------
# running


def cmd_run(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()
    return _trigger_and_maybe_watch(
        token, identifier, watch=not args.no_watch, patience=args.wait
    )


def _trigger_and_maybe_watch(
    token: str, identifier: str, *, watch: bool, patience: float
) -> int:
    try:
        run = api.request("POST", f"/v1/jobs/{api.seg(identifier)}/run", token=token)
    except api.ApiError as exc:
        if exc.status == 409:
            # One run at a time per job is enforced by the server. Watching the
            # run that is already going is what the person wanted anyway, and
            # it is strictly more useful than refusing.
            run = _active_run(token, identifier)
            if run is None:
                # The conflict was real when the server answered and is not any
                # more, so saying "a run is already going" would be the one
                # statement that is certainly false by now.
                raise Stop(
                    "a run was already going a moment ago and has since finished. "
                    "run it again, or `deadbeat logs` for that one"
                ) from None
            print("a run is already going, following it")
        elif exc.status == 404:
            raise Stop(_GONE) from None
        elif exc.status == 429:
            raise Stop(f"too many runs for now: {exc.message}") from None
        else:
            raise
    else:
        print(f"run {str(run['id'])[:8]} {output.status(run['status'])}")

    if not watch:
        return EXIT_OK
    return _watch(token, run["id"], patience)


def _active_run(token: str, identifier: str) -> dict[str, Any] | None:
    runs = api.request("GET", f"/v1/jobs/{api.seg(identifier)}/runs", token=token) or []
    for run in runs:
        if run["status"] not in output.TERMINAL:
            return run
    return None


def _watch(token: str, run_id: str, patience: float) -> int:
    started = time.monotonic()
    deadline = started + patience
    last_status = None
    first_transient: float | None = None

    while True:
        try:
            run = api.request(
                "GET", f"/v1/runs/{api.seg(run_id)}", token=token, timeout=POLL_SECONDS * 5
            )
            first_transient = None
        except (api.NetworkError, api.ApiError) as exc:
            # A 4xx is an answer and is handled by the caller; anything else is
            # the API being briefly unavailable, which must not turn a healthy
            # run into a failed command.
            if isinstance(exc, api.ApiError) and exc.status < 500:
                raise
            now = time.monotonic()
            if first_transient is None:
                first_transient = now
                print(output.dim("  lost contact, still waiting..."))
            if now - first_transient > TRANSIENT_TOLERANCE_SECONDS:
                raise
            time.sleep(POLL_SECONDS)
            continue

        if run["status"] != last_status:
            last_status = run["status"]
            if last_status not in output.TERMINAL:
                print(output.dim(f"  {last_status}..."))

        if last_status in output.TERMINAL:
            return _print_finished(run)

        # Never give up on a run that is still inside its own cap. The cap is
        # stamped on the run at claim time, so once it is known the deadline
        # follows it rather than the client's patience.
        cap = run.get("timeout_seconds")
        if cap:
            deadline = max(deadline, started + cap + POLL_SECONDS)

        if time.monotonic() > deadline:
            waited = int(time.monotonic() - started)
            print(
                output.dim(
                    f"still {last_status} after {waited}s, so I stopped waiting. "
                    "the run keeps going; `deadbeat logs` will have it"
                )
            )
            # Not 0. A hung run that passes CI silently is worse than a
            # failing one, and this is distinguishable from a failed run.
            return EXIT_WAIT_EXPIRED
        time.sleep(POLL_SECONDS)


def _print_finished(run: dict[str, Any]) -> int:
    _print_output(run)
    bits = [output.status(run["status"])]
    if run.get("duration_ms") is not None:
        bits.append(output.duration(run["duration_ms"]))
    if run.get("exit_code") is not None:
        bits.append(f"exit {run['exit_code']}")
    print(" ".join(bits))
    if run.get("error_message"):
        print(output.dim(run["error_message"]))
    return EXIT_OK if run["status"] == "succeeded" else EXIT_REFUSED


def _print_output(run: dict[str, Any]) -> None:
    """Print a run's captured output as it was captured.

    Not sanitised, and that is a decision rather than an oversight. This is
    the output of a script its owner wrote, shown in their own terminal, which
    is the same bargain `docker logs` and `kubectl logs` make. The web app
    escapes it because there the threat is a session token in localStorage and
    the attacker is the script; here the script and the reader are the same
    person. A job whose source came from somewhere else is the case this does
    not cover, and the honest answer is that the output goes to a terminal
    that honours escape sequences.
    """
    out = (run.get("stdout_tail") or "").rstrip()
    errors = (run.get("stderr_tail") or "").rstrip()
    if out:
        print(out)
    if errors:
        if out:
            print()
        print(output.dim("stderr"))
        print(errors, file=sys.stderr)


def cmd_logs(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()

    if args.run:
        run_id = args.run
    else:
        runs = api.request("GET", f"/v1/jobs/{api.seg(identifier)}/runs", token=token) or []
        if not runs:
            print("no runs yet")
            return EXIT_OK
        run_id = runs[0]["id"]

    try:
        run = api.request("GET", f"/v1/runs/{api.seg(run_id)}", token=token)
    except api.ApiError as exc:
        if exc.status == 404:
            raise Stop("no run with that id") from None
        raise

    if run["status"] not in output.TERMINAL and args.follow:
        return _watch(token, run["id"], args.wait)

    print(
        output.dim(
            f"run {str(run['id'])[:8]} {run['status']} {output.when(run.get('requested_at'))}"
        )
    )
    _print_output(run)
    if not (run.get("stdout_tail") or run.get("stderr_tail")):
        print(output.dim("no output captured"))

    # With --follow the exit code reports the run, whether or not there was
    # anything left to wait for. Reading a finished failure and exiting 0
    # would make `deadbeat logs -f || ...` quietly useless.
    if args.follow and run["status"] in output.TERMINAL:
        return EXIT_OK if run["status"] == "succeeded" else EXIT_REFUSED
    return EXIT_OK


# --------------------------------------------------------------------------
# env vars


def cmd_env_ls(_: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()
    job = _get_job(token, identifier)
    keys = job.get("env_var_keys") or []
    if not keys:
        print("no env vars set")
        return EXIT_OK
    for key in sorted(keys):
        print(key)
    # Stated rather than left to be discovered. Someone looking for values
    # here should learn why they are not coming, not assume a bug.
    print(output.dim("values are write-only and never sent back"))
    return EXIT_OK


def cmd_env_set(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()

    additions: dict[str, str] = {}
    for pair in args.pairs:
        if "=" not in pair:
            raise Stop(f"expected KEY=VALUE, got {pair!r}")
        key, value = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise Stop(f"missing key in {pair!r}")
        additions[key] = value

    job = _get_job(token, identifier)
    # The API treats env_vars as a full replacement, with a null VALUE meaning
    # "keep what is stored under this key". So every existing key is sent back
    # as null and only the new ones carry text. That is what lets this command
    # add one secret without knowing any of the others.
    #
    # It is a read then a write, so a key added elsewhere between the two is
    # lost. Nothing on the API can prevent that from here, which is why the
    # keys that survived are printed: a missing one is visible straight away.
    merged: dict[str, str | None] = {key: None for key in (job.get("env_var_keys") or [])}
    merged.update(additions)

    updated = api.request(
        "PATCH", f"/v1/jobs/{api.seg(identifier)}", token=token, body={"env_vars": merged}
    )
    print(f"set {', '.join(sorted(additions))}")
    print(
        output.dim(
            f"this job now has: {', '.join(sorted(updated.get('env_var_keys') or []))}"
        )
    )
    print(output.dim("takes effect on the next run"))
    return EXIT_OK


def cmd_env_rm(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    _, _, identifier = _project_job()
    job = _get_job(token, identifier)
    existing = set(job.get("env_var_keys") or [])

    missing = [key for key in args.keys if key not in existing]
    if missing:
        raise Stop(f"not set on this job: {', '.join(missing)}")

    # An empty dict here means "clear them all", which is different from the
    # None that means "leave them alone". Removing the last key has to send
    # {} and must never send None.
    merged: dict[str, str | None] = {
        key: None for key in existing if key not in set(args.keys)
    }
    api.request(
        "PATCH", f"/v1/jobs/{api.seg(identifier)}", token=token, body={"env_vars": merged}
    )
    print(f"removed {', '.join(args.keys)}")
    return EXIT_OK


# --------------------------------------------------------------------------
# schedule


def cmd_schedule(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    path, data, identifier = _project_job()
    job = _get_job(token, identifier)
    alert = job.get("alert_on_failure", True)

    if args.off:
        if not job.get("cron_expression"):
            print("not scheduled")
            return EXIT_OK
        api.request(
            "PATCH",
            f"/v1/jobs/{api.seg(identifier)}/schedule",
            token=token,
            body={
                # The expression is preserved rather than cleared, so turning
                # it back on does not mean remembering what it used to be.
                "cron_expression": job["cron_expression"],
                "enabled": False,
                "alert_on_failure": alert,
            },
        )
        print(f"paused. {job['cron_expression']} is kept for when you turn it back on")
        return EXIT_OK

    if not args.cron:
        if job.get("cron_expression"):
            state = "enabled" if job.get("enabled") else "paused"
            print(f"{job['cron_expression']} ({state})")
            if job.get("enabled"):
                print(output.dim(f"next run {output.when(job.get('next_run_at'))}"))
        else:
            print("not scheduled")
        return EXIT_OK

    updated = api.request(
        "PATCH",
        f"/v1/jobs/{api.seg(identifier)}/schedule",
        token=token,
        body={"cron_expression": args.cron, "enabled": True, "alert_on_failure": alert},
    )
    print(f"scheduled {args.cron}")
    print(output.dim(f"next run {output.when(updated.get('next_run_at'))}"))

    # Written back so the next deploy, from here or from CI, agrees with the
    # server instead of quietly reverting it.
    if data.get("schedule") != args.cron:
        data["schedule"] = args.cron
        project.save(path, data)
        print(output.dim(f"recorded in {path}"))
    return EXIT_OK


# --------------------------------------------------------------------------
# delete


def cmd_rm(args: argparse.Namespace) -> int:
    token = _token_or_exit()
    path, data, identifier = _project_job()
    job = _get_job(token, identifier)
    name = job.get("name", identifier)

    if not args.yes:
        print(f"this deletes {name} and its run history.")
        try:
            answer = input("type the job name to confirm: ").strip()
        except EOFError:
            raise Stop("nothing to read from. pass --yes to delete without asking") from None
        if answer != name:
            raise Stop("not deleted")

    api.request("DELETE", f"/v1/jobs/{api.seg(identifier)}", token=token)
    data.pop("job_id", None)
    project.save(path, data)
    print(f"deleted {name}")
    print(output.dim(f"job_id removed from {path}"))
    return EXIT_OK


# --------------------------------------------------------------------------
# parser


def _add_wait(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wait",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        metavar="SECONDS",
        help=f"how long to wait before handing back control (default {DEFAULT_WAIT_SECONDS:g})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deadbeat", description="run a python script on a schedule"
    )
    parser.add_argument("--version", action="version", version=f"deadbeat {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    subparsers.add_parser("login", help="store a personal access token").set_defaults(
        func=cmd_login
    )
    subparsers.add_parser("logout", help="forget the stored token").set_defaults(
        func=cmd_logout
    )
    subparsers.add_parser("whoami", help="show who the stored token belongs to").set_defaults(
        func=cmd_whoami
    )

    init = subparsers.add_parser("init", help=f"create {project.FILENAME} here")
    init.add_argument("--name", help="job name (defaults to the directory name)")
    init.add_argument("--entry", help=f"script to run (default {project.DEFAULT_ENTRY})")
    init.add_argument("--schedule", help='cron expression, e.g. "0 9 * * *"')
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    init.set_defaults(func=cmd_init)

    deploy = subparsers.add_parser("deploy", help="create or update the job from this directory")
    deploy.add_argument("--run", action="store_true", help="trigger a run after deploying")
    _add_wait(deploy)
    deploy.set_defaults(func=cmd_deploy)

    subparsers.add_parser("ls", help="list your jobs").set_defaults(func=cmd_ls)
    subparsers.add_parser("status", help="show this project's job").set_defaults(func=cmd_status)

    runs = subparsers.add_parser("runs", help="recent runs of this project's job")
    runs.add_argument("-n", "--limit", type=int, default=20, help="how many to show")
    runs.set_defaults(func=cmd_runs)

    run = subparsers.add_parser("run", help="run the job now and follow it")
    run.add_argument("--no-watch", action="store_true", help="trigger it and return immediately")
    _add_wait(run)
    run.set_defaults(func=cmd_run)

    logs = subparsers.add_parser("logs", help="captured output of a run")
    logs.add_argument("--run", help="a run id (defaults to the most recent)")
    logs.add_argument(
        "-f", "--follow", action="store_true", help="if it is still going, wait for it"
    )
    _add_wait(logs)
    logs.set_defaults(func=cmd_logs)

    env = subparsers.add_parser("env", help="manage this job's environment variables")
    env_sub = env.add_subparsers(dest="env_command", metavar="<subcommand>")
    env_sub.add_parser("ls", help="list the key names").set_defaults(func=cmd_env_ls)
    env_set = env_sub.add_parser("set", help="set one or more values")
    env_set.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
    env_set.set_defaults(func=cmd_env_set)
    env_rm = env_sub.add_parser("rm", help="remove one or more keys")
    env_rm.add_argument("keys", nargs="+", metavar="KEY")
    env_rm.set_defaults(func=cmd_env_rm)
    env.set_defaults(func=lambda _: _usage(env))

    schedule = subparsers.add_parser("schedule", help="show, set, or pause the schedule")
    schedule.add_argument("cron", nargs="?", help='cron expression, e.g. "0 9 * * *"')
    schedule.add_argument("--off", action="store_true", help="pause the schedule")
    schedule.set_defaults(func=cmd_schedule)

    remove = subparsers.add_parser("rm", help="delete this project's job")
    remove.add_argument("--yes", action="store_true", help="skip the confirmation")
    remove.set_defaults(func=cmd_rm)

    return parser


def _usage(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return EXIT_REFUSED


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_REFUSED

    try:
        return args.func(args)
    except (Stop, project.ProjectError, api.NetworkError, api.ConfigError) as exc:
        output.err(str(exc))
        return EXIT_REFUSED
    except api.ApiError as exc:
        if exc.status == 401:
            output.err("your token was refused. run `deadbeat login` again")
        else:
            output.err(exc.message)
        return EXIT_REFUSED
    except OSError as exc:
        # A full disk, a read-only checkout, a permission problem. All of them
        # are the user's situation rather than a bug, so none of them deserves
        # a traceback.
        output.err(str(exc))
        return EXIT_REFUSED
    except KeyboardInterrupt:
        # 130 is what a shell expects from an interrupt, and the newline keeps
        # the next prompt off the end of our own output.
        print()
        return EXIT_INTERRUPTED
