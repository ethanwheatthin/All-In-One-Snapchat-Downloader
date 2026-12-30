"""Tests for tool_installer: which FFmpeg is used, and the pinned download.

No network: requests.get is monkeypatched.
"""

import gzip
import hashlib
import os
import sys

import pytest

import tool_installer as ti


class _FakeResponse:
    def __init__(self, body):
        self._body = body
        self.headers = {"Content-Length": str(len(body))}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


KEY = "win32-x64" if sys.platform == "win32" else "linux-x64"


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "app_data_dir", lambda: str(tmp_path / "appdata"))
    monkeypatch.setattr(ti, "ffmpeg_platform_key", lambda arch=None: KEY)
    monkeypatch.setenv("PATH", "elsewhere")
    return tmp_path


@pytest.fixture
def downloads(monkeypatch):
    """Serve fake files whose checksums match the pinned ones."""
    urls, pins = [], {}
    for name in ("ffmpeg", "ffprobe", "LICENSE", "README"):
        pins[name] = hashlib.sha256(_body(name)).hexdigest()
    monkeypatch.setitem(ti.FFMPEG_SHA256, KEY, pins)

    def fake_get(url, **kwargs):
        urls.append(url)
        name = next(n for n in ("ffprobe", "LICENSE", "README", "ffmpeg")
                    if n in url.rsplit("/", 1)[1])
        return _FakeResponse(_body(name))

    monkeypatch.setattr(ti.requests, "get", fake_get)
    return urls


def _body(name):
    return gzip.compress(b"fake " + name.encode(), mtime=0)


def _make_pair(folder):
    os.makedirs(folder)
    for name in ("ffmpeg", "ffprobe"):
        open(os.path.join(folder, ti._exe(name)), "w").close()


def test_downloaded_ffmpeg_is_put_first_on_path(app_dir):
    assert ti.ensure_on_path() is False
    _make_pair(ti.ffmpeg_bin_dir())
    assert ti.ensure_on_path() is True
    assert ti.ensure_on_path() is True  # repeating it adds nothing
    assert os.environ["PATH"].split(os.pathsep) == [ti.ffmpeg_bin_dir(), "elsewhere"]


def test_bundled_ffmpeg_wins_over_downloaded_and_system(app_dir, monkeypatch):
    bundled = str(app_dir / "app" / "ffmpeg")
    _make_pair(bundled)
    _make_pair(ti.ffmpeg_bin_dir())
    monkeypatch.setattr(sys, "_MEIPASS", str(app_dir / "app"), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(["elsewhere", bundled]))
    ti.ensure_on_path()
    assert os.environ["PATH"].split(os.pathsep) == [bundled, "elsewhere"]


def test_install_downloads_programs_and_licence(app_dir, downloads):
    ok, message = ti.install_ffmpeg()
    assert ok, message
    folder = ti.ffmpeg_bin_dir()
    assert sorted(os.listdir(folder)) == sorted(
        [ti._exe("ffmpeg"), ti._exe("ffprobe"), "FFMPEG-LICENSE.txt", "FFMPEG-README.txt"])
    with open(os.path.join(folder, ti._exe("ffmpeg")), "rb") as fh:
        assert fh.read() == b"fake ffmpeg"
    if sys.platform != "win32":
        assert os.access(os.path.join(folder, "ffmpeg"), os.X_OK)
    assert os.environ["PATH"].split(os.pathsep)[0] == folder


def test_checksum_mismatch_installs_nothing(app_dir, downloads, monkeypatch):
    monkeypatch.setitem(ti.FFMPEG_SHA256[KEY], "ffprobe", "0" * 64)
    ok, message = ti.install_ffmpeg()
    assert not ok
    assert "checksum" in message
    assert ti.installed_ffmpeg_dir() is None


def test_vendored_build_is_downloaded_once(tmp_path, app_dir, downloads):
    first = ti.vendor_ffmpeg(tmp_path)
    count = len(downloads)
    assert count == 4
    assert ti.vendor_ffmpeg(tmp_path) == first
    assert len(downloads) == count


@pytest.mark.parametrize("platform,arch,key", [
    ("win32", "AMD64", "win32-x64"),
    ("win32", "ARM64", "win32-x64"),
    ("darwin", "arm64", "darwin-arm64"),
    ("darwin", "x86_64", "darwin-x64"),
    ("linux", "x86_64", "linux-x64"),
    ("linux", "aarch64", None),
])
def test_platform_key(monkeypatch, platform, arch, key):
    monkeypatch.setattr(ti.sys, "platform", platform)
    assert ti.ffmpeg_platform_key(arch) == key
