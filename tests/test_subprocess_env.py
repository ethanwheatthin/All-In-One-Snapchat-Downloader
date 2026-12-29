"""clean_subprocess_env must undo PyInstaller's library-path override (issue #10)."""

import subprocess
import threading
import time
import sys

import pytest

import subprocess_env
from subprocess_env import clean_subprocess_env, run_tool


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)


def test_restores_original_library_path_when_frozen(monkeypatch, frozen):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/mylibs")
    env = clean_subprocess_env()
    assert env["LD_LIBRARY_PATH"] == "/opt/mylibs"
    assert "LD_LIBRARY_PATH_ORIG" not in env


def test_drops_library_path_without_original_when_frozen(monkeypatch, frozen):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.delenv("DYLD_LIBRARY_PATH_ORIG", raising=False)
    env = clean_subprocess_env()
    assert "LD_LIBRARY_PATH" not in env
    assert "DYLD_LIBRARY_PATH" not in env


def test_leaves_environment_alone_when_not_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/mylibs")
    env = clean_subprocess_env()
    assert env["LD_LIBRARY_PATH"] == "/opt/mylibs"


def test_does_not_mutate_os_environ(monkeypatch, frozen):
    import os
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    clean_subprocess_env()
    assert os.environ["LD_LIBRARY_PATH"] == "/tmp/_MEI123"


# ---- run_tool / stop_running_tools ------------------------------------------

def test_run_tool_captures_output_and_exit_code():
    result = run_tool([sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"], timeout=30)
    assert (result.stdout.strip(), result.returncode) == ("hi", 3)


def test_run_tool_kills_the_program_on_timeout():
    with pytest.raises(subprocess.TimeoutExpired):
        run_tool([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert not subprocess_env._running


def test_stop_running_tools_only_stops_our_own():
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    someone_elses = subprocess.Popen(sleeper)
    results = []
    worker = threading.Thread(target=lambda: results.append(run_tool(sleeper, timeout=60)))
    worker.start()
    try:
        deadline = time.time() + 10
        while not subprocess_env._running and time.time() < deadline:
            time.sleep(0.02)
        subprocess_env.stop_running_tools()
        worker.join(10)
        assert results and results[0].returncode != 0
        assert someone_elses.poll() is None
    finally:
        someone_elses.kill()
        someone_elses.wait()
