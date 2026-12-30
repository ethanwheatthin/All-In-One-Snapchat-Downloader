# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_all

# FFmpeg ships inside the app so users never have to install it.
sys.path.insert(0, SPECPATH)
import tool_installer
_ffmpeg = tool_installer.vendor_ffmpeg(SPECPATH, os.environ.get('TARGET_ARCH'))
_ext = '.exe' if sys.platform == 'win32' else ''

datas = [('images/venmo_qr.png', 'images'), ('images/icon.png', 'images'), ('LICENSE', '.')]
datas += [(os.path.join(_ffmpeg, name), 'ffmpeg') for name in ('FFMPEG-LICENSE.txt', 'FFMPEG-README.txt')]
binaries = [(os.path.join(_ffmpeg, name + _ext), 'ffmpeg') for name in ('ffmpeg', 'ffprobe')]
hiddenimports = ['av', 'mutagen', 'mutagen.mp4', 'piexif', 'PIL', 'PIL.Image', 'timezonefinder', 'pytz', 'tzlocal', 'video_utils', 'snap_utils', 'zip_utils', 'downloader', 'exif_utils', 'chat_media_utils', 'wizard_ui', 'export_zip_utils', 'fs_utils', 'subprocess_env', 'segment_utils', 'tool_installer', 'self_test']
datas += collect_data_files('timezonefinder')
tmp_ret = collect_all('av')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['download_snapchat_memories_gui.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AllInOneSnapchatDownloader',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # compressed executables trip virus scanners
    icon='images/icon.ico' if sys.platform == 'win32' else None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    # macOS only: set TARGET_ARCH=arm64 to cross-build on an Intel Mac (see
    # build.yml). Unset means the architecture of the machine running the build.
    target_arch=os.environ.get('TARGET_ARCH') or None,
    codesign_identity=None,
    entitlements_file=None,
)

# A folder rather than one self-extracting file: it starts much faster because
# nothing is unpacked on each launch.
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False,
               name='AllInOneSnapchatDownloader')

# On macOS, wrap the folder in a double-clickable .app bundle.
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='AllInOneSnapchatDownloader.app',
        icon='images/icon.png',
        bundle_identifier='com.ethanwheatthin.allinonesnapchatdownloader',
        info_plist={
            'NSHighResolutionCapable': True,
        },
    )
