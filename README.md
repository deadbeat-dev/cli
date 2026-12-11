# deadbeat

The command line client for [deadbeat](https://www.deadbeat.dev): run a Python
script on a schedule, without a server.

```
pip install deadbeat
```

Or without installing anything:

```
uvx deadbeat --help
```

No runtime dependencies. The whole client is the standard library.

## Getting started

```
deadbeat login                  # paste a token from your dashboard
cd my-job
deadbeat init                   # writes deadbeat.json
deadbeat deploy                 # creates the job
deadbeat run                    # runs it now and shows the output
deadbeat schedule "0 9 * * *"   # every day at 09:00 UTC
```

`deploy` is idempotent. The first one creates the job and writes its id into
`deadbeat.json`; every one after that updates the same job. Commit that file
and a deploy from another machine, or from CI, lands on the same job.

## Commands

| | |
|---|---|
| `deadbeat login` | store a personal access token |
| `deadbeat logout` | forget the local copy of it |
| `deadbeat whoami` | show whose token is stored |
| `deadbeat init` | create `deadbeat.json` in this directory |
| `deadbeat deploy` | create or update the job, `--run` to run it after |
| `deadbeat run` | run it now and follow it, `--no-watch` to just trigger |
| `deadbeat logs` | captured output of the last run, `-f` to follow |
| `deadbeat runs` | recent runs with status, duration and trigger |
| `deadbeat ls` | all your jobs |
| `deadbeat status` | this project's job |
| `deadbeat env set K=V` | set environment variables |
| `deadbeat env ls` | list the key names |
| `deadbeat env rm K` | remove keys |
| `deadbeat schedule` | show, set, or `--off` to pause |
| `deadbeat rm` | delete the job and its history |

## deadbeat.json

```json
{
  "name": "daily-digest",
  "entry": "main.py",
  "schedule": "0 9 * * *",
  "job_id": "written on first deploy"
}
```

Only `name` and `entry` are needed. Add `schedule` for a job that should run
on its own, and `timeout_seconds` to override the platform default when the
job is first created.

A `requirements.txt` sitting next to the script is picked up automatically,
so there is nothing to declare. Set `"requirements"` only to point at a file
with a different name.

**This file is meant to be committed.** The job id is not a credential:
nothing can be done with it without a token.

Deploy is declarative, so `name` and the script are re-asserted from this
file every time. If you rename the job in the dashboard, the next deploy from
here will rename it back.

## Environment variables

Values are write-only. The API returns the key names of a job's variables and
never the values, so `env ls` shows what is configured and nothing can read a
secret back out, including this tool.

That shapes two things worth knowing:

- `env set` adds to the set rather than replacing it, so you can add one
  secret without having the others to hand. It prints the full list of keys
  afterwards, because it reads then writes and cannot be made atomic: a key
  added from the dashboard in between would be lost, and seeing the list is
  how you would notice.
- `deploy` never touches environment variables. Updating a script cannot wipe
  the secrets it needs.

## Tokens

Mint one in your dashboard settings. It is shown once, because only a hash of
it is stored.

`deadbeat login` prompts for it without echoing and writes it to
`~/.config/deadbeat/credentials.json`, mode `0600`. There is deliberately no
`--token` flag: that would put a credential in `argv`, where `ps` and your
shell history can both read it.

For CI, set `DEADBEAT_TOKEN` and skip `login` entirely. The environment
variable takes precedence over the stored file, so a developer's own token
can never be picked up by a shared runner.

`logout` forgets the local copy. It does not revoke anything; revoke from the
same place you minted it, where it takes effect immediately.

## Exit codes

| | |
|---|---|
| `0` | it worked |
| `1` | the run failed, or the command was refused |
| `124` | `--wait` elapsed and the run was still going |
| `130` | interrupted |

`deadbeat run` and `deadbeat logs -f` exit `0` only if the run succeeded, so
this works:

```
deadbeat run || echo "that did not work"
```

`124` is separate on purpose, so a script can tell "I stopped waiting" apart
from "it failed" without parsing output. Hitting it does not stop the run.
A transient `5xx` partway through a watch is retried rather than reported as
a failure, since the usual cause is the API restarting.

## Pointing it somewhere else

`DEADBEAT_API_URL` overrides the API base, for developing against a local
backend. It must be `https`, or `http` on `localhost`: anything else is
refused rather than defaulted, because an environment variable that can
redirect a bearer token to an arbitrary host in cleartext is not a
convenience.

## Not here yet

- `--json` output for scripting
- browser-based login
- artifacts and the persistent `/data` folder, both of which the web app
  already has
- tailing output while a run is still producing it, rather than reading the
  captured tail once it finishes
- `deadbeat runs -n` trims what is shown, not what is fetched: the API
  returns the most recent 100 and takes no limit

## License

MIT
