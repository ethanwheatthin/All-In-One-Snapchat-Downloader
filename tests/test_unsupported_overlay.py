"""Unreadable overlays (e.g. Spectacles SCOF files) must be skipped, not hang ffmpeg (issue #17)."""
import os
import shutil
import subprocess
import time
import zipfile

import pytest
from PIL import Image

import zip_utils

# Header reported in issue #17 for 1st-gen Spectacles "-overlay.png" files
SCOF_HEADER = bytes.fromhex("1400000053434F46")

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe required")


def _scof(path):
    path.write_bytes(SCOF_HEADER + os.urandom(4000))
    return path


@pytest.fixture
def main_video(tmp_path):
    p = tmp_path / "main.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:size=320x240:rate=25:duration=2", "-pix_fmt", "yuv420p",
                    str(p)], check=True)
    return p


def test_detects_scof(tmp_path):
    reason = zip_utils.unsupported_overlay_reason(str(_scof(tmp_path / "x-overlay.png")))
    assert reason and "SCOF" in reason


def test_detects_unreadable_image(tmp_path):
    p = tmp_path / "junk-overlay.png"
    p.write_bytes(b"not an image at all" * 50)
    assert zip_utils.unsupported_overlay_reason(str(p))


def test_real_png_is_supported(tmp_path):
    p = tmp_path / "ok-overlay.png"
    Image.new("RGBA", (10, 10), (255, 0, 0, 128)).save(p)
    assert zip_utils.unsupported_overlay_reason(str(p)) is None


def test_video_overlay_is_supported(tmp_path):
    p = tmp_path / "ov.mp4"
    p.write_bytes(b"\x00" * 100)  # left to ffmpeg; not sniffed as an image
    assert zip_utils.unsupported_overlay_reason(str(p)) is None


@needs_ffmpeg
def test_video_merge_skips_scof_quickly(tmp_path, main_video):
    out = tmp_path / "out.mp4"
    t = time.monotonic()
    ok, result = zip_utils.merge_video_overlay(
        str(main_video), str(_scof(tmp_path / "x-overlay.png")), str(out))
    assert not ok
    assert "SCOF" in result
    assert time.monotonic() - t < 10
    assert not out.exists()


def test_image_merge_skips_scof(tmp_path):
    main = tmp_path / "main.jpg"
    Image.new("RGB", (10, 10), "blue").save(main)
    ok, result = zip_utils.merge_images(
        str(main), str(_scof(tmp_path / "x-overlay.png")), str(tmp_path / "out.jpg"))
    assert not ok
    assert "SCOF" in result


@needs_ffmpeg
def test_ffmpeg_merge_is_bounded_by_timeout(tmp_path, main_video, monkeypatch):
    """Even if an unreadable overlay slips through, ffmpeg can't block forever."""
    monkeypatch.setattr(zip_utils, "unsupported_overlay_reason", lambda p: None)
    monkeypatch.setattr(zip_utils, "_MERGE_TIMEOUT_MIN_SECONDS", 5)
    t = time.monotonic()
    ok, result = zip_utils.merge_video_overlay(
        str(main_video), str(_scof(tmp_path / "x-overlay.png")), str(tmp_path / "out.mp4"))
    assert not ok
    assert time.monotonic() - t < 30


def test_is_scof_overlay(tmp_path):
    assert zip_utils.is_scof_overlay(str(_scof(tmp_path / "a-overlay.png")))
    png = tmp_path / "b-overlay.png"
    Image.new("RGBA", (4, 4)).save(png)
    assert not zip_utils.is_scof_overlay(str(png))
    assert not zip_utils.is_scof_overlay(str(tmp_path / "missing.png"))


def test_set_aside_copies_and_leaves_source(tmp_path):
    (tmp_path / "src").mkdir()
    src = _scof(tmp_path / "src" / "x-overlay.png")
    out = tmp_path / "out"
    dest = zip_utils.set_aside_overlay(str(src), str(out))
    assert dest == out / zip_utils.UNSUPPORTED_OVERLAY_DIR / "x-overlay.png"
    assert dest.read_bytes() == src.read_bytes()
    assert src.exists()  # the user's export is never modified
    # a re-run doesn't pile up duplicates
    assert zip_utils.set_aside_overlay(str(src), str(out)) == dest
    assert len(list(dest.parent.iterdir())) == 1


@needs_ffmpeg
def test_memories_folder_with_scof_overlay(tmp_path, main_video, monkeypatch):
    """The workaround from the issue thread, built in: the run finishes, the
    Spectacles video comes out untouched and its overlay is set aside."""
    from tests.test_pipeline_e2e import _run, _files

    export = tmp_path / "export"
    (export / "json").mkdir(parents=True)
    (export / "memories").mkdir()
    base = "2017-06-01_ABCDEF01-2345-6789-ABCD-EF0123456789"
    shutil.copy2(main_video, export / "memories" / f"{base}-main.mp4")
    _scof(export / "memories" / f"{base}-overlay.png")
    (export / "json" / "memories_history.json").write_text(
        '{"Saved Media": [{"Date": "2017-06-01 12:00:00 UTC", "Media Type": "Video",'
        ' "Location": "", "Download Link": ""}]}')
    out = tmp_path / "out"

    t = time.monotonic()
    log = _run("memories", str(export), str(out), monkeypatch)
    assert time.monotonic() - t < 60

    assert "Files processed:  1 / 1" in log, log[-2000:]
    assert "Failed:           0" in log, log[-2000:]
    assert "Spectacles videos kept without overlay: 1" in log
    assert "Merge failed" not in log
    videos = [p for p in _files(str(out), (".mp4",))]
    assert len(videos) == 1
    aside = out / zip_utils.UNSUPPORTED_OVERLAY_DIR / f"{base}-overlay.png"
    assert aside.exists()
    assert (export / "memories" / f"{base}-overlay.png").exists()


@needs_ffmpeg
def test_zip_with_scof_overlay_keeps_original_video(tmp_path, main_video):
    zp = tmp_path / "memory.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.write(main_video, "abc-main.mp4")
        z.writestr("abc-overlay.png", SCOF_HEADER + os.urandom(4000))
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    assert zip_utils.process_zip_overlay(str(zp), str(out_dir)) == []
    # caller falls back to extracting the original media
    orig = out_dir / "orig.mp4"
    assert zip_utils.extract_original_from_zip(str(zp), str(orig))
    assert orig.exists() and orig.stat().st_size > 1000
