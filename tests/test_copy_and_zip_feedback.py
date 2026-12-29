"""Copies must survive drives that reject metadata, and ZIPs the app can't
use must be reported instead of silently ignored."""

import errno
import os
import shutil
import sys
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import download_snapchat_memories_gui as gui
import export_zip_utils
import fs_utils

App = gui.SnapchatDownloaderGUI


def _var(value):
    return SimpleNamespace(get=lambda: value, set=lambda v: None)


class _Label:
    text = ""

    def config(self, text="", **_):
        self.text = text


def _export_zip(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("memories/2024-06-15_abc-main.jpg", b"jpeg")


@pytest.fixture
def drive_rejects_metadata(monkeypatch):
    """macOS raises EINVAL from chflags on some drives, after the data is copied."""
    def reject(src, dst, **_):
        raise OSError(errno.EINVAL, "Invalid argument", str(dst))

    def copy2(src, dst, **_):
        shutil.copyfile(src, dst)
        reject(src, dst)

    monkeypatch.setattr(shutil, "copystat", reject)
    monkeypatch.setattr(shutil, "copy2", copy2)


# --- copying ---------------------------------------------------------------

def test_copy_file_keeps_contents_and_mtime(tmp_path):
    src, dst = tmp_path / "a.jpg", tmp_path / "b.jpg"
    src.write_bytes(b"photo")
    os.utime(src, (1_600_000_000, 1_600_000_000))
    fs_utils.copy_file(src, dst)
    assert dst.read_bytes() == b"photo"
    assert abs(dst.stat().st_mtime - 1_600_000_000) <= 2


def test_copy_file_tolerates_rejected_metadata(tmp_path, drive_rejects_metadata):
    src, dst = tmp_path / "a.jpg", tmp_path / "b.jpg"
    src.write_bytes(b"photo")
    fs_utils.copy_file(src, dst)
    assert dst.read_bytes() == b"photo"


def test_copy_file_still_raises_when_contents_fail(tmp_path):
    with pytest.raises(OSError):
        fs_utils.copy_file(tmp_path / "missing.jpg", tmp_path / "b.jpg")


def test_memory_is_processed_when_drive_rejects_metadata(tmp_path, drive_rejects_metadata):
    from PIL import Image
    import piexif

    src = tmp_path / "2024-06-15_abc-main.jpg"
    Image.new("RGB", (8, 8), "red").save(src)
    out = tmp_path / "out"
    out.mkdir()
    app = SimpleNamespace(use_gps_tz=_var(False), overlay_mode=_var("merge"))
    logs, ok, error, primary = App._process_local_file(
        app, 1, 1, src.name, str(src), None,
        {"Date": "2024-06-15 12:30:00 UTC", "Location": ""},
        datetime(2024, 6, 15), out)
    assert ok and not error, logs
    assert piexif.ImageIFD.DateTime in piexif.load(primary)["0th"]


def test_overlay_set_aside_tolerates_rejected_metadata(tmp_path, drive_rejects_metadata):
    import zip_utils
    overlay = tmp_path / "x-overlay.png"
    overlay.write_bytes(b"SCOF")
    assert zip_utils.set_aside_overlay(str(overlay), tmp_path / "out") is not None


def test_no_module_calls_copy2_directly():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("download_snapchat_memories_gui", "video_utils", "zip_utils"):
        with open(os.path.join(root, name + ".py"), encoding="utf-8") as fh:
            assert "shutil.copy2(" not in fh.read(), name


# --- ZIP feedback ----------------------------------------------------------

def test_unreadable_zip_is_reported(tmp_path):
    _export_zip(tmp_path / "mydata~1.zip")
    (tmp_path / "mydata~2.zip").write_bytes(b"cut off")
    unreadable = []
    zips = export_zip_utils.find_export_zips(str(tmp_path), unreadable=unreadable)
    assert [os.path.basename(z) for z in zips] == ["mydata~1.zip"]
    assert [name for name, _ in unreadable] == ["mydata~2.zip"]


def test_unrelated_and_appledouble_zips_are_not_reported(tmp_path):
    (tmp_path / "._mydata~1.zip").write_bytes(b"resource fork")
    with zipfile.ZipFile(tmp_path / "other.zip", "w") as z:
        z.writestr("notes.txt", b"hi")
    unreadable = []
    assert export_zip_utils.find_export_zips(str(tmp_path), unreadable=unreadable) == []
    assert unreadable == []


def test_find_zip_subfolders(tmp_path):
    _export_zip(tmp_path / "snap" / "mydata~1.zip")
    _export_zip(tmp_path / "extracted" / "mydata~1.zip")
    (tmp_path / "empty").mkdir()
    assert export_zip_utils.find_zip_subfolders(str(tmp_path)) == ["snap"]


def _source_app(**extra):
    app = SimpleNamespace(memories_section_info=_Label(), chat_media_section_info=_Label(),
                          json_path=_var(""), chat_media_path=_var(""),
                          autofind_memories_json=lambda d: None, **extra)
    app._detect_export_zips = lambda d, u: App._detect_export_zips(app, d, u)
    return app


def test_source_step_points_at_subfolder(tmp_path):
    _export_zip(tmp_path / "snap" / "mydata~1.zip")
    app = _source_app()
    App.refresh_memories_feedback(app, str(tmp_path))
    assert "snap" in app.memories_section_info.text


def test_source_step_explains_when_no_zip_opens(tmp_path):
    (tmp_path / "mydata~1.zip").write_bytes(b"cut off")
    app = _source_app()
    App.refresh_memories_feedback(app, str(tmp_path))
    assert "mydata~1.zip" in app.memories_section_info.text


def test_source_step_warns_when_some_zips_do_not_open(tmp_path):
    _export_zip(tmp_path / "mydata~1.zip")
    (tmp_path / "mydata~2.zip").write_bytes(b"cut off")
    app = _source_app()
    App.refresh_memories_feedback(app, str(tmp_path))
    assert "1 Snapchat export ZIP" in app.memories_section_info.text
    assert "mydata~2.zip" in app.memories_section_info.text


@pytest.mark.parametrize("name, expected", [
    ("snap/mydata~1.zip", "snap"), ("mydata~1.zip", "mydata~1.zip")])
def test_chat_step_explains_missing_zips(tmp_path, monkeypatch, name, expected):
    if "/" in name:
        _export_zip(tmp_path / name)
    else:
        (tmp_path / name).write_bytes(b"cut off")
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **_: str(tmp_path))
    app = _source_app()
    App.browse_chat_media(app)
    assert expected in app.chat_media_section_info.text


def test_run_log_lists_unreadable_zips(tmp_path):
    (tmp_path / "mydata~1.zip").write_bytes(b"cut off")
    lines = []
    app = SimpleNamespace(log=lines.append)
    App._maybe_extract_export_zips(app, str(tmp_path))
    assert any("mydata~1.zip" in line for line in lines)
