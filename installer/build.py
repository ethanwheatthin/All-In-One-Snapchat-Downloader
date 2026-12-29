"""Build the release downloads. Run with: uv run installer/build.py

1. PyInstaller builds the app folder, with FFmpeg inside (see the .spec).
2. The built app runs its own self-test.
3. The result is packaged into dist/:
     Windows  ...-Setup.exe (needs Inno Setup) and ...-windows-portable.zip
     macOS    ...-macos-arm64.zip or ...-macos-intel.zip
     Linux    ...-linux.tar.gz
"""

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
APP = "AllInOneSnapchatDownloader"

sys.path.insert(0, str(ROOT))
import tool_installer  # noqa: E402


def app_version():
    """The release tag when CI builds one (v10.1.0), else pyproject.toml."""
    tag = os.environ.get("GITHUB_REF_NAME", "")
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and tag[:1] in "vV":
        return tag[1:]
    with open(ROOT / "pyproject.toml", "rb") as fh:
        return tomllib.load(fh)["project"]["version"]


def target_arch():
    return os.environ.get("TARGET_ARCH") or platform.machine()


def built_executable():
    if sys.platform == "darwin":
        return DIST / f"{APP}.app" / "Contents" / "MacOS" / APP
    return DIST / APP / (APP + (".exe" if sys.platform == "win32" else ""))


def self_test():
    """Run the built app's self-test with no other FFmpeg reachable."""
    report = Path(tempfile.mkdtemp()) / "self-test.txt"
    env = dict(os.environ)
    if sys.platform == "win32":
        env["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")
    else:
        env["PATH"] = "/usr/bin:/bin"
    code = subprocess.run([str(built_executable()), "--self-test", str(report)],
                          env=env, timeout=600).returncode
    print(report.read_text(encoding="utf-8") if report.exists() else "(no self-test report)")
    if code != 0:
        sys.exit(f"Self-test of the built app failed (exit code {code})")


def find_iscc():
    """Inno Setup's compiler: $ISCC, then PATH, then its install folders."""
    candidates = [os.environ.get("ISCC"), shutil.which("iscc")]
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            for name in ("Inno Setup 7", "Inno Setup 6"):
                candidates += [os.path.join(base, name, "ISCC.exe"),
                               os.path.join(base, "Programs", name, "ISCC.exe")]
    return next((c for c in candidates if c and os.path.isfile(c)), None)


def package_windows(require_installer):
    iscc = find_iscc()
    if not iscc and require_installer:
        sys.exit("Inno Setup not found, so the installer can't be built")
    # Both compress the same folder, so do them at the same time.
    setup = iscc and subprocess.Popen([iscc, "/Qp", f"/DAppVersion={app_version()}",
                                       str(ROOT / "installer" / "windows.iss")])
    shutil.make_archive(str(DIST / f"{APP}-windows-portable"), "zip", DIST, APP)
    if not setup:
        print("Inno Setup not found: skipped the installer. "
              "Get it with: winget install JRSoftware.InnoSetup")
    elif setup.wait() != 0:
        sys.exit("Building the installer failed")


def package_macos():
    label = "arm64" if target_arch() == "arm64" else "intel"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(DIST / f"{APP}.app"),
                    str(DIST / f"{APP}-macos-{label}.zip")], check=True)


def package_linux():
    with tarfile.open(DIST / f"{APP}-linux.tar.gz", "w:gz") as tar:
        tar.add(DIST / APP, arcname=APP)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fetch-ffmpeg", action="store_true",
                        help="only download the FFmpeg that gets bundled, and print its folder")
    parser.add_argument("--require-installer", action="store_true",
                        help="fail when the Windows installer can't be built")
    args = parser.parse_args()

    if args.fetch_ffmpeg:
        print(tool_installer.vendor_ffmpeg(ROOT, target_arch()))
        return

    # Releases build from scratch; local rebuilds reuse the cache to save time.
    clean = ["--clean"] if os.environ.get("CI") else []
    subprocess.run([sys.executable, "-m", "PyInstaller", *clean, "--noconfirm",
                    f"{APP}.spec"], cwd=ROOT, check=True)

    if target_arch().lower() == platform.machine().lower():
        self_test()
    else:
        print(f"Skipping the self-test: can't run a {target_arch()} app on this machine")

    if sys.platform == "win32":
        package_windows(args.require_installer)
    elif sys.platform == "darwin":
        package_macos()
    else:
        package_linux()


if __name__ == "__main__":
    main()
