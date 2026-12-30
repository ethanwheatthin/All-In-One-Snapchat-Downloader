"""Running external programs (ffmpeg, ffprobe, ...).

Kept dependency-free so every module (including the GUI) can import it.
"""

import os
import subprocess
import sys
import threading

__all__ = ["clean_subprocess_env", "run_tool", "stop_running_tools"]

_LIB_PATH_VARS = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_running = set()
_running_lock = threading.Lock()


def clean_subprocess_env():
    """Return an env dict safe for running *system* binaries.

    A PyInstaller build points ``LD_LIBRARY_PATH`` (Linux) /
    ``DYLD_LIBRARY_PATH`` (macOS) at its bundled libraries, and child
    processes inherit it. A system ffmpeg then loads the bundled (older)
    libssl/libcrypto instead of its own and dies with e.g.
    ``symbol lookup error: libldap.so.2: undefined symbol: EVP_md2``.
    PyInstaller saves the user's original value as ``<VAR>_ORIG``; restore
    it, or drop the variable if it was never set.

    Outside a frozen build the environment is returned unchanged, so a
    library path the user set on purpose is kept.
    """
    env = os.environ.copy()
    if not getattr(sys, "frozen", False):
        return env
    for var in _LIB_PATH_VARS:
        orig = env.pop(var + "_ORIG", None)
        if orig is not None:
            env[var] = orig
        else:
            env.pop(var, None)
    return env


def run_tool(cmd, *, timeout, text=True):
    """subprocess.run() for ffmpeg/ffprobe: captures output, shows no console
    window, and can be stopped by stop_running_tools()."""
    # stdin is closed because ffmpeg otherwise listens for keypresses on it.
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=text, errors="replace" if text else None,
        creationflags=_CREATE_NO_WINDOW, env=clean_subprocess_env())
    with _running_lock:
        _running.add(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    finally:
        with _running_lock:
            _running.discard(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def stop_running_tools():
    """Kill the programs this app started that are still running."""
    with _running_lock:
        procs = list(_running)
    for proc in procs:
        try:
            proc.kill()
        except OSError:
            pass
