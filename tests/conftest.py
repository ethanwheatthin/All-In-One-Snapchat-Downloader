"""Shared test setup."""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tool_installer

# Keep test runs out of the real app's log and settings.
_app_data = tempfile.mkdtemp(prefix="snapchat_downloader_tests_")
tool_installer.app_data_dir = lambda: _app_data

# Test with the FFmpeg that ships in the app when it has been downloaded
# (uv run installer/build.py --fetch-ffmpeg). SYSTEM_FFMPEG=1 opts out.
if not os.environ.get("SYSTEM_FFMPEG"):
    _tag = tool_installer.FFMPEG_BASE_URL.rstrip("/").rsplit("/", 1)[-1]
    _vendored = ROOT / "vendor" / "ffmpeg" / _tag / str(tool_installer.ffmpeg_platform_key())
    if _vendored.is_dir():
        os.environ["PATH"] = str(_vendored) + os.pathsep + os.environ.get("PATH", "")
