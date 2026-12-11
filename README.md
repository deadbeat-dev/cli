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
| `deadbeat logout` | forget it |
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
  "requirements": "requirements.txt",
  "timeout_seconds": 120,
  "schedule": "0 9 * * *",
  "job_id": "written on first deploy"
}
```

Only `name` and `entry` are needed. Leave `timeout_seconds` out to take the
platform default, `requirements` out if the script has no dependencies, and
`schedule` out for a job you only run by hand.

**This file is meant to be committed.** The job id is not a credential:
nothing can be done with it without a token.

## Environment variables

Values are write-only. The API returns the key names of a job's variables and
never the values, so `env ls` shows what is configured and nothing can read a
secret back out, including this tool.

That shapes two things worth knowing:

- `env set` adds to the set rather than replacing it, so you can add one
  secret without having the others to hand.
- `deploy` never touches environment variables. Updating a script cannot wipe
  the secrets it needs.

## Tokens

Mint one in your dashboard settings. It is shown once, because only a hash of
it is stored.

`deadbeat login` writes it to `~/.config/deadbeat/credentials.json`, mode
`0600`. For CI, set `DEADBEAT_TOKEN` instead and skip `login` entirely: the
environment variable takes precedence over the stored file, so a developer's
own token can never be picked up by a shared runner.

Revoke a token from the same place you minted it. Revocation is immediate.

## Exit codes

`deadbeat run` and `deadbeat logs -f` exit `0` only if the run succeeded, and
`1` if it failed, timed out, or errored. So this works:

```
deadbeat run || echo "that did not work"
```

Everything else exits `0` on success, `1` on any refusal, and `130` on
interrupt.

## Not here yet

- `--json` output for scripting
- browser-based login
- artifacts and the persistent `/data` folder, both of which the web app
  already has
- tailing output while a run is still producing it, rather than reading the
  captured tail once it finishes

## License

MIT
