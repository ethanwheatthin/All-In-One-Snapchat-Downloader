"""Provides the FFmpeg the app uses.

Release builds carry FFmpeg inside them, so users never deal with it. When the
app runs from source and no FFmpeg is installed, the wizard offers to download
the same build into a per-user folder. Both paths use the pinned, checksummed
files below.
"""

import gzip
import hashlib
import logging
import os
import platform
import shutil
import sys
import tempfile

try:
    import requests
except Exception:  # pragma: no cover - requests is a hard dependency of the app
    requests = None

APP_DIR_NAME = "SnapchatMemoriesDownloader"

# Static FFmpeg builds. To update: change the tag and copy the new "digest"
# values from https://api.github.com/repos/eugeneware/ffmpeg-static/releases
FFMPEG_BASE_URL = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/"
FFMPEG_SHA256 = {
    "win32-x64": {
        "ffmpeg": "8883a3dffbd0a16cf4ef95206ea05283f78908dbfb118f73c83f4951dcc06d77",
        "ffprobe": "f309e6223ad89d2fe54bccd420a7709b66fd27540674e92309578ed491a43c8d",
        "LICENSE": "d751d40ef8ba97bf46964ae203bf88e7c0027b5459946ac758403c1bb032523f",
        "README": "9910569b1b42c01b91dd03b85abc8472a15b5aa31188e41e9654ae08cc179d07",
    },
    "darwin-arm64": {
        "ffmpeg": "8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa",
        "ffprobe": "d986a8ec7b030899fe66a8a288ed809a3543338705a3ce178cfb85869c5d80be",
        "LICENSE": "5995e6d7b7fdb371505351fce50b9d6fd4d051f69d3468ed4dd4cbfc14a5b916",
        "README": "527d4ea64a17e81a72ab57103b3817ee224261b5c07844d5a99af40758315154",
    },
    "darwin-x64": {
        "ffmpeg": "929b375c1182d956c51f7ac25e0b2b0411fb01f6f407aa15c9758efeb4242106",
        "ffprobe": "d4da574d6e2e197bd259b47d69cf262df9e312af24ad960444f6d806d3d4c186",
        "LICENSE": "07bfe0aa59feabb64665dde54683d4bcfa6901d1b9eb70219ee3d6ce5c5b51a2",
        "README": "63f983e795802452bdb02bd77c27f3dded90a63eec20d1f3e47220823aa8d1b2",
    },
    "linux-x64": {
        "ffmpeg": "bfe8a8fc511530457b528c48d77b5737527b504a3797a9bc4866aeca69c2dffa",
        "ffprobe": "25d9b6ccb05e3d9de9e04e31e2506d8dd7f9f0418981965ac6df12e8d3afd067",
        "LICENSE": "e6f01cb10f21032b80e78a1b0bd13d6c387d6f18eed9a37f99ea35d7e3f7bb7a",
        "README": "ef9ccbfae3fccc2be1c0face637afb885edc2dfd13901e07ad8541ecc21bd76c",
    },
}


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------
def app_data_dir():
    """Per-user writable directory for app-managed files."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, APP_DIR_NAME)


def ffmpeg_bin_dir():
    """Directory that holds a downloaded ffmpeg/ffprobe (source runs only)."""
    return os.path.join(app_data_dir(), "bin")


def _exe(name):
    return name + (".exe" if sys.platform == "win32" else "")


def _has_ffmpeg_pair(directory):
    return all(os.path.isfile(os.path.join(directory, _exe(n))) for n in ("ffmpeg", "ffprobe"))


def bundled_ffmpeg_dir():
    """The FFmpeg folder inside a release build, or None when run from source."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    d = os.path.join(base, "ffmpeg")
    return d if _has_ffmpeg_pair(d) else None


def installed_ffmpeg_dir():
    """The downloaded ffmpeg+ffprobe folder if both are present, else None."""
    d = ffmpeg_bin_dir()
    return d if _has_ffmpeg_pair(d) else None


