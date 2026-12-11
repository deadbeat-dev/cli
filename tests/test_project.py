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
