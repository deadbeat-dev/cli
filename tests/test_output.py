from __future__ import annotations

from deadbeat import output


def test_colour_is_not_counted_when_padding(monkeypatch, capsys):
    """A coloured status is nine characters longer than it looks. Padding to
    len() is what turns a table into a staircase."""
    monkeypatch.setattr(output, "colour_enabled", lambda: True)
    output.table(["status", "x"], [[output.status("succeeded"), "a"], [output.status("failed"), "b"]])
    lines = capsys.readouterr().out.splitlines()
    plain = [_strip(line) for line in lines[1:]]
    assert plain[0].index("a") == plain[1].index("b")


def _strip(text):
    out, escaping = [], False
    for char in text:
        if escaping:
            escaping = char != "m"
            continue
        if char == "\033":
            escaping = True
            continue
        out.append(char)
    return "".join(out)


def test_duration_reads_as_a_human_would_say_it():
    assert output.duration(None) == "-"
    assert output.duration(420) == "420ms"
    assert output.duration(1500) == "1.5s"
    assert output.duration(125000) == "2m 5s"


def test_a_future_timestamp_reads_as_future():
    """next_run_at is always ahead of now, and "in 4m" is the only correct
    reading of it. An unsigned age would say "4m ago" about something that
    has not happened."""
    import datetime as dt

    ahead = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10)).isoformat()
    assert output.when(ahead).startswith("in ")


def test_an_unparseable_timestamp_is_a_dash_not_a_crash():
    assert output.when("not a date") == "-"
    assert output.when(None) == "-"


def test_terminal_set_matches_the_api():
    assert "succeeded" in output.TERMINAL
    assert "build_timeout" in output.TERMINAL
    for moving in ("queued", "claimed", "running"):
        assert moving not in output.TERMINAL
