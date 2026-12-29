"""Checks that a finished build works on a computer with nothing installed.

installer/build.py starts the built app with ``--self-test <report file>``. The
report is a file because a windowed app has no console to print to.
"""

import os
import sys
import tempfile
import traceback
from pathlib import Path


def _check_ffmpeg_is_bundled():
    import shutil
    import tool_installer
    found = shutil.which("ffmpeg")
    if getattr(sys, "frozen", False):
        bundled = tool_installer.bundled_ffmpeg_dir()
        assert bundled, "FFmpeg is missing from the build"
        assert os.path.samefile(os.path.dirname(found), bundled), f"using {found} instead"
    assert found and shutil.which("ffprobe"), "FFmpeg not found"
    return found


def _check_libraries():
    import av  # noqa: F401
    import certifi
    import mutagen  # noqa: F401
    import piexif  # noqa: F401
    from timezonefinder import TimezoneFinder
    assert os.path.isfile(certifi.where()), "no certificates for downloads"
    zone = TimezoneFinder().timezone_at(lat=59.91, lng=10.75)
    assert zone == "Europe/Oslo", zone
    return zone


def _check_video_with_caption():
    """Convert an HEVC video, then add a caption, in a non-English folder."""
    from PIL import Image
    import video_utils
    import zip_utils
    from subprocess_env import run_tool
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "Blåbær ☃"
        folder.mkdir()
        source, caption = folder / "in.mp4", folder / "caption.png"
        merged = folder / "merged.mp4"
        made = run_tool(["ffmpeg", "-y", "-v", "error",
                         "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2:r=25",
                         "-f", "lavfi", "-i", "sine=d=2",
                         "-c:v", "libx265", "-tag:v", "hvc1", "-c:a", "aac", str(source)], timeout=120)
        assert made.returncode == 0, made.stderr
        Image.new("RGBA", (320, 240), (255, 0, 0, 255)).save(caption)

        ok, converted = video_utils.convert_hevc_to_h264(
            str(source), failed_dir_path=str(folder / "failed"))
        assert ok, converted
        codec = video_utils.probe_video_codecs(converted).get("video_codec")
        assert codec == "h264", codec

        ok, result = zip_utils.merge_video_overlay(str(converted), str(caption), str(merged))
        assert ok, result
        frame = folder / "frame.png"
        run_tool(["ffmpeg", "-y", "-v", "error", "-i", str(merged), "-frames:v", "1", str(frame)],
                 timeout=60)
        with Image.open(frame) as image:
            red, _green, blue = image.convert("RGB").getpixel((160, 120))
        assert red > 200 and blue < 60, "the caption is not visible in the video"
    return "converted and captioned"


def _check_window():
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        return "skipped (no display)"
    import tkinter as tk
    app_module = sys.modules["__main__"]
    root = tk.Tk()
    try:
        root.withdraw()
        app = app_module.SnapchatDownloaderGUI(root)
        for index in range(4):
            app.wizard.show_step(index, animate=False)
            root.update()
        assert app._icon, "icon missing"
    finally:
        root.destroy()
    return "opened all four steps"


def run(report_path):
    """Run every check, write the report, and return the exit code."""
    lines, failed = [], False
    for check in (_check_ffmpeg_is_bundled, _check_libraries, _check_video_with_caption, _check_window):
        name = check.__name__.replace("_check_", "")
        try:
            lines.append(f"ok    {name}: {check()}")
        except Exception:
            failed = True
            lines.append(f"FAIL  {name}\n{traceback.format_exc()}")
    Path(report_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failed else 0
