"""Every folder of an unzipped export must be found, however it is arranged,
and a run that found far too few files must not start without a warning."""

import json
import os
from types import SimpleNamespace

import pytest

import download_snapchat_memories_gui as gui

App = gui.SnapchatDownloaderGUI


def _media(folder, *names, content=b"x"):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(content)


def _found(root):
    return {(os.path.relpath(folder, root).replace(os.sep, "/"), name)
            for folder, names in gui.find_memories_files(str(root)) for name in names}


@pytest.mark.parametrize("folders", [
    ["mydata~1/memories", "mydata~2/memories"],
    ["memories", "memories 2", "memories 3"],
    ["memories", "mydata~2/memories"],
    [".", "mydata~2/memories"],
    ["mydata~1/memories", "mydata~2/mydata~2/memories"],
    ["mydata~1/memories", "mydata~1/memories 2"],
])
def test_every_folder_is_found(tmp_path, folders):
    expected = set()
    for i, folder in enumerate(folders):
        _media(tmp_path / folder, f"2024-01-01_{i}-main.jpg")
        expected.add((folder, f"2024-01-01_{i}-main.jpg"))
    assert _found(tmp_path) == expected


def test_only_memories_are_found(tmp_path):
    _media(tmp_path / "memories", "a-main.jpg", "a-overlay.png", "._a-main.jpg")
    _media(tmp_path / "chat_media", "b-main.jpg")
    _media(tmp_path / "__MACOSX" / "memories", "c-main.jpg")
    _media(tmp_path / "out" / "2024", "20240101_120000_1.jpg")
    assert _found(tmp_path) == {("memories", "a-main.jpg")}


def test_a_second_copy_of_a_file_is_ignored(tmp_path):
    _media(tmp_path / "memories", "a-main.jpg")
    _media(tmp_path / "memories 2", "a-main.jpg", "b-main.jpg")
    assert _found(tmp_path) == {("memories", "a-main.jpg"), ("memories 2", "b-main.jpg")}


def test_same_name_with_other_contents_is_kept(tmp_path):
    _media(tmp_path / "memories", "a-main.jpg")
    _media(tmp_path / "memories 2", "a-main.jpg", content=b"longer")
    assert len(_found(tmp_path)) == 2


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Press Start with `listed` JSON entries and `files` media files."""
    def run(listed, files, answer=False):
        export = tmp_path / "export"
        _media(export / "memories", *(f"{i}-main.jpg" for i in range(files)))
        json_file = tmp_path / "memories_history.json"
        json_file.write_text(json.dumps({"Saved Media": [
            {"Date": "2024-01-01 12:00:00 UTC", "Media Type": "Image"}] * listed}))
        asked, started = [], []

        def askyesno(title, message, **_):
            asked.append(message)
            return answer

        monkeypatch.setattr(gui.messagebox, "askyesno", askyesno)
        var = lambda value: SimpleNamespace(get=lambda: value)
        app = SimpleNamespace(
            is_downloading=False, mode=var("local"), json_path=var(str(json_file)),
            output_path=var(str(tmp_path / "out")), memories_path=var(str(export)),
            chat_media_path=var(""), _check_disk_space=lambda *a: started.append(True))
        app._confirm_file_count = lambda *a: App._confirm_file_count(app, *a)
        App.start_download(app)
        return asked, bool(started)
    return run


def test_warns_when_most_files_are_missing(start):
    asked, started = start(listed=1000, files=23)
    assert "23" in asked[0] and "1,000" in asked[0]
    assert not started


def test_can_start_anyway(start):
    assert start(listed=1000, files=23, answer=True)[1]


def test_no_warning_when_a_few_files_are_missing(start):
    assert start(listed=10, files=9) == ([], True)


def test_run_processes_every_folder(tmp_path, monkeypatch):
    from PIL import Image

    export, out = tmp_path / "export", tmp_path / "out"
    entries = []
    for i, folder in enumerate(["memories", "memories 2", "mydata~3/mydata~3/memories"], 1):
        (export / folder).mkdir(parents=True)
        Image.new("RGB", (8, 8), "red").save(export / folder / f"2024-01-0{i}_{i}-main.jpg")
        entries.append({"Date": f"2024-01-0{i} 12:00:00 UTC", "Media Type": "Image", "Location": ""})
    json_file = tmp_path / "memories_history.json"
    json_file.write_text(json.dumps({"Saved Media": entries}))
    for name in ("showinfo", "showerror"):
        monkeypatch.setattr(gui.messagebox, name, lambda *a, **k: None)

    var = lambda value: SimpleNamespace(get=lambda: value)
    lines = []
    app = SimpleNamespace(
        stop_download=False, overlay_mode=var("merge"), use_gps_tz=var(False),
        skip_existing_local=var(False), stitch_segments_local=var(False),
        log=lambda message, refresh=True: lines.append(message),
        update_progress=lambda *a, **k: None, download_complete=lambda: None,
        show_unexpected_error=lambda exc: None)
    for method in ("_detect_tz_offset", "_maybe_extract_export_zips", "_process_local_file"):
        setattr(app, method, getattr(App, method).__get__(app))
    App.process_local_files_thread(app, str(json_file), str(export), str(out))

    log = "\n".join(lines)
    assert "Files processed:  3 / 3" in log, log
    assert "Metadata matched: 3 / 3" in log, log
    assert len(list(out.rglob("*.jpg"))) == 3