def ensure_on_path():
    """Put the app's own FFmpeg first on PATH for this process.

    First, so a release build always uses the version it was tested with, not
    whatever the computer has. Cheap and safe to call repeatedly. Returns True
    if the app has its own FFmpeg.
    """
    d = bundled_ffmpeg_dir() or installed_ffmpeg_dir()
    if not d:
        return False
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if parts[0] != d:
        os.environ["PATH"] = os.pathsep.join([d] + [p for p in parts if p and p != d])
    return True


# --------------------------------------------------------------------------
# download
# --------------------------------------------------------------------------
def ffmpeg_platform_key(arch=None):
    """Key into FFMPEG_SHA256 for this system, or None if there's no build."""
    arch = (arch or platform.machine()).lower()
    arch = "arm64" if arch in ("arm64", "aarch64") else "x64"
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    if system == "win32":
        arch = "x64"  # Windows on Arm runs x64 programs
    key = f"{system}-{arch}"
    return key if key in FFMPEG_SHA256 else None


def _log(cb, msg):
    logging.info("tool_installer: %s", msg)
    if cb:
        cb(msg)


def _download(url, dest_path, sha256, progress=None):
    """Stream url to dest_path and check it. progress(done_bytes, total|None)."""
    digest = hashlib.sha256()
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length") or 0) or None
        done = 0
        with open(dest_path, "wb") as fh:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    if digest.hexdigest() != sha256:
        raise RuntimeError(f"checksum mismatch for {url}")


def fetch_ffmpeg(dest_dir, key, log=None, progress=None):
    """Download ffmpeg, ffprobe and their licence into dest_dir.

    Raises on any failure. Files appear in dest_dir only once all of them
    have been downloaded and verified.
    """
    if requests is None:
        raise RuntimeError("the 'requests' library is not available")
    tmp = tempfile.mkdtemp(prefix="ffmpeg_dl_")
    try:
        ready = []
        for name, sha256 in FFMPEG_SHA256[key].items():
            is_program = name in ("ffmpeg", "ffprobe")
            asset = f"{name}-{key}.gz" if is_program else f"{key}.{name}.gz"
            _log(log, f"Downloading {name}...")
            packed = os.path.join(tmp, asset)
            _download(FFMPEG_BASE_URL + asset, packed, sha256, progress)
            final = _exe(name) if is_program else f"FFMPEG-{name}.txt"
            with gzip.open(packed) as src, open(os.path.join(tmp, final), "wb") as dst:
                shutil.copyfileobj(src, dst)
            if is_program:
                os.chmod(os.path.join(tmp, final), 0o755)
            ready.append(final)
        os.makedirs(dest_dir, exist_ok=True)
        for final in ready:
            shutil.move(os.path.join(tmp, final), os.path.join(dest_dir, final))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install_ffmpeg(log=None, progress=None):
    """Download FFmpeg for a source run. Returns (ok, message)."""
    key = ffmpeg_platform_key()
    if not key:
        return False, "There is no ready-made FFmpeg for this system. Install it with your package manager."
    try:
        fetch_ffmpeg(ffmpeg_bin_dir(), key, log, progress)
    except Exception as exc:
        logging.exception("install_ffmpeg failed")
        return False, f"Download failed: {exc}"
    ensure_on_path()
    return True, "FFmpeg is ready"


def vendor_ffmpeg(root, arch=None):
    """Fetch the FFmpeg to bundle into a build (once) and return its folder."""
    key = ffmpeg_platform_key(arch)
    if not key:
        raise RuntimeError(f"no FFmpeg build for {sys.platform}/{arch or platform.machine()}")
    # The release tag is in the path so changing the pinned version refetches.
    tag = FFMPEG_BASE_URL.rstrip("/").rsplit("/", 1)[-1]
    dest = os.path.join(str(root), "vendor", "ffmpeg", tag, key)
    if not _has_ffmpeg_pair(dest):
        fetch_ffmpeg(dest, key)
    return dest
