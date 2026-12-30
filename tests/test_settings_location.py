"""Settings saved by versions up to v10.0.25 are still found."""

import json
import os

import pytest

import download_snapchat_memories_gui as gui


@pytest.fixture
def places(tmp_path, monkeypatch):
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    monkeypatch.setattr(gui.Path, "home", lambda: home)
    monkeypatch.chdir(cwd)
    current = tmp_path / "appdata" / "gui_settings.json"
    current.parent.mkdir()
    monkeypatch.setattr(gui, "SETTINGS_FILE", str(current))
    return home, cwd, current


def _save(path, output, age=0):
    path.write_text(json.dumps({"overlay_mode": "both", "output_path": output}), encoding="utf-8")
    os.utime(path, (1_700_000_000 - age,) * 2)


def test_newest_old_settings_are_used(places):
    home, cwd, _current = places
    _save(home / "gui_settings.json", "older", age=100)
    _save(cwd / "gui_settings.json", "newer")
    assert gui.read_settings()["output_path"] == "newer"


def test_current_settings_win(places):
    home, _cwd, current = places
    _save(home / "gui_settings.json", "old")
    _save(current, "current", age=100)
    assert gui.read_settings()["output_path"] == "current"


def test_another_programs_file_is_ignored(places):
    home, _cwd, _current = places
    (home / "gui_settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
    assert gui.read_settings() == {}
