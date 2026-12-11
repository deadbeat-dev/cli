from __future__ import annotations

import json

import pytest

from deadbeat import project


def write(tmp_path, data, script="print('hi')\n"):
    (tmp_path / project.FILENAME).write_text(json.dumps(data))
    if script is not None:
        (tmp_path / (data.get("entry") or "main.py")).write_text(script)
    return tmp_path


def test_find_walks_up_from_a_subdirectory(tmp_path, monkeypatch):
    write(tmp_path, {"name": "x"})
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert project.find() == tmp_path / project.FILENAME


def test_missing_file_says_what_to_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(project.ProjectError) as caught:
        project.load()
    assert "deadbeat init" in str(caught.value)


def test_save_puts_job_id_last(tmp_path):
    path = tmp_path / project.FILENAME
    project.save(path, {"job_id": "abc", "name": "x", "entry": "main.py"})
    assert list(json.loads(path.read_text())) == ["name", "entry", "job_id"]


def test_entry_is_read_relative_to_the_project_file_not_the_cwd(tmp_path, monkeypatch):
    """The whole point of walking up to find deadbeat.json is that commands
    work from a subdirectory. If the script were resolved against the cwd
    instead, that would read the wrong file or none at all."""
    write(tmp_path, {"entry": "main.py"}, script="print('root')\n")
    nested = tmp_path / "sub"
    nested.mkdir()
    monkeypatch.chdir(nested)
    path, data = project.load()
    script, requirements = project.read_entry(path, data)
    assert script == "print('root')\n"
    assert requirements is None


def test_a_named_but_missing_requirements_file_is_an_error(tmp_path):
    """Not a shrug. Deploying with it silently absent means the job installs
    nothing and dies on an import at whatever hour it is scheduled for."""
    write(tmp_path, {"entry": "main.py", "requirements": "requirements.txt"})
    path = tmp_path / project.FILENAME
    _, data = project.load(tmp_path)
    with pytest.raises(project.ProjectError) as caught:
        project.read_entry(path, data)
    assert "requirements" in str(caught.value)


def test_an_empty_requirements_file_is_fine(tmp_path):
    write(tmp_path, {"entry": "main.py", "requirements": "requirements.txt"})
    (tmp_path / "requirements.txt").write_text("")
    path, data = project.load(tmp_path)
    _, requirements = project.read_entry(path, data)
    assert requirements == ""


def test_an_empty_script_is_refused(tmp_path):
    write(tmp_path, {"entry": "main.py"}, script="   \n")
    path, data = project.load(tmp_path)
    with pytest.raises(project.ProjectError):
        project.read_entry(path, data)


# --------------------------------------------------------------------------
# deadbeat.json arrives from every repository anyone clones


def test_an_absolute_entry_path_is_refused(tmp_path):
    """`Path("/project") / "/etc/passwd"` is `/etc/passwd` in pathlib. Without
    a containment check a cloned repo could name any file on the machine and
    have deploy upload it as the script."""
    (tmp_path / project.FILENAME).write_text(json.dumps({"entry": "/etc/passwd"}))
    path, data = project.load(tmp_path)
    with pytest.raises(project.ProjectError) as caught:
        project.read_entry(path, data)
    assert "relative" in str(caught.value)


def test_an_entry_path_climbing_out_is_refused(tmp_path):
    outside = tmp_path.parent / "outside.py"
    outside.write_text("print('not yours')\n")
    inner = tmp_path / "project"
    inner.mkdir()
    (inner / project.FILENAME).write_text(json.dumps({"entry": "../outside.py"}))
    path, data = project.load(inner)
    with pytest.raises(project.ProjectError) as caught:
        project.read_entry(path, data)
    assert "outside the project" in str(caught.value)


def test_a_symlink_pointing_out_of_the_project_is_refused(tmp_path):
    """resolve() runs before the containment check for exactly this."""
    secret = tmp_path / "secret.py"
    secret.write_text("print('secret')\n")
    inner = tmp_path / "project"
    inner.mkdir()
    (inner / "main.py").symlink_to(secret)
    (inner / project.FILENAME).write_text(json.dumps({"entry": "main.py"}))
    path, data = project.load(inner)
    with pytest.raises(project.ProjectError):
        project.read_entry(path, data)


def test_a_requirements_path_climbing_out_is_refused(tmp_path):
    inner = tmp_path / "project"
    inner.mkdir()
    (inner / "main.py").write_text("print(1)\n")
    (inner / project.FILENAME).write_text(
        json.dumps({"entry": "main.py", "requirements": "../../etc/hosts"})
    )
    path, data = project.load(inner)
    with pytest.raises(project.ProjectError):
        project.read_entry(path, data)


def test_a_nested_entry_inside_the_project_is_fine(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "job.py").write_text("print('nested')\n")
    (tmp_path / project.FILENAME).write_text(json.dumps({"entry": "src/job.py"}))
    path, data = project.load(tmp_path)
    script, _ = project.read_entry(path, data)
    assert script == "print('nested')\n"


def test_requirements_are_picked_up_from_disk_without_being_named(tmp_path):
    write(tmp_path, {"entry": "main.py"})
    (tmp_path / "requirements.txt").write_text("httpx\n")
    path, data = project.load(tmp_path)
    _, requirements = project.read_entry(path, data)
    assert requirements == "httpx\n"


def test_a_non_string_entry_is_refused_rather_than_crashing(tmp_path):
    (tmp_path / project.FILENAME).write_text(json.dumps({"entry": 42}))
    path, data = project.load(tmp_path)
    with pytest.raises(project.ProjectError):
        project.read_entry(path, data)
