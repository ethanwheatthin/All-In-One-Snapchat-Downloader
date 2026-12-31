import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import logging
from logging.handlers import RotatingFileHandler
import re
import webbrowser
import sys

import tool_installer

def default_output_dir():
    """Where finished files go unless the user picks another folder.

    The Pictures folder, except when it's synced to the cloud (OneDrive often
    takes it over on Windows): a whole library could fill the user's cloud
    storage, and the app promises that nothing gets uploaded.
    """
    pictures = Path.home() / "Pictures"
    base = Path.home()
    if pictures.is_dir() and not _pictures_moved_by_windows(pictures):
        base = pictures
    return str(base / "Snapchat Memories")


def _pictures_moved_by_windows(pictures):
    """True when Windows' Pictures folder isn't the local one, e.g. OneDrive."""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            current = winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(key, "My Pictures")[0])
    except OSError:
        return False
    return os.path.normcase(os.path.normpath(current)) != os.path.normcase(str(pictures))


# The log and settings live in the per-user app data folder, so they are in the
# same place however the app is started.
APP_BASE_DIR = Path(tool_installer.app_data_dir())
try:
    APP_BASE_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    APP_BASE_DIR = Path.home()
LOG_FILE = str(APP_BASE_DIR / "debug.log")
DEFAULT_OUTPUT_DIR = default_output_dir()
SETTINGS_FILE = str(APP_BASE_DIR / "gui_settings.json")


def read_settings():
    """The saved settings, or {} on a first run.

    Up to v10.0.25 the file was kept in the folder the app was started from, or
    the home folder. Without a current file, use the newest one found there.
    """
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return {}

    folders = [Path.home()]
    try:
        folders.append(Path.cwd())
    except OSError:
        pass
    if sys.platform == "win32":
        # Where people usually kept the old single-file .exe. Not on macOS,
        # where looking in these folders makes the system ask for permission.
        folders += [Path.home() / "Downloads", Path.home() / "Desktop"]
    found = []
    for folder in folders:
        path = folder / "gui_settings.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "overlay_mode" in data:
                found.append((path.stat().st_mtime, data))
        except (OSError, ValueError):
            pass
    return max(found, key=lambda item: item[0])[1] if found else {}


def _log_file_handler(path):
    # Capped, because the log is kept between runs: 20 MB plus one older file.
    return RotatingFileHandler(path, maxBytes=20_000_000, backupCount=1, encoding="utf-8")


# Configure logging (never let an unwritable log location stop the app)
_log_handlers = [logging.StreamHandler()]  # Log to console
try:
    _log_handlers.insert(0, _log_file_handler(LOG_FILE))  # Log to a file
except OSError:
    LOG_FILE = str(Path.home() / "debug.log")
    try:
        _log_handlers.insert(0, _log_file_handler(LOG_FILE))
    except OSError:
        pass
logging.basicConfig(
    level=logging.DEBUG,  # Set to DEBUG for verbose logging
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=_log_handlers
)

import snap_utils, exif_utils, video_utils, zip_utils, downloader
import chat_media_utils
import export_zip_utils
import segment_utils
from fs_utils import copy_file, is_macos_metadata
from exif_utils import HAS_PIEXIF
from subprocess_env import clean_subprocess_env, stop_running_tools
from video_utils import HAS_MUTAGEN, HAS_PYAV
from wizard_ui import (inspect_memories_json, resource_path, WizardController,
                       TaskStep, SourceStep, OptionsStep, RunStep)


def _is_main_media(fname):
    """A processable original (-main) media file, not a macOS sidecar."""
    return "-main" in fname and not is_macos_metadata(fname)


def parse_date(date_str):
    """Parse date string from JSON format to datetime object. Delegates to snap_utils."""
    return snap_utils.parse_date(date_str)

def parse_location(location_str):
    """Parse location string to get latitude and longitude. Delegates to snap_utils."""
    return snap_utils.parse_location(location_str)


def set_image_exif_metadata(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set EXIF metadata for image files. Delegates to exif_utils."""
    return exif_utils.set_image_exif_metadata(file_path, date_obj, latitude, longitude, timezone_offset)

def check_ffmpeg():
    """Check if ffmpeg is available on the system. Delegates to video_utils."""
    return video_utils.check_ffmpeg()

def set_video_metadata(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set metadata for video files. Delegates to video_utils."""
    return video_utils.set_video_metadata(file_path, date_obj, latitude, longitude, timezone_offset)

def set_video_metadata_ffmpeg(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set video metadata using ffmpeg if available. Delegates to video_utils."""
    return video_utils.set_video_metadata_ffmpeg(file_path, date_obj, latitude, longitude, timezone_offset)

def set_video_metadata_pyav(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set video metadata using bundled PyAV (Apple-readable GPS, no ffmpeg CLI needed). Delegates to video_utils."""
    return video_utils.set_video_metadata_pyav(file_path, date_obj, latitude, longitude, timezone_offset)

def set_file_timestamps(file_path, date_obj):
    """Set file modification and access times. Delegates to snap_utils."""
    return snap_utils.set_file_timestamps(file_path, date_obj)


def convert_hevc_to_h264(input_path, output_path=None, max_attempts=3, failed_dir_path="downloads/failed_conversions"):
    """Convert any video to H.264 for better compatibility. Delegates to video_utils."""
    return video_utils.convert_hevc_to_h264(input_path, output_path, max_attempts, failed_dir_path)


def get_memory_output_dir(output_root, date_obj, create=True):
    """Return the Year/Month/Day subfolder (under output_root) for a memory's local date.

    e.g. output_root/2024/01 - January/2024-01-15
    """
    day_dir = (
        Path(output_root)
        / date_obj.strftime("%Y")
        / date_obj.strftime("%m - %B")
        / date_obj.strftime("%Y-%m-%d")
    )
    if create:
        day_dir.mkdir(parents=True, exist_ok=True)
    return day_dir


def extract_media_from_zip(zip_path, output_path):
    return zip_utils.extract_media_from_zip(zip_path, output_path)


def process_zip_overlay(zip_path, output_dir, date_obj=None):
    return zip_utils.process_zip_overlay(zip_path, output_dir, date_obj)


def merge_images(main_img_path, overlay_img_path, output_path):
    return zip_utils.merge_images(main_img_path, overlay_img_path, output_path)


def merge_video_overlay(main_video_path, overlay_image_path, output_path):
    return zip_utils.merge_video_overlay(main_video_path, overlay_image_path, output_path)


def download_media(url, output_path, max_retries=3, progress_callback=None, date_obj=None, merge_overlay=True):
    return downloader.download_media(url, output_path, max_retries, progress_callback, date_obj, merge_overlay)


def validate_downloaded_file(file_path):
    return snap_utils.validate_downloaded_file(file_path)


def get_file_extension(media_type):
    return snap_utils.get_file_extension(media_type)


# ==================== GUI Application ====================

class SnapchatDownloaderGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("All-In-One Snapchat Downloader")
        self.root.geometry("1000x800")
        self.root.resizable(True, True)
        self.root.minsize(900, 700)
        self._set_window_icon()
        
        # Variables
        self.json_path = tk.StringVar()
        self.output_path = tk.StringVar(value=DEFAULT_OUTPUT_DIR)
        # Conversion is automatic when tools are available; no checkbox in UI
        self.max_retries = tk.IntVar(value=3)  # Number of download attempts (initial + retries)
        default_threads = 3
        self.max_threads = tk.IntVar(value=default_threads)
        self.is_downloading = False
        self.stop_download = False
        
        # Timezone preference variable
        self.use_gps_tz = tk.BooleanVar(value=True)  # Use GPS for timezone by default
        
        # Overlay merge preference: "merge" = overlay only, "original" = original only, "both" = save both
        self.overlay_mode = tk.StringVar(value="merge")

        # Mode: "download" = normal download from URLs, "local" = process
        # already-downloaded local files, "chatmedia" = merge captions and fix
        # metadata for a chat_media export folder. The wizard derives this
        # from the task choice + whether the export JSON contains URLs.
        self.mode = tk.StringVar(value="local")
        self.memories_path = tk.StringVar()
        self.chat_media_path = tk.StringVar()
        self.is_local_mode = False  # Tracks which mode is active during processing
        self.skip_existing_local = tk.BooleanVar(value=False)
        # Chat media only: sort output into one folder per conversation/group
        # chat. Requires the export's json/ history to know the thread.
        self.group_by_conversation = tk.BooleanVar(value=True)
        # Join recordings Snapchat split into 10s segments back into one
        # video. Verified against a real 2017-2026 export (264 recordings).
        self.stitch_segments_local = tk.BooleanVar(value=True)

        self.skip_existing = tk.BooleanVar(value=False)
        self.reconvert_videos = tk.BooleanVar(value=False)
        # Video quality policy (issue #14). H.264 is remuxed losslessly unless
        # the user opts into the iCloud-compatible re-encode; HEVC is
        # transcoded unless they opt out.
        self.icloud_compatible_video = tk.BooleanVar(value=False)
        self.transcode_hevc = tk.BooleanVar(value=True)

        # Wizard routing: which task card was picked ("memories"/"chatmedia")
        # and, for memories, which method ("local" processing of the export
        # files — the default — or "download" via JSON URLs). The method is
        # deliberately not persisted so every session starts on local.
        self.task_choice = tk.StringVar(value="memories")
        self.memories_method = tk.StringVar(value="local")

        self._load_settings()
        self._sync_video_policy()
        for _var in (self.icloud_compatible_video, self.transcode_hevc):
            _var.trace_add("write", lambda *_: self._sync_video_policy())

        # Configure style
        self.setup_styles()

        # Build UI
        self.create_widgets()
        
        # Center window
        self.center_window()
        
        # Setup cleanup handler for orphaned processes
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
    
    def _set_window_icon(self):
        try:
            self._icon = tk.PhotoImage(file=resource_path(os.path.join("images", "icon.png")))
            self.root.iconphoto(True, self._icon)
        except Exception:
            pass  # cosmetic only

    def setup_styles(self):
        """Configure ttk styles for a modern look."""
        style = ttk.Style()
        try:
            style.theme_use('clam')
        except Exception:
            pass

        # Modern palette
        bg_color = "#f4f7fb"        # app background
        card_bg = "#ffffff"
        primary_color = "#2168f3"  # primary blue
        accent_color = "#7c5cff"   # accent
        success_color = "#00b894"
        text_color = "#2b3440"
        muted_color = "#6c757d"

        # Apply root background
        self.root.configure(bg=bg_color)

        # Card and main frame styles
        style.configure("Main.TFrame", background=bg_color)
        style.configure("Card.TFrame", background=card_bg, relief="flat", borderwidth=1)

        # Wizard header (sits on the page background, not a card)
        style.configure("AppTitle.TLabel", background=bg_color, foreground=text_color,
                        font=("Segoe UI", 15, "bold"))
        style.configure("AppSubtitle.TLabel", background=bg_color, foreground=muted_color,
                        font=("Segoe UI", 9))
        style.configure("PageHeader.TLabel", background=bg_color, foreground=text_color,
                        font=("Segoe UI", 12, "bold"))
        style.configure("PageInfo.TLabel", background=bg_color, foreground=muted_color,
                        font=("Segoe UI", 9))

        # Label styles
        style.configure("Title.TLabel", background=card_bg, foreground=text_color,
                        font=("Segoe UI", 18, "bold"))
        style.configure("Subtitle.TLabel", background=card_bg, foreground=muted_color,
                        font=("Segoe UI", 10))
        style.configure("Header.TLabel", background=card_bg, foreground=text_color,
                        font=("Segoe UI", 11, "bold"))
        style.configure("Info.TLabel", background=card_bg, foreground=muted_color,
                        font=("Segoe UI", 9))
        style.configure("Status.TLabel", background=card_bg, foreground=text_color,
                        font=("Segoe UI", 9))

        # Button styles
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"),
                        padding=(12, 8), foreground="white", background=primary_color)
        style.map("Primary.TButton",
                  background=[("active", accent_color), ("!active", primary_color), ("disabled", "#cbd5e1")],
                  foreground=[("disabled", "#f1f5f9")])

        style.configure("Secondary.TButton", font=("Segoe UI", 9), padding=(8, 6),
                        foreground=primary_color, background=card_bg)

        style.configure("Stop.TButton", font=("Segoe UI", 9, "bold"), padding=(8, 6),
                        foreground="white", background="#e74c3c")
        style.map("Stop.TButton",
                  background=[("active", "#c0392b"), ("!active", "#e74c3c"), ("disabled", "#f1f5f9")],
                  foreground=[("disabled", "#f1f5f9")])

        # Progressbar style: slimmer and colored
        style.configure("Custom.Horizontal.TProgressbar", troughcolor=card_bg,
                        background=success_color, thickness=14)

        # Checkbutton style: match card background
        style.configure("Card.TCheckbutton", background=card_bg, foreground=text_color,
                        font=("Segoe UI", 9))
        style.map("Card.TCheckbutton", background=[("active", card_bg)])

        # Radiobutton style (matches card background)
        style.configure("Card.TRadiobutton", background=card_bg, foreground=text_color,
                        font=("Segoe UI", 9))
        style.map("Card.TRadiobutton", background=[("active", card_bg)])
    
    def center_window(self):
        """Center the window on the screen."""
        self.root.update_idletasks()
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        x = (self.root.winfo_screenwidth() // 2) - (width // 2)
        y = (self.root.winfo_screenheight() // 2) - (height // 2)
        self.root.geometry(f'{width}x{height}+{x}+{y}')
    
    def create_widgets(self):
        """Build the step-based wizard UI."""
        container = ttk.Frame(self.root, style="Main.TFrame", padding=(24, 18, 24, 18))
        container.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(container, style="Main.TFrame")
        header.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(header, text="All-In-One Snapchat Downloader",
                  style="AppTitle.TLabel").pack(side=tk.LEFT)
        ttk.Label(header, text="with metadata preservation",
                  style="AppSubtitle.TLabel").pack(side=tk.LEFT, padx=(10, 0), pady=(5, 0))

        self.wizard = WizardController(container, self)
        self.wizard.pack(fill=tk.BOTH, expand=True)
        for step_cls in (TaskStep, SourceStep, OptionsStep, RunStep):
            self.wizard.add_step(step_cls)
        self.wizard.start()

    def _wizard_refresh(self):
        """Refresh wizard nav state (Back button, step chips) if it exists."""
        try:
            self.wizard.refresh_nav()
        except Exception:
            pass

    def _settings_vars(self):
        # task_choice is deliberately not persisted — step 1 always starts
        # on Memories.
        return {
            "json_path": self.json_path,
            "memories_path": self.memories_path,
            "chat_media_path": self.chat_media_path,
            "output_path": self.output_path,
            "overlay_mode": self.overlay_mode,
            "max_retries": self.max_retries,
            "max_threads": self.max_threads,
            "use_gps_tz": self.use_gps_tz,
            "skip_existing": self.skip_existing,
            "reconvert_videos": self.reconvert_videos,
            "icloud_compatible_video": self.icloud_compatible_video,
            "transcode_hevc": self.transcode_hevc,
            "skip_existing_local": self.skip_existing_local,
            "stitch_segments_local": self.stitch_segments_local,
            "group_by_conversation": self.group_by_conversation,
        }

    def _sync_video_policy(self):
        try:
            video_utils.set_video_policy(
                icloud_compatible=self.icloud_compatible_video.get(),
                transcode_hevc=self.transcode_hevc.get())
        except Exception:
            pass

    def _load_settings(self):
        """Restore last-used paths/options so repeat runs are click-through."""
        data = read_settings()
        for key, var in self._settings_vars().items():
            if key in data:
                try:
                    var.set(data[key])
                except Exception:
                    pass

    def _save_settings(self):
        try:
            data = {key: var.get() for key, var in self._settings_vars().items()}
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except Exception:
            pass

    def browse_memories(self):
        """Open directory dialog to select the Snapchat export — the folder
        of ZIP files as downloaded, or an already-extracted folder."""
        directory = filedialog.askdirectory(
            title="Select your Snapchat export — folder of ZIP files, or extracted folder"
        )
        if directory:
            # The wizard's memories_path trace runs refresh_memories_feedback
            self.memories_path.set(directory)

    def refresh_memories_feedback(self, directory):
        """Inspect the selected export folder: detect ZIPs, count memories
        files, and auto-locate memories_history.json."""
        # A folder of export ZIPs wins even if a previous run already
        # extracted some of them.
        unreadable = []
        if self._detect_export_zips(directory, unreadable):
            return
        folders = find_memories_files(directory)
        if not folders:
            self.memories_section_info.config(
                text=export_zip_utils.explain_missing_zips(directory, unreadable)
                or "⚠ No memories files found — select the folder of export "
                     "ZIPs, the memories/ folder, or its parent"
            )
        else:
            total = sum(len(files) for _, files in folders)
            plural = "" if len(folders) == 1 else "s"
            self.memories_section_info.config(
                text=f"✓ {len(folders)} memories folder{plural} found — "
                     f"{total:,} files ready to process"
            )
        json_path = self.autofind_memories_json(directory)
        if json_path:
            self.json_path.set(json_path)

    def autofind_memories_json(self, root):
        """Find memories_history.json in the usual export layouts under/near root."""
        candidates = [
            os.path.join(root, "json", "memories_history.json"),
            os.path.join(root, "memories_history.json"),
            os.path.join(root, "extracted", "json", "memories_history.json"),
        ]
        # root is the memories/ folder itself → look in the export root
        parent = os.path.dirname(os.path.normpath(root))
        candidates.append(os.path.join(parent, "json", "memories_history.json"))
        candidates.append(os.path.join(parent, "memories_history.json"))
        # root is a folder of extracted exports (mydata~*/json/...)
        try:
            for item in sorted(os.listdir(root)):
                candidates.append(
                    os.path.join(root, item, "json", "memories_history.json"))
        except Exception:
            pass
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
        # Fallback: extracted exports may sit under wrapper folders of any
        # (reasonable) depth. Skip the big media folders.
        skip = {"memories", "chat_media", "html", "extracted"}
        base_depth = os.path.normpath(root).count(os.sep)
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                depth = os.path.normpath(dirpath).count(os.sep) - base_depth
                dirnames[:] = sorted(d for d in dirnames if d not in skip)
                if depth >= 5:
                    dirnames[:] = []
                if "memories_history.json" in filenames:
                    return os.path.join(dirpath, "memories_history.json")
        except Exception:
            pass
        return None

    def _detect_export_zips(self, directory, unreadable):
        """If directory holds Snapchat export ZIPs, prep them for local mode.

        Pulls the small json/ folder out of the ZIPs right away so
        memories_history.json can be inspected and the wizard can
        validate — the full (multi-GB) extraction happens when
        processing starts. Returns True if export ZIPs were found.
        ZIPs that won't open are added to the unreadable list.
        """
        read_errors = []
        zips = export_zip_utils.find_export_zips(
            directory, errors=read_errors, unreadable=unreadable)
        if read_errors:
            self.memories_section_info.config(
                text=f"⚠ {read_errors[0]} — on macOS, allow the app access to this "
                     f"folder in System Settings → Privacy & Security → Files and Folders"
            )
            return True
        if not zips:
            return False
        size = export_zip_utils.format_size(export_zip_utils.total_zip_size(zips))
        dest = export_zip_utils.default_extract_root(directory)
        json_path = export_zip_utils.extract_memories_json(zips, dest)
        warning = ("\n" + export_zip_utils.describe_unreadable_zips(unreadable)
                   if unreadable else "")
        if json_path:
            self.json_path.set(json_path)
            self.memories_section_info.config(
                text=f"✓ {len(zips)} Snapchat export ZIP(s) found ({size}) — "
                     f"memories_history.json located inside. ZIPs are extracted "
                     f"automatically when processing starts.{warning}"
            )
        else:
            self.memories_section_info.config(
                text=f"✓ {len(zips)} Snapchat export ZIP(s) found ({size}) — "
                     f"they are extracted automatically when processing starts. "
                     f"No memories_history.json inside; select it below.{warning}"
            )
        return True

    def browse_chat_media(self):
        """Open directory dialog to select a chat_media/ folder or the
        folder of export ZIPs downloaded from Snapchat."""
        directory = filedialog.askdirectory(
            title="Select your Snapchat export — folder of ZIP files, or chat_media folder"
        )
        if not directory:
            return
        # Accept the export root too — descend into chat_media/ if present.
        read_errors, unreadable = [], []
        direct = os.path.join(directory, "chat_media")
        if os.path.isdir(direct):
            directory = direct
        elif not os.path.basename(directory).lower() == "chat_media":
            zips = export_zip_utils.find_export_zips(
                directory, errors=read_errors, unreadable=unreadable)
            if zips:
                size = export_zip_utils.format_size(
                    export_zip_utils.total_zip_size(zips))
                self.chat_media_path.set(directory)
                self.chat_media_section_info.config(
                    text=f"✓ {len(zips)} Snapchat export ZIP(s) found ({size}) — "
                         f"they are extracted automatically when processing starts"
                         + ("\n" + export_zip_utils.describe_unreadable_zips(unreadable)
                            if unreadable else "")
                )
                return
        self.chat_media_path.set(directory)
        if read_errors:
            self.chat_media_section_info.config(
                text=f"⚠ {read_errors[0]} — on macOS, allow the app access to this "
                     f"folder in System Settings → Privacy & Security → Files and Folders"
            )
            return

        # Immediate feedback: file count + whether chat history JSON was found
        try:
            scan = chat_media_utils.scan_chat_media(directory)
            n_standalone = len(scan["standalone"])
            n_zip = sum(len(k.get("media", [])) for k in scan["zip_by_date"].values())
            json_dir = chat_media_utils.find_export_json_dir(directory)
            if n_standalone + n_zip == 0:
                self.chat_media_section_info.config(
                    text=export_zip_utils.explain_missing_zips(directory, unreadable)
                    or "⚠ No chat media files found — select the chat_media/ folder from your export"
                )
            elif json_dir:
                self.chat_media_section_info.config(
                    text=f"✓ {n_standalone + n_zip:,} media files found — chat history JSON "
                         f"detected (exact timestamps + senders available)"
                )
            else:
                self.chat_media_section_info.config(
                    text=f"✓ {n_standalone + n_zip:,} media files found — no json/chat_history.json "
                         f"nearby, will fall back to filename dates"
                )
        except Exception:
            pass

    def browse_json(self):
        """Open file dialog to select JSON file."""
        filename = filedialog.askopenfilename(
            title="Select Snapchat Memories JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
        if filename:
            self.json_path.set(filename)
    
    def browse_output(self):
        """Open dialog to select output directory."""
        directory = filedialog.askdirectory(title="Choose where to save your photos and videos")
        if directory:
            self.output_path.set(directory)

    def open_output_dir(self):
        """Open the currently selected output directory in the system file manager."""
        path = self.output_path.get() or DEFAULT_OUTPUT_DIR
        # Create it if it doesn't exist yet so the button works before the
        # first file has been written
        try:
            os.makedirs(path, exist_ok=True)
        except Exception:
            pass
        if not os.path.exists(path):
            messagebox.showwarning("Folder not found", f"Directory not found: {path}")
            return
        try:
            # Windows
            if os.name == 'nt':
                os.startfile(path)
                return
            # macOS / Linux fallback to file URL open
            webbrowser.open(f"file://{os.path.abspath(path)}")
        except Exception as e:
            messagebox.showerror("Error", f"Could not open folder: {e}")
    
    def open_debug_log(self):
        """Open the log file with the default text editor."""
        log_path = LOG_FILE
        if not os.path.exists(log_path):
            messagebox.showinfo("No log yet", "The log is created when you start.")
            return
        try:
            # Windows - open with default text editor
            if os.name == 'nt':
                os.startfile(log_path)
                return
            # macOS
            if sys.platform == 'darwin':
                subprocess.run(['open', log_path], env=clean_subprocess_env())
                return
            # Linux
            subprocess.run(['xdg-open', log_path], env=clean_subprocess_env())
        except Exception as e:
            messagebox.showerror("Error", f"Could not open the log: {e}")
    
    def log(self, message, *, refresh=True):
        """Add message to log area.

        refresh=False skips the per-line UI flush — useful when dumping many
        resume-skip lines so the worker isn't blocked on tk redraws.
        """
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)
        if refresh:
            self.root.update_idletasks()
    
    def update_progress(self, current, total, is_resume_mode=False):
        """Update progress bar.
        
        Args:
            current: Current item number
            total: Total items
            is_resume_mode: If True, show 'Validating' instead of 'Downloading'
        """
        progress = (current / total) * 100
        self.progress_bar['value'] = progress
        if is_resume_mode:
            self.status_label.config(text=f"🔍 Validating {current} of {total}...", foreground="#00d2d3")
        elif self.is_local_mode:
            self.status_label.config(text=f"⚙ Processing {current} of {total}...", foreground="#00d2d3")
        else:
            self.status_label.config(text=f"⬇ Downloading {current} of {total}...", foreground="#00d2d3")
        self.root.update_idletasks()
    
    def start_download(self):
        """Start the download or local-processing process."""
        if self.is_downloading:
            return

        json_file = self.json_path.get()
        output_dir = self.output_path.get()
        mode = self.mode.get()

        # Chat-media mode discovers its JSON automatically; the other modes
        # require memories_history.json.
        if mode != "chatmedia":
            if not json_file:
                messagebox.showerror("Something is missing", "Go back to the Source step and choose your Snapchat export.")
                return

            if not os.path.exists(json_file):
                messagebox.showerror("File not found", f"This file has been moved or deleted:\n\n{json_file}\n\nGo back to the Source step and choose your Snapchat export again.")
                return

        if not output_dir:
            messagebox.showerror("Something is missing", "Go back to the Options step and choose where to save your files.")
            return

        # Local-files mode extra validation
        if mode == "local":
            memories_dir = self.memories_path.get()
            if not memories_dir:
                messagebox.showerror("Something is missing", "Go back to the Source step and choose the folder with your Snapchat ZIP files.")
                return
            if not os.path.isdir(memories_dir):
                messagebox.showerror("Folder not found", f"This folder has been moved or deleted:\n\n{memories_dir}\n\nIf it is on a USB drive, check that the drive is connected.")
                return
            if not self._confirm_file_count(json_file, memories_dir):
                return

        if mode == "chatmedia":
            chat_media_dir = self.chat_media_path.get()
            if not chat_media_dir:
                messagebox.showerror("Something is missing", "Go back to the Source step and choose the folder with your Snapchat ZIP files.")
                return
            if not os.path.isdir(chat_media_dir):
                messagebox.showerror("Folder not found", f"This folder has been moved or deleted:\n\n{chat_media_dir}\n\nIf it is on a USB drive, check that the drive is connected.")
                return

        source_dir = {"local": self.memories_path.get(),
                      "chatmedia": self.chat_media_path.get()}.get(mode)
        if source_dir:
            self._check_disk_space(source_dir, output_dir, mode,
                                   lambda: self._begin_run(mode, json_file, output_dir))
        else:
            self._begin_run(mode, json_file, output_dir)

    def _confirm_file_count(self, json_file, memories_dir):
        """Warn when most of an unzipped export is missing. True means go ahead."""
        if export_zip_utils.find_export_zips(memories_dir):
            return True  # not extracted yet, so there is nothing to count
        listed = inspect_memories_json(json_file)["count"]
        found = sum(len(files) for _, files in find_memories_files(memories_dir))
        if found >= listed / 2:
            return True
        return messagebox.askyesno(
            "Some memories are missing",
            f"Your export lists {listed:,} memories, but only {found:,} files were "
            f"found in:\n\n{memories_dir}\n\n"
            "Check that every part of your Snapchat export is in this folder. The "
            "easiest way is to select a folder with all of the original ZIP files."
            "\n\nStart anyway?",
            icon="warning", default="no")

    def _begin_run(self, mode, json_file, output_dir):
        """Start the worker thread for a validated run."""
        # Clear log
        self.log_text.delete(1.0, tk.END)

        # Update UI state
        self.is_downloading = True
        self.stop_download = False

        if mode == "chatmedia":
            self.is_local_mode = True
            self.download_btn.config(state=tk.DISABLED, text="⚙ Processing...")
            self.status_label.config(text="🔄 Starting chat media processing...", foreground="#00d2d3")
            self.stop_btn.config(state=tk.NORMAL)
            self.progress_bar['value'] = 0
            thread = threading.Thread(
                target=self.process_chat_media_thread,
                args=(self.chat_media_path.get(), output_dir),
            )
        elif self.mode.get() == "local":
            self.is_local_mode = True
            self.download_btn.config(state=tk.DISABLED, text="⚙ Processing...")
            self.status_label.config(text="🔄 Starting local processing...", foreground="#00d2d3")
            self.stop_btn.config(state=tk.NORMAL)
            self.progress_bar['value'] = 0
            thread = threading.Thread(
                target=self.process_local_files_thread,
                args=(json_file, self.memories_path.get(), output_dir),
            )
        else:
            self.is_local_mode = False
            if self.skip_existing.get():
                self.download_btn.config(state=tk.DISABLED, text="🔍 Validating...")
                self.status_label.config(text="🔍 Validating existing files...", foreground="#00d2d3")
            else:
                self.download_btn.config(state=tk.DISABLED, text="⏳ Downloading...")
                self.status_label.config(text="🔄 Starting download...", foreground="#00d2d3")
            self.stop_btn.config(state=tk.NORMAL)
            self.progress_bar['value'] = 0
            thread = threading.Thread(target=self.download_thread, args=(json_file, output_dir))

        thread.daemon = True
        thread.start()

        self._save_settings()
        self._wizard_refresh()  # lock Back while running
    
    def _check_disk_space(self, source_dir, output_dir, mode, go_ahead):
        """Call go_ahead unless the run won't fit and the user cancels.

        Measuring a big export takes a while, so it happens in the background
        while the window stays responsive.
        """
        result = []

        def measure():
            try:
                result.append(export_zip_utils.find_space_shortfalls(
                    source_dir, output_dir, chat_media=(mode == "chatmedia")))
            except Exception:
                logging.exception("Could not check the free disk space")
                result.append([])  # only a warning: never block the run

        def finish():
            if not result:
                self.root.after(100, finish)
                return
            self.is_downloading = False
            if self._confirm_disk_space(result[0]):
                go_ahead()
            else:
                self.download_btn.config(state=tk.NORMAL, text=start_text)
                self.status_label.config(text="Not started", foreground="#f39c12")
                self._wizard_refresh()

        start_text = self.download_btn.cget("text")
        self.is_downloading = True  # locks Start and Back meanwhile
        self.download_btn.config(state=tk.DISABLED, text="Checking disk space...")
        self.status_label.config(text="Checking free disk space...", foreground="#00d2d3")
        self._wizard_refresh()
        threading.Thread(target=measure, daemon=True).start()
        self.root.after(100, finish)

    def _confirm_disk_space(self, shortfalls):
        """Warn before a run that probably won't fit. True means go ahead."""
        if not shortfalls:
            return True
        lines = [f"{drive}  needs about {export_zip_utils.format_size(needed)}, "
                 f"has {export_zip_utils.format_size(free)} free"
                 for drive, needed, free in shortfalls]
        return messagebox.askyesno(
            "You may run out of space",
            "There may not be enough free disk space to finish:\n\n"
            + "\n".join(lines)
            + "\n\nYou can free up space, or save to another drive in the Options step."
              "\n\nStart anyway?",
            icon="warning", default="no")

    def show_unexpected_error(self, error):
        messagebox.showerror(
            "Something went wrong",
            "The app had to stop before it was finished. Your original Snapchat files "
            "have not been changed.\n\nYou can start again. If it keeps happening, click "
            f"\"Open log\" to see the details.\n\n({error})")

    def stop_download_func(self):
        """Stop the download process."""
        self.stop_download = True
        self.stop_btn.config(state=tk.DISABLED, text="⏹ Stopping...")
        self.status_label.config(text="⚠ Stopping download...", foreground="#f39c12")
        self.log("⚠ Stopping download...")
    
    

    def cleanup_temp_files(self, output_path):
        """Clean up orphaned temporary files from previous interrupted runs.
        
        Args:
            output_path (Path): Output directory to scan for temp files
            
        Note:
            Removes files matching patterns:
            - *.temp.mp4 (video conversion temps)
            - *.backup (metadata backup files)
            - *.rotated.* (portrait rotation temps)
            - *.exif.tmp (EXIF metadata temps)
            - *.zip (downloaded ZIP overlays)
        """
        temp_patterns = [
            "*.temp.mp4",
            "*.backup",
            "*.rotated.*",
            "*.exif.tmp",
            "*.zip"
        ]
        
        cleaned_count = 0
        for pattern in temp_patterns:
            for temp_file in output_path.rglob(pattern):
                try:
                    temp_file.unlink()
                    cleaned_count += 1
                    logging.debug(f"Removed temp file: {temp_file.name}")
                except Exception as e:
                    logging.warning(f"Could not remove temp file {temp_file}: {e}")
        
        if cleaned_count > 0:
            self.log(f"🧹 Cleaned up {cleaned_count} temporary file(s) from previous run")

    def should_skip_download(self, item, output_path, idx, date_obj, date_obj_local, extension):
        """Determine if file download should be skipped because it already exists locally.
        
        Args:
            item (dict): JSON item with media metadata
            output_path (Path): Output directory path
            idx (int): Item index for filename generation
            date_obj (datetime): Parsed UTC date object (for backward compatibility checks)
            date_obj_local (datetime): Parsed local timezone date object (for new downloads)
            extension (str): File extension (.jpg, .mp4, etc.)
            
        Returns:
            tuple: (should_skip: bool, existing_path: str or None, skip_reason: str)
                   If should_skip is True, existing_path contains the found file path
        
        Note:
            This function checks multiple filename patterns because Snapchat ZIP overlay
            files are merged and renamed to different formats:
            - Normal downloads: YYYYMMDD_HHMMSS_idx.ext (e.g., 20230815_143022_628.mp4)
            - Merged overlays: YYYYMMDD_HHMMSS.ext (without idx)
            - Collision resolved: YYYYMMDD_HHMMSS_1.ext, _2.ext, etc.
            
            The ambiguity means we cannot definitively know which pattern a given JSON
            item will create, so we check all possibilities and skip if ANY valid file exists.
            
            For timezone compatibility, checks both:
            - Local timezone pattern (new behavior): files named with local time
            - UTC timezone pattern (legacy): files downloaded before timezone fix
        """
        # Generate both local and UTC formatted dates for backward compatibility
        date_formatted_local = date_obj_local.strftime("%Y%m%d_%H%M%S")
        date_formatted_utc = date_obj.strftime("%Y%m%d_%H%M%S")

        # We'll check patterns for both local (preferred) and UTC (legacy) timestamps,
        # each paired with the date used to derive its Year/Month/Day folder
        date_patterns = [(date_formatted_local, date_obj_local)]
        if date_formatted_utc != date_formatted_local:  # Only check UTC if different
            date_patterns.append((date_formatted_utc, date_obj))

        # Check 1: Normal download filename (YYYYMMDD_HHMMSS_idx.ext)
        # Check both local and UTC patterns for backward compatibility, in both the
        # current Year/Month/Day folder and the flat root (files from before this
        # folder structure was added)
        for date_formatted, date_for_dir in date_patterns:
            nested_dir = get_memory_output_dir(output_path, date_for_dir, create=False)
            for search_dir in (nested_dir, output_path):
                normal_filename = f"{date_formatted}_{idx}{extension}"
                normal_path = search_dir / normal_filename
                if normal_path.exists():
                    if validate_downloaded_file(str(normal_path)):
                        return True, str(normal_path), "normal download"
                    else:
                        logging.warning(f"Found invalid existing file, will re-download: {normal_path}")
                        return False, None, "invalid file"

                # Check 2: Merged overlay filename (YYYYMMDD_HHMMSS.ext) - no idx suffix
                # This pattern is created when ZIP files contain -main/-overlay pairs
                merged_base = f"{date_formatted}{extension}"
                merged_path = search_dir / merged_base
                if merged_path.exists():
                    if validate_downloaded_file(str(merged_path)):
                        return True, str(merged_path), "merged overlay"
                    else:
                        logging.warning(f"Found invalid merged file, will re-download: {merged_path}")
                        return False, None, "invalid merged"

                # Check 3: Collision-resolved merged files (YYYYMMDD_HHMMSS_1.ext, _2.ext, ...)
                # When multiple overlays have the same timestamp, counter suffixes are added
                for count in range(1, 11):  # Reasonable upper bound
                    collision_name = f"{date_formatted}_{count}{extension}"
                    collision_path = search_dir / collision_name
                    if collision_path.exists():
                        if validate_downloaded_file(str(collision_path)):
                            return True, str(collision_path), f"collision-resolved merge (_{count})"
                        else:
                            logging.warning(f"Found invalid collision file, will re-download: {collision_path}")
                            return False, None, "invalid collision"
        
        # Check 4: Failed conversions directory (use local timezone pattern)
        normal_filename_local = f"{date_formatted_local}_{idx}{extension}"
        failed_path = output_path / "failed_conversions" / normal_filename_local
        if failed_path.exists():
            # Conservative: skip files that previously failed conversion
            # User can manually delete from failed_conversions/ to retry
            return True, str(failed_path), "previously failed conversion"
        
        # No existing file found - proceed with download
        return False, None, "not found"

    def check_video_codec(self, file_path):
        """Check if video file is encoded with H.264 codec using PyAV.
        
        Args:
            file_path (str): Path to video file
            
        Returns:
            tuple: (is_h264: bool, codec_name: str or None)
                   is_h264 is True if video uses H.264/AVC codec
        
        Note:
            Uses PyAV (if available) to detect codec. Returns (False, None) if
            PyAV is not available or file cannot be opened.
        """
        if not HAS_PYAV:
            logging.debug("PyAV not available for codec detection")
            return False, None
        
        try:
            import av
            container = av.open(str(file_path))
            if container.streams.video:
                codec_name = container.streams.video[0].codec_context.name
                container.close()
                # H.264 is also known as AVC
                is_h264 = codec_name.lower() in ['h264', 'avc', 'avc1']
                return is_h264, codec_name
            container.close()
        except Exception as e:
            logging.debug(f"Could not detect codec for {file_path}: {e}")
        
        return False, None

    def process_media_item(self, idx, total, item, output_path, max_retries):
        # Check if stop was requested before processing
        if self.stop_download:
            return ([f"[{idx}/{total}] Cancelled"], False, False)
        
        logs = [f"[{idx}/{total}] Processing..."]

        def log_local(message):
            logs.append(message)

        def progress_callback(message):
            log_local(f"  {message}")

        try:
            # Extract metadata
            date_str = item.get("Date", "")
            media_type = item.get("Media Type", "Unknown")
            location_str = item.get("Location", "")
            download_url = item.get("Media Download Url", "")

            if not download_url:
                log_local("  ⚠ No download URL found, skipping")
                return logs, False, True

            # Parse date and location
            try:
                date_obj = parse_date(date_str)
            except Exception:
                log_local("  ⚠ Invalid date format, skipping")
                return logs, False, True

            latitude, longitude = parse_location(location_str)

            # Log location data for debugging
            if latitude is not None and longitude is not None:
                log_local(f"  📍 Location: {latitude}, {longitude}")
            else:
                log_local("  📍 No location data available")
            
            # Convert UTC to local timezone using GPS coordinates or system timezone
            try:
                # Only force system timezone if GPS option is disabled
                # (fallback preference is used automatically when GPS lookup fails)
                force_system_tz = not self.use_gps_tz.get()
                
                local_dt, tz_name, tz_offset = snap_utils.convert_to_local_timezone(
                    date_obj, 
                    latitude, 
                    longitude,
                    force_system_tz=force_system_tz
                )
                date_obj_local = local_dt  # Use local time for filenames and metadata
                log_local(f"  🌍 Timezone: {tz_name} ({tz_offset})")
            except Exception as e:
                logging.warning(f"Timezone conversion failed, using UTC: {e}")
                date_obj_local = date_obj
                tz_offset = "+00:00"

            # Generate filename, sorted into a Year/Month/Day folder
            date_formatted = date_obj_local.strftime("%Y%m%d_%H%M%S")
            extension = get_file_extension(media_type)
            filename = f"{date_formatted}_{idx}{extension}"
            media_output_dir = get_memory_output_dir(output_path, date_obj_local)
            file_path = media_output_dir / filename

            log_local(f"  File: {filename}")
            log_local(f"  Type: {media_type}")

            # Check if we should skip download (resume mode)
            skip_download = False
            existing_file_path = None
            if self.skip_existing.get():
                should_skip, existing_path, skip_reason = self.should_skip_download(
                    item, output_path, idx, date_obj, date_obj_local, extension
                )
                if should_skip:
                    skip_download = True
                    existing_file_path = existing_path
                    log_local(f"  ⏭ Skipped download (file exists: {skip_reason})")
                    
                    # Update file_path to point to existing file for metadata processing
                    file_path = Path(existing_file_path)
                    
                    # Check if we should re-convert video
                    if media_type == "Video" and self.reconvert_videos.get():
                        is_h264, codec_name = self.check_video_codec(str(file_path))
                        if not is_h264 and codec_name:
                            log_local(f"  🔄 Video needs re-conversion (current: {codec_name})")
                            skip_download = False  # Force conversion by not skipping
                            existing_file_path = None
                        elif is_h264:
                            log_local("  ✓ Video already in H.264 format")

            # Download file (or skip if already exists)
            if not skip_download:
                # Check stop flag before starting download
                if self.stop_download:
                    log_local("  ⚠ Cancelled by user")
                    return logs, False, False
                
                download_success, merged_files = download_media(
                    download_url,
                    str(file_path),
                    max_retries=max_retries,
                    progress_callback=progress_callback,
                    date_obj=date_obj,
                    merge_overlay=self.overlay_mode.get()
                )

                if download_success:
                    log_local("  ✓ Downloaded")

                    # Handle "both" mode: dict with merged list + original path
                    # Handle "merge" mode: list of merged file paths
                    # Handle "original" mode: None (fall through to single file processing)
                    both_mode_original = None
                    overlay_file_list = None

                    if isinstance(merged_files, dict):
                        # "Both" mode return: {"merged": [...], "original": "path"}
                        overlay_file_list = merged_files.get("merged", [])
                        both_mode_original = merged_files.get("original")
                        log_local(f"  ℹ Both mode: {len(overlay_file_list)} overlay file(s) + original")
                    elif isinstance(merged_files, list) and merged_files:
                        # "Merge" mode return: list of merged paths
                        overlay_file_list = merged_files

                    if overlay_file_list:
                        log_local(f"  ℹ Processing {len(overlay_file_list)} merged file(s) from ZIP overlay")
                        for merged_file in overlay_file_list:
                            merged_path = Path(merged_file)
                            log_local(f"  📄 {merged_path.name}")

                            # Determine if it's a video or image
                            ext = merged_path.suffix.lower()
                            is_video = ext in ['.mp4', '.mov', '.m4v', '.avi', '.mkv']

                            if is_video:
                                # Set video metadata - try ffmpeg first for better compatibility, then mutagen
                                metadata_set = False

                                # Try ffmpeg first (sets standard creation_time metadata)
                                try:
                                    if set_video_metadata_ffmpeg(str(merged_path), date_obj_local, latitude, longitude, tz_offset):
                                        log_local("    ✓ Set video metadata (ffmpeg)")
                                        metadata_set = True
                                except Exception as ffmpeg_error:
                                    log_local(f"    ℹ ffmpeg metadata setting failed, trying PyAV: {ffmpeg_error}")

                                # Fall back to PyAV remux (bundled; writes Apple-readable GPS)
                                if not metadata_set and HAS_PYAV:
                                    try:
                                        if set_video_metadata_pyav(str(merged_path), date_obj_local, latitude, longitude, tz_offset):
                                            log_local("    ✓ Set video metadata (PyAV)")
                                            metadata_set = True
                                    except Exception as pyav_error:
                                        log_local(f"    ℹ PyAV metadata setting failed, trying mutagen: {pyav_error}")

                                # Last resort: mutagen (Apple software can't read its GPS atoms)
                                if not metadata_set and HAS_MUTAGEN:
                                    try:
                                        if set_video_metadata(str(merged_path), date_obj_local, latitude, longitude, tz_offset):
                                            log_local("    ✓ Set video metadata (mutagen)")
                                            metadata_set = True
                                            if latitude is not None and longitude is not None:
                                                log_local("    ⚠ Location saved in a format Apple Photos can't read")
                                    except Exception as metadata_error:
                                        log_local(f"    ⚠ Metadata error: {metadata_error}")

                                if not metadata_set:
                                    log_local("    ℹ Video metadata not set")

                                set_file_timestamps(str(merged_path), date_obj_local)
                                log_local("    ✓ Set file timestamps")
                            else:
                                # Set image metadata
                                if HAS_PIEXIF and ext in ['.jpg', '.jpeg']:
                                    try:
                                        if set_image_exif_metadata(str(merged_path), date_obj_local, latitude, longitude, tz_offset):
                                            log_local("    ✓ Set EXIF metadata")
                                        else:
                                            log_local("    ⚠ EXIF metadata not written (damaged/truncated or not a real JPEG), file left unchanged")
                                    except Exception as exif_error:
                                        log_local(f"    ⚠ EXIF metadata error: {exif_error}")
                                set_file_timestamps(str(merged_path), date_obj_local)
                                log_local("    ✓ Set file timestamps")

                        # In "both" mode, also process the original file
                        if both_mode_original and os.path.exists(both_mode_original):
                            log_local(f"  📄 Processing original (no overlay): {Path(both_mode_original).name}")
                            # The original was extracted to file_path by the downloader.
                            # Fall through to single-file metadata processing below
                            # (don't return early like merge-only mode)
                        else:
                            # Merge-only mode: return after overlay processing
                            return logs, True, False

                    # Set metadata for single file (original-only download or "both" mode original)
                    if media_type == "Image" and extension.lower() in ['.jpg', '.jpeg']:
                        if HAS_PIEXIF:
                            try:
                                if set_image_exif_metadata(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                    log_local("  ✓ Set EXIF metadata")
                                else:
                                    log_local("  ⚠ EXIF metadata not written (damaged/truncated or not a real JPEG), file left unchanged")
                            except Exception as exif_error:
                                log_local(f"  ⚠ EXIF metadata error: {exif_error}")
                        # Always set file timestamps for images
                        set_file_timestamps(str(file_path), date_obj_local)
                    elif media_type == "Video":
                        # Check stop flag before conversion
                        if self.stop_download:
                            log_local("  ⚠ Cancelled during conversion")
                            return logs, False, False
                        
                        # H.264 is remuxed losslessly; only HEVC/other codecs
                        # (or opt-in iCloud fixes) are re-encoded (issue #14).
                        log_local("  🔄 Checking video codec...")

                        # Check if any conversion tool is available
                        if not HAS_PYAV and not check_ffmpeg():
                            log_local("  ⚠ No conversion tools available - keeping original format")
                            # Still count as success - video was downloaded
                        else:
                            # Pass the custom failed_dir path
                            failed_conversions_dir = str(output_path / "failed_conversions")
                            try:
                                success, result = convert_hevc_to_h264(
                                    str(file_path),
                                    failed_dir_path=failed_conversions_dir
                                )
                                if success:
                                    log_local("  ✓ Video ready (H.264 kept lossless when possible)")
                                    # Replace original with converted file
                                    try:
                                        os.remove(str(file_path))
                                        os.rename(result, str(file_path))
                                        # CRITICAL: Set timestamps AFTER file replacement
                                        set_file_timestamps(str(file_path), date_obj_local)
                                        log_local("  ✓ Set file timestamps")
                                    except Exception as rename_error:
                                        log_local(f"  ⚠ Could not replace original: {rename_error}")
                                        # If replacement failed but conversion succeeded, still set timestamps on original
                                        set_file_timestamps(str(file_path), date_obj_local)
                                else:
                                    log_local(f"  ⚠ Conversion failed: {result}")
                                    # Don't count as error - file is still downloaded in original format
                                    # Set timestamps on original file
                                    set_file_timestamps(str(file_path), date_obj_local)
                            except Exception as conversion_error:
                                log_local(f"  ⚠ Conversion error: {conversion_error}")
                                # Ensure timestamps are set even if conversion crashes
                                set_file_timestamps(str(file_path), date_obj_local)

                        # Try to set video metadata - use ffmpeg first for better compatibility, then mutagen
                        metadata_set = False

                        # Try ffmpeg first (sets standard creation_time metadata)
                        try:
                            if set_video_metadata_ffmpeg(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                log_local("  ✓ Set video metadata (ffmpeg)")
                                metadata_set = True
                        except Exception as ffmpeg_error:
                            logging.debug(f"ffmpeg metadata setting failed: {ffmpeg_error}")

                        # Fall back to PyAV remux (bundled; writes Apple-readable GPS)
                        if not metadata_set and HAS_PYAV:
                            try:
                                if set_video_metadata_pyav(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                    log_local("  ✓ Set video metadata (PyAV)")
                                    metadata_set = True
                            except Exception as pyav_error:
                                logging.debug(f"PyAV metadata setting failed: {pyav_error}")

                        # Last resort: mutagen (Apple software can't read its GPS atoms)
                        if not metadata_set and HAS_MUTAGEN:
                            try:
                                if set_video_metadata(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                    log_local("  ✓ Set video metadata (mutagen)")
                                    metadata_set = True
                                    if latitude is not None and longitude is not None:
                                        log_local("  ⚠ Location saved in a format Apple Photos can't read")
                            except Exception as metadata_error:
                                log_local(f"  ⚠ Metadata error: {metadata_error}")

                        if not metadata_set:
                            log_local("  ℹ Video downloaded")

                    # ALWAYS set file timestamps as final step for any media type
                    # This ensures the creation/modification date is correct even if other metadata fails
                    try:
                        set_file_timestamps(str(file_path), date_obj_local)
                        log_local("  ✓ File date set correctly")
                    except Exception as timestamp_error:
                        log_local(f"  ⚠ Failed to set file timestamps: {timestamp_error}")

                    # Validate the downloaded file
                    try:
                        if not validate_downloaded_file(str(file_path)):
                            log_local("  ⚠ Downloaded file is corrupted or incomplete")
                            return logs, False, True
                    except Exception as validation_error:
                        log_local(f"  ⚠ Validation error: {validation_error}")

                    return logs, True, False

                else:
                    log_local("  ✗ Download failed")
                    return logs, False, True
            
            else:
                # File was skipped - check and update metadata if needed
                log_local("  📋 Checking existing file metadata...")
                metadata_updated = False
                
                # Set metadata based on file type
                if media_type == "Image" and extension.lower() in ['.jpg', '.jpeg']:
                    if HAS_PIEXIF:
                        try:
                            # Check if EXIF update is needed by attempting to set
                            # The function returns True if metadata was written
                            if set_image_exif_metadata(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                log_local("  ✓ Updated EXIF metadata")
                                metadata_updated = True
                            else:
                                log_local("  ⚠ EXIF metadata not written (damaged/truncated or not a real JPEG), file left unchanged")
                        except Exception as exif_error:
                            log_local(f"  ⚠ EXIF metadata error: {exif_error}")
                    else:
                        log_local("  ℹ EXIF not available (piexif not installed)")
                elif media_type == "Video":
                    # Set video metadata - try ffmpeg first, then mutagen
                    video_metadata_set = False
                    
                    try:
                        if set_video_metadata_ffmpeg(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                            log_local("  ✓ Updated video metadata (ffmpeg)")
                            video_metadata_set = True
                            metadata_updated = True
                    except Exception as ffmpeg_error:
                        logging.debug(f"ffmpeg metadata setting failed: {ffmpeg_error}")

                    if not video_metadata_set and HAS_PYAV:
                        try:
                            if set_video_metadata_pyav(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                log_local("  ✓ Updated video metadata (PyAV)")
                                video_metadata_set = True
                                metadata_updated = True
                        except Exception as pyav_error:
                            logging.debug(f"PyAV metadata setting failed: {pyav_error}")

                    if not video_metadata_set and HAS_MUTAGEN:
                        try:
                            if set_video_metadata(str(file_path), date_obj_local, latitude, longitude, tz_offset):
                                log_local("  ✓ Updated video metadata (mutagen)")
                                video_metadata_set = True
                                metadata_updated = True
                                if latitude is not None and longitude is not None:
                                    log_local("  ⚠ Location saved in a format Apple Photos can't read")
                        except Exception as metadata_error:
                            log_local(f"  ⚠ Metadata error: {metadata_error}")
                    
                    if not video_metadata_set:
                        log_local("  ℹ Video metadata not updated")
                
                # Check and set file timestamps
                try:
                    current_mtime = os.path.getmtime(str(file_path))
                    expected_mtime = date_obj_local.timestamp()
                    # Only update if timestamp differs by more than 1 second
                    if abs(current_mtime - expected_mtime) > 1:
                        set_file_timestamps(str(file_path), date_obj_local)
                        log_local("  ✓ Updated file timestamps")
                        metadata_updated = True
                    else:
                        log_local("  ℹ File timestamps already correct")
                except Exception as timestamp_error:
                    log_local(f"  ⚠ Failed to check/set file timestamps: {timestamp_error}")
                
                if not metadata_updated:
                    log_local("  ✓ All metadata already correct")
                
                # File skip counts as success
                return logs, True, False

        except Exception as item_error:
            log_local(f"  ✗ Error processing item: {item_error}")
            logging.error(f"Error processing item {idx}: {item_error}", exc_info=True)
            return logs, False, True

    def download_thread(self, json_file, output_dir):
        """Download process running in separate thread."""
        try:
            # Create output directory
            output_path = Path(output_dir)
            output_path.mkdir(parents=True, exist_ok=True)
            
            # Load JSON
            self.log(f"Loading JSON from: {json_file}")
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            # Get media items
            media_items = data.get("Saved Media", [])
            total = len(media_items)
            self.log(f"Found {total} media items to download\n")
            
            if total == 0:
                self.log("⚠ No media items found in JSON file")
                self.download_complete()
                return
            
            # Clean up temp files if resume mode is enabled
            if self.skip_existing.get():
                self.log("🔄 Resume mode enabled - checking for existing files")
                self.cleanup_temp_files(output_path)
            
            # Log timezone settings
            if self.use_gps_tz.get():
                self.log("🌍 Timezone mode: Using GPS coordinates (falls back to system timezone)")
            else:
                self.log("🌍 Timezone mode: Using system/fallback timezone")
            
            # Log overlay mode
            overlay_mode = self.overlay_mode.get()
            overlay_labels = {
                "merge": "With overlay only",
                "original": "Original only (no overlay)",
                "both": "Both versions (original + overlay)"
            }
            self.log(f"🖼 Overlay mode: {overlay_labels.get(overlay_mode, overlay_mode)}")
            
            # Process each item
            success_count = 0
            skipped_count = 0
            error_count = 0
            has_started_downloading = False

            max_retries = self.max_retries.get()
            max_workers = max(1, min(self.max_threads.get(), total))
            self.log(f"Using {max_workers} download thread(s)\n")

            items_iter = iter(enumerate(media_items, 1))
            futures = {}
            completed_count = 0
            stop_logged = False
            executor = None

            def submit_next():
                try:
                    idx, item = next(items_iter)
                except StopIteration:
                    return False

                future = executor.submit(
                    self.process_media_item,
                    idx,
                    total,
                    item,
                    output_path,
                    max_retries
                )
                futures[future] = idx
                return True

            executor = ThreadPoolExecutor(max_workers=max_workers)
            try:
                while len(futures) < max_workers and submit_next():
                    pass

                while futures:
                    # Use timeout to prevent indefinite blocking
                    done, _ = wait(futures, return_when=FIRST_COMPLETED, timeout=1.0)
                    
                    # Check stop flag even if no tasks completed
                    if self.stop_download and not done:
                        if not stop_logged:
                            self.log("\n⚠ Download stopped by user")
                            stop_logged = True
                        # Cancel all remaining futures
                        for pending_future in list(futures.keys()):
                            pending_future.cancel()
                        break
                    
                    for future in done:
                        idx = futures.pop(future)
                        completed_count += 1

                        try:
                            logs, success, error = future.result()
                        except Exception as item_error:
                            logs = [
                                f"[{idx}/{total}] Processing...",
                                f"  ✗ Error processing item: {item_error}"
                            ]
                            logging.error(f"Error processing item {idx}: {item_error}", exc_info=True)
                            success = False
                            error = True

                        for line in logs:
                            self.log(line)

                        # Check if this was a skip or actual download
                        was_skipped = any("⏭ Skipped" in line for line in logs)
                        
                        if success:
                            if was_skipped:
                                skipped_count += 1
                            else:
                                # Actual download occurred
                                if not has_started_downloading:
                                    has_started_downloading = True
                                    # Switch UI to downloading state
                                    self.download_btn.config(text="⬇ Downloading...")
                            success_count += 1
                        if error:
                            error_count += 1

                        # Update progress with detailed status
                        downloaded_count = success_count - skipped_count
                        is_resume = self.skip_existing.get()
                        
                        # Only show "Validating" status if we are in resume mode AND haven't started downloading yet
                        show_validating_status = is_resume and not has_started_downloading

                        if show_validating_status:
                            # Show detailed breakdown in resume mode
                            self.status_label.config(
                                text=f"✓ Validated: {completed_count}/{total} | ⬇ New: {downloaded_count} | ⏭ Skipped: {skipped_count} | ✗ Failed: {error_count}",
                                foreground="#00d2d3"
                            )
                        
                        self.update_progress(completed_count, total, is_resume_mode=show_validating_status)
                        self.log("")  # Empty line

                        if self.stop_download and not stop_logged:
                            self.log("\n⚠ Download stopped by user")
                            stop_logged = True

                    if self.stop_download:
                        # Cancel all remaining futures
                        for pending_future in list(futures.keys()):
                            pending_future.cancel()
                        break  # Exit the loop immediately

                    while len(futures) < max_workers and submit_next():
                        pass
            finally:
                # Shutdown executor without waiting for running tasks when stopped
                if self.stop_download:
                    # Try to use cancel_futures if available (Python 3.9+)
                    try:
                        executor.shutdown(wait=False, cancel_futures=True)
                    except TypeError:
                        # Older Python versions don't have cancel_futures parameter
                        executor.shutdown(wait=False)
                    self.log("⚡ Forcefully stopped - some tasks cancelled")
                else:
                    executor.shutdown(wait=True)
            
            # Final summary
            downloaded_count = success_count - skipped_count
            self.log("=" * 50)
            self.log("Download Complete!")
            if self.skip_existing.get():
                self.log(f"Downloaded: {downloaded_count}")
                self.log(f"Skipped: {skipped_count}")
            else:
                self.log(f"Success: {success_count}")
            self.log(f"Failed: {error_count}")
            self.log(f"Total: {total}")
            self.log(f"Output: {output_dir}")
            self.log("=" * 50)
            
            if not self.stop_download:
                if self.skip_existing.get():
                    messagebox.showinfo("Complete", 
                                       f"Downloaded {downloaded_count} files\n"
                                       f"Skipped {skipped_count} existing files\n"
                                       f"Failed {error_count} files\n"
                                       f"Output: {output_dir}")
                else:
                    messagebox.showinfo("Complete", 
                                       f"Downloaded {success_count} of {total} files\n"
                                       f"Output: {output_dir}")
            
        except Exception as e:
            self.log(f"\n✗ Error: {str(e)}")
            self.show_unexpected_error(str(e))
        
        finally:
            self.download_complete()
    
    def download_complete(self):
        """Reset UI after download or local-processing completes."""
        self.is_downloading = False
        if self.is_local_mode:
            btn_text = ("Process Chat Media" if self.mode.get() == "chatmedia"
                        else "Process Local Files")
            self.download_btn.config(state=tk.NORMAL, text=btn_text)
            if self.stop_download:
                self.status_label.config(text="⚠ Processing stopped", foreground="#f39c12")
            else:
                self.status_label.config(text="✅ Processing complete", foreground="#27ae60")
        else:
            self.download_btn.config(state=tk.NORMAL, text="Start Download")
            if self.stop_download:
                self.status_label.config(text="⚠ Download stopped", foreground="#f39c12")
            else:
                self.status_label.config(text="✅ Download complete", foreground="#27ae60")
        self.stop_btn.config(state=tk.DISABLED, text="⏹ Stop")
        self._wizard_refresh()
    
    def on_closing(self):
        """Handle application close event."""
        if self.is_downloading and not messagebox.askyesno(
                "Still working",
                "Your files are still being processed. Close the app and stop?",
                icon="warning", default="no"):
            return
        self._save_settings()

        # Stop any ongoing downloads
        if self.is_downloading:
            self.stop_download = True
            logging.info("Download stopped due to application close")

        # Destroy the window
        self.root.destroy()
        stop_running_tools()

    def _detect_tz_offset(self, main_files, memories_dir, json_items):
        """Infer the UTC offset Snapchat used when writing file mtimes."""
        json_by_day = {}
        for item in json_items:
            try:
                dt = datetime.strptime(item["Date"], "%Y-%m-%d %H:%M:%S UTC")
                day = item["Date"][:10]
                json_by_day.setdefault(day, []).append(dt.timestamp())
            except Exception:
                pass

        for fname in main_files[:20]:
            day = fname[:10]
            if day not in json_by_day:
                continue
            mtime = os.path.getmtime(os.path.join(memories_dir, fname))
            for offset_min in range(-14 * 60, 14 * 60 + 1, 15):
                utc_candidate = mtime + offset_min * 60
                for json_ts in json_by_day[day]:
                    if abs(utc_candidate - json_ts) <= 3:
                        return timedelta(minutes=offset_min)

        return timedelta(0)  # fallback: assume UTC

    def _maybe_extract_export_zips(self, root_dir):
        """Extract Snapchat export ZIPs found in root_dir before processing.

        When the user points the app at the folder of mydata~*.zip files
        as downloaded from Snapchat, merge-extract them all into
        root_dir/extracted (which then looks like one extracted export)
        and return that path. Returns root_dir unchanged when it holds no
        export ZIPs, or None if the user hit Stop mid-extraction.
        """
        unreadable = []
        zips = export_zip_utils.find_export_zips(root_dir, unreadable=unreadable)
        for name, reason in unreadable:
            self.log(f"⚠ Skipping ZIP that couldn't be opened: {name} ({reason})")
        if not zips:
            return root_dir
        dest = export_zip_utils.default_extract_root(root_dir)
        if export_zip_utils.extract_is_up_to_date(dest, zips):
            self.log(f"✓ Using existing extraction ({len(zips)} ZIPs unchanged)")
            self.log(f"📂 {dest}")
            self.log("")
            return dest
        size = export_zip_utils.format_size(export_zip_utils.total_zip_size(zips))
        self.log(f"📦 Found {len(zips)} Snapchat export ZIP(s) ({size})")
        self.log(f"📂 Extracting to: {dest}")
        self.log("   (already-extracted files are skipped, so this is resumable)")
        stats = export_zip_utils.extract_export_zips(
            zips, dest,
            log=self.log,
            progress=self.update_progress,
            stop_check=lambda: self.stop_download,
        )
        if stats["aborted"]:
            self.log("⚠ Extraction stopped — run again to resume where it left off")
            return None
        summary = f"✓ Extraction done: {stats['extracted']:,} extracted"
        if stats["skipped"]:
            summary += f", {stats['skipped']:,} already present"
        if stats["errors"]:
            summary += f", {stats['errors']:,} errors (see debug.log)"
        self.log(summary)
        self.log("")
        return dest

    def process_local_files_thread(self, json_file, memories_root, output_dir):
        """Apply JSON metadata to already-downloaded local memory files."""
        try:
            output_path = Path(output_dir)
            output_path.mkdir(parents=True, exist_ok=True)

            extract_root = self._maybe_extract_export_zips(memories_root)
            if extract_root is None:
                self.download_complete()
                return
            memories_root = extract_root

            self.log(f"Loading JSON: {json_file}")
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            json_items = data.get("Saved Media", [])
            self.log(f"JSON contains {len(json_items):,} total entries")

            memories_folders = find_memories_files(memories_root)
            if not memories_folders:
                self.log(f"⚠ No memories folders found under: {memories_root}")
                self.download_complete()
                return

            self.log(f"Found {len(memories_folders)} memories folder(s):")
            for mdir, files in memories_folders:
                self.log(f"  • {mdir}  ({len(files):,} files)")
            self.log("")

            # Index by every UUID we can pull from either URL. Snapchat exports
            # vary: some put the filename-UUID in sid, some in mid, and some
            # users have an empty Media Download Url entirely (issue #44) — in
            # which case we still want to match against Download Link.
            #
            # json_by_day handles the case where the export has no URLs at all
            # (issue #57): we can still pair each file to a JSON entry by the
            # YYYY-MM-DD prefix Snapchat writes into every filename, ordering
            # files within a day by their on-disk name and JSON entries by
            # capture time. When both counts match for a day, pairing by
            # ordinal preserves the exact JSON time/GPS rather than collapsing
            # to "midnight, no GPS".
            json_by_uuid = {}
            json_by_ts = {}
            json_by_day = {}
            uuid_param_re = re.compile(
                r"[?&](?:sid|mid)=([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
            )
            for json_idx, item in enumerate(json_items):
                item["_json_idx"] = json_idx
                for url_key in ("Media Download Url", "Download Link"):
                    url = item.get(url_key, "")
                    if not url:
                        continue
                    for uuid_match in uuid_param_re.findall(url):
                        json_by_uuid.setdefault(uuid_match.upper(), item)
                try:
                    dt = datetime.strptime(item["Date"], "%Y-%m-%d %H:%M:%S UTC")
                    ts = int(dt.timestamp())
                    # Several memories can share a second, so keep them all
                    json_by_ts.setdefault(ts, []).append(item)
                    json_by_day.setdefault(item["Date"][:10], []).append((dt, item))
                except Exception:
                    pass
            for day in json_by_day:
                json_by_day[day].sort(key=lambda t: t[0])
            self.log(
                f"UUID index: {len(json_by_uuid):,} | "
                f"timestamp index: {len(json_by_ts):,} | "
                f"day index: {len(json_by_day):,}"
            )

            # Snapchat caps a single snap at ~10s; longer recordings are
            # stored as a sequence of video entries exactly 10s apart at the
            # same Location (issues #47, #53). Collect those candidates now;
            # the stitch post-pass re-checks clip durations before joining,
            # so separate snaps that merely started close together stay apart.
            segment_groups = []
            entry_to_group = {}
            if self.stitch_segments_local.get():
                segment_groups = segment_utils.find_segment_groups(json_items)

                for gid, group in enumerate(segment_groups):
                    for vitem in group:
                        entry_to_group[vitem["_json_idx"]] = gid

                if segment_groups:
                    total_segments = sum(len(g) for g in segment_groups)
                    self.log(
                        f"🔗 Detected {len(segment_groups):,} multi-segment "
                        f"recording(s) covering {total_segments:,} clips — "
                        f"will stitch after processing"
                    )

            overlay_mode = self.overlay_mode.get()
            overlay_labels = {"merge": "With overlay only", "original": "Original only", "both": "Both versions"}
            self.log(f"🖼 Overlay mode: {overlay_labels.get(overlay_mode, overlay_mode)}")
            self.log("🌍 Timezone: GPS-based (fallback to system)" if self.use_gps_tz.get()
                     else "🌍 Timezone: System timezone")
            self.log("")

            grand_total = sum(len(files) for _, files in memories_folders)

            self.log("Detecting timezone offset from file timestamps…")
            tz_offset = timedelta(0)
            for mdir, files in memories_folders:
                if files:
                    off = self._detect_tz_offset(files, mdir, json_items)
                    if off.total_seconds() != 0:
                        tz_offset = off
                        break
            tz_hours = tz_offset.total_seconds() / 3600
            self.log(f"UTC offset: {'+' if tz_hours >= 0 else ''}{tz_hours:.2f}h\n")

            global_idx = 0
            total_success = 0
            total_skipped = 0
            total_error = 0
            total_matched = 0
            total_scof = 0
            multi = len(memories_folders) > 1
            # entry_to_output: json_idx -> (datetime, primary_output_path)
            # Captured per-file so the segment-stitch post-pass can pull the
            # right outputs back out in capture-time order.
            entry_to_output = {}
            # json_idx of entries already given to a file, so a burst of snaps
            # saved 1-3s apart can't all collapse onto the same entry.
            claimed_entries = set()

            for folder_num, (memories_dir, main_files) in enumerate(memories_folders, 1):
                if self.stop_download:
                    break

                if multi:
                    label = os.path.relpath(memories_dir, memories_root)
                    self.log(f"━━━ [{folder_num}/{len(memories_folders)}] {label} "
                             f"({len(main_files):,} files) ━━━")

                dir_files = os.listdir(memories_dir)
                overlay_map = {}
                for fname in dir_files:
                    if "-overlay" in fname:
                        base = re.sub(r"-overlay\.[^.]+$", "", fname)
                        overlay_map[base] = fname

                # Pre-compute each file's ordinal within its YYYY-MM-DD bucket
                # so the day-pairing fallback below can map an unmatched file
                # to a JSON entry deterministically (issue #57).
                files_by_day = {}
                for f in main_files:
                    files_by_day.setdefault(f[:10], []).append(f)
                file_day_ordinal = {}
                for day, flist in files_by_day.items():
                    for i, f in enumerate(flist):
                        file_day_ordinal[f] = (day, i, len(flist))

                folder_success = 0
                folder_matched = 0

                for fname in main_files:
                    if self.stop_download:
                        self.log("\n⚠ Stopped by user")
                        break

                    global_idx += 1
                    file_path = os.path.join(memories_dir, fname)

                    base = re.sub(r"-main\.[^.]+$", "", fname)
                    overlay_fname = overlay_map.get(base)
                    overlay_path = os.path.join(memories_dir, overlay_fname) if overlay_fname else None

                    # 1st-gen Spectacles overlays aren't images (issue #17):
                    # keep a copy aside and treat the video as overlay-free.
                    scof_note = None
                    if (overlay_path and overlay_mode in ("merge", "both")
                            and zip_utils.is_scof_overlay(overlay_path)):
                        aside = zip_utils.set_aside_overlay(overlay_path, output_path)
                        total_scof += 1
                        scof_note = ("  ℹ Spectacles overlay can't be merged — keeping original"
                                     + (f" (overlay copied to {zip_utils.UNSUPPORTED_OVERLAY_DIR}/)"
                                        if aside else ""))
                        overlay_path = None

                    raw_mtime = os.path.getmtime(file_path)

                    uuid_part = re.sub(r"^\d{4}-\d{2}-\d{2}_", "", base).upper()
                    json_entry = json_by_uuid.get(uuid_part)
                    if json_entry is not None:
                        claimed_entries.add(json_entry["_json_idx"])
                    else:
                        # Nearest unclaimed entry of the same media type —
                        # scanning from -3s used to grab the wrong neighbour
                        # (e.g. a photo 1s earlier) and break stitching.
                        utc_ts = int(raw_mtime + tz_offset.total_seconds())
                        json_entry = segment_utils.pick_json_entry(
                            json_by_ts, utc_ts,
                            segment_utils.media_type_for(fname), claimed_entries,
                        )

                    # Day-pairing fallback (issue #57): the export's URL fields
                    # may be empty, and ZIP extraction may have stomped mtimes,
                    # so neither UUID nor timestamp matches. If the file count
                    # for this day matches the JSON entry count, pair by
                    # ordinal — gives the correct date+time+GPS rather than
                    # midnight UTC with no location. When counts differ but
                    # the day has exactly one JSON entry, use it.
                    if json_entry is None:
                        day_info = file_day_ordinal.get(fname)
                        if day_info is not None:
                            day, ordinal, file_count = day_info
                            day_entries = json_by_day.get(day, [])
                            if len(day_entries) == file_count:
                                json_entry = day_entries[ordinal][1]
                            elif len(day_entries) == 1:
                                json_entry = day_entries[0][1]

                    if json_entry:
                        total_matched += 1
                        folder_matched += 1
                        try:
                            utc_mtime = datetime.strptime(json_entry["Date"], "%Y-%m-%d %H:%M:%S UTC")
                        except Exception:
                            utc_mtime = datetime.utcfromtimestamp(raw_mtime + tz_offset.total_seconds())
                    else:
                        fname_date_prefix = re.match(r"(\d{4}-\d{2}-\d{2})", fname)
                        if fname_date_prefix:
                            try:
                                utc_mtime = datetime.strptime(fname_date_prefix.group(1), "%Y-%m-%d")
                            except Exception:
                                utc_mtime = datetime.utcfromtimestamp(raw_mtime + tz_offset.total_seconds())
                        else:
                            utc_mtime = datetime.utcfromtimestamp(raw_mtime + tz_offset.total_seconds())

                    if self.skip_existing_local.get():
                        ext = os.path.splitext(fname)[1].lower()
                        try:
                            date_obj_utc_skip = utc_mtime.replace(tzinfo=timezone.utc)
                            force_sys = not self.use_gps_tz.get()
                            lat_skip, lon_skip = parse_location(json_entry.get("Location", "")) if json_entry else (None, None)
                            local_dt_skip, _, _ = snap_utils.convert_to_local_timezone(
                                date_obj_utc_skip, lat_skip, lon_skip, force_system_tz=force_sys
                            )
                            date_str_preview = local_dt_skip.strftime("%Y%m%d_%H%M%S")
                        except Exception:
                            local_dt_skip = utc_mtime
                            date_str_preview = utc_mtime.strftime("%Y%m%d_%H%M%S")

                        # Build the full set of outputs this file would produce
                        # for the current overlay mode and only skip when ALL of
                        # them exist — previously a half-finished "both" run
                        # left an _original missing and was still skipped.
                        overlay_mode_skip = self.overlay_mode.get()
                        has_overlay_skip = bool(overlay_path and os.path.exists(overlay_path))
                        expected = [f"{date_str_preview}_{global_idx}{ext}"]
                        if has_overlay_skip and overlay_mode_skip == "both":
                            expected.append(f"{date_str_preview}_{global_idx}_original{ext}")

                        # Check the Year/Month/Day folder (current behavior) as well as
                        # the flat root (files placed before this folder structure existed)
                        media_output_dir_skip = get_memory_output_dir(output_path, local_dt_skip, create=False)
                        if all(
                            (media_output_dir_skip / n).exists() or (output_path / n).exists()
                            for n in expected
                        ):
                            self.log(
                                f"[{global_idx}/{grand_total}] ↷ Skipped "
                                f"(already exists: {expected[0]})",
                                refresh=(global_idx % 25 == 0 or global_idx == grand_total),
                            )
                            total_skipped += 1
                            folder_success += 1
                            self.update_progress(global_idx, grand_total, is_resume_mode=False)
                            continue

                    logs, success, error, primary_out = self._process_local_file(
                        global_idx, grand_total, fname, file_path, overlay_path,
                        json_entry, utc_mtime, output_path,
                    )
                    if scof_note:
                        logs.insert(1, scof_note)

                    for line in logs:
                        self.log(line)

                    if success:
                        total_success += 1
                        folder_success += 1
                    if error:
                        total_error += 1

                    # Remember this video's primary output so the stitch
                    # post-pass can find it. Only videos with a JSON match
                    # participate in stitching.
                    if (primary_out and json_entry is not None
                        and os.path.splitext(primary_out)[1].lower()
                            in (".mp4", ".mov", ".m4v", ".avi", ".mkv")
                        and json_entry["_json_idx"] in entry_to_group):
                        entry_to_output[json_entry["_json_idx"]] = (
                            datetime.strptime(json_entry["Date"], "%Y-%m-%d %H:%M:%S UTC"),
                            primary_out,
                        )

                    self.update_progress(global_idx, grand_total, is_resume_mode=False)
                    self.log("")

                if multi:
                    self.log(f"  ✓ Folder done: {folder_success}/{len(main_files)} "
                             f"processed, {folder_matched}/{len(main_files)} matched\n")

            total_stitched = 0
            total_stitch_failed = 0
            if segment_groups and not self.stop_download:
                self.log("━━━ Stitching multi-segment videos ━━━")
                # Build the list of runs to join. A candidate group is split
                # wherever a segment wasn't produced (missing from the export)
                # or a clip's real length doesn't fit a 10s segment — e.g.
                # two separate 20s snaps saved 9s apart must stay separate.
                runs = []
                for group in segment_groups:
                    pieces = []
                    for vitem in sorted(group, key=lambda v: v["Date"]):
                        out = entry_to_output.get(vitem["_json_idx"])
                        if out is None:
                            pieces.append(None)
                        else:
                            pieces.append((out[0], out[1], vitem))
                    chunk = []
                    for piece in pieces + [None]:
                        if piece is not None:
                            chunk.append(piece)
                            continue
                        if len(chunk) > 1:
                            parts = [(dt, zip_utils.probe_duration(path), (dt, path, vitem))
                                     for dt, path, vitem in chunk]
                            runs.extend(segment_utils.split_runs(parts))
                        chunk = []
                candidates = sum(len(g) for g in segment_groups)
                joined_clips = sum(len(r) for r in runs)
                self.log(f"{len(runs):,} recording(s) to join from {joined_clips:,} clips "
                         f"({candidates - joined_clips:,} candidate clip(s) left as-is: "
                         f"missing from export or not a 10s segment)")

                for gid, run in enumerate(runs, 1):
                    if self.stop_download:
                        break
                    segment_paths = [p[1] for p in run]
                    first_dt, first_path, first_entry = run[0]
                    out_dir = Path(os.path.dirname(first_path))
                    ext = os.path.splitext(first_path)[1].lower()
                    stem = Path(first_path).stem
                    joined_path = out_dir / f"{stem}_joined{ext}"
                    counter = 1
                    while joined_path.exists():
                        joined_path = out_dir / f"{stem}_joined_{counter}{ext}"
                        counter += 1

                    self.log(
                        f"[{gid}/{len(runs)}] Joining "
                        f"{len(segment_paths)} segments → {joined_path.name}"
                    )
                    self.log("  from: " + ", ".join(os.path.basename(p) for p in segment_paths))
                    ok, result = zip_utils.concat_video_segments(segment_paths, str(joined_path))
                    if ok:
                        # Re-apply metadata to the joined file using the first
                        # segment's date/GPS (the whole recording starts then).
                        try:
                            entry = first_entry
                            date_obj_utc = parse_date(entry["Date"])
                            latitude, longitude = parse_location(entry.get("Location", ""))
                            force_sys = not self.use_gps_tz.get()
                            local_dt, _, tz_off_str = snap_utils.convert_to_local_timezone(
                                date_obj_utc, latitude, longitude, force_system_tz=force_sys
                            )
                            _apply_file_metadata(
                                str(joined_path), True, local_dt,
                                latitude, longitude, tz_off_str, lambda m: None
                            )
                        except Exception as meta_err:
                            logging.warning(f"Joined metadata failed: {meta_err}")

                        # The individual clips are kept next to the joined
                        # file, so nothing from the export is ever lost.
                        total_stitched += 1
                        self.log(f"  ✓ Stitched → {joined_path.name}")
                    else:
                        total_stitch_failed += 1
                        self.log(f"  ✗ Stitch failed: {result}")
                self.log("")

            self.log("=" * 50)
            self.log("Processing Complete!")
            if multi:
                self.log(f"Folders:          {len(memories_folders)}")
            self.log(f"Files processed:  {total_success} / {grand_total}")
            if total_skipped:
                self.log(f"Skipped:          {total_skipped}")
            self.log(f"Metadata matched: {total_matched} / {grand_total}")
            self.log(f"Failed:           {total_error}")
            if total_stitched or total_stitch_failed:
                self.log(
                    f"Stitched videos:  {total_stitched}"
                    + (f" ({total_stitch_failed} failed)" if total_stitch_failed else "")
                )
            if total_scof:
                self.log(f"Spectacles videos kept without overlay: {total_scof} "
                         f"(overlays copied to {zip_utils.UNSUPPORTED_OVERLAY_DIR}/)")
            self.log(f"Output:           {output_dir}")
            self.log("=" * 50)

            if not self.stop_download:
                messagebox.showinfo(
                    "Complete",
                    (f"{len(memories_folders)} folders\n" if multi else "")
                    + f"Processed {total_success} of {grand_total} files\n"
                    + (f"Skipped: {total_skipped}\n" if total_skipped else "")
                    + f"Metadata matched: {total_matched}\n"
                    + f"Failed: {total_error}\n"
                    + f"Output: {output_dir}",
                )

        except Exception as exc:
            self.log(f"\n✗ Error: {exc}")
            logging.error("process_local_files_thread error", exc_info=True)
            self.show_unexpected_error(exc)
        finally:
            self.download_complete()

    def process_chat_media_thread(self, chat_media_dir, output_dir):
        """Merge captions and fix metadata for a chat_media export folder."""
        try:
            output_path = Path(output_dir)
            output_path.mkdir(parents=True, exist_ok=True)

            extract_root = self._maybe_extract_export_zips(chat_media_dir)
            if extract_root is None:
                self.download_complete()
                return
            if extract_root != chat_media_dir:
                extracted_chat = os.path.join(extract_root, "chat_media")
                if os.path.isdir(extracted_chat):
                    chat_media_dir = extracted_chat
                else:
                    self.log("⚠ The export ZIPs contain no chat_media folder")
                    self.download_complete()
                    return

            self.log(f"Scanning chat media folder: {chat_media_dir}")
            scan = chat_media_utils.scan_chat_media(chat_media_dir)
            standalone = scan["standalone"]
            zip_by_date = scan["zip_by_date"]
            n_zip_media = sum(len(k.get("media", [])) for k in zip_by_date.values())
            n_overlays = sum(len(k.get("overlay", [])) for k in zip_by_date.values())
            total = len(standalone) + n_zip_media

            self.log(f"Found {len(standalone):,} direct chat media files, "
                     f"{n_zip_media:,} snap bundles ({n_overlays:,} caption overlays)")
            if scan["unreadable"]:
                self.log(f"⚠ {len(scan['unreadable'])} file(s) are in an unreadable format "
                         f"and will be skipped:")
                for r in scan["unreadable"]:
                    self.log(f"    • {r['fname']}")
            if scan["unrecognized"]:
                self.log(f"ℹ {len(scan['unrecognized'])} file(s) with unrecognized names "
                         f"will be skipped")
            if total == 0:
                self.log("⚠ No processable chat media found")
                self.download_complete()
                return

            # Chat/snap history gives exact timestamps + senders when present
            json_dir = chat_media_utils.find_export_json_dir(chat_media_dir)
            if json_dir:
                self.log(f"✓ Found export JSON folder: {json_dir}")
            else:
                self.log("ℹ No json/chat_history.json found near the chat_media folder — "
                         "falling back to embedded video timestamps, the export's file "
                         "times, then filename dates")
            index = chat_media_utils.build_chat_index(json_dir)

            if index is not None:
                # File times in the zip are zone-less; measure the offset from
                # the history instead of assuming this machine's time zone.
                all_media = list(standalone) + [
                    r for k in zip_by_date.values() for r in k.get("media", [])]
                shifts = chat_media_utils.calibrate_time_offsets(all_media, index)
                if shifts:
                    shown = ", ".join(f"{s / 3600:+g}h" for s in shifts)
                    self.log(f"🕒 Export file-time offset(s) detected from history: {shown}")
                else:
                    self.log("ℹ Could not measure the export file-time offset — "
                             "assuming it matches this computer's time zone")
            direct, via_snap = chat_media_utils.match_standalone(standalone, index)
            claimed = chat_media_utils.collect_claimed_ids(standalone)
            zip_matched = chat_media_utils.match_zip_groups(zip_by_date, index, claimed)
            if index is not None:
                self.log(f"🔗 Matched to chat history: {direct:,} direct, "
                         f"{via_snap:,} via snap history, {zip_matched:,} snap bundles")

            # Conversation folders need the export's history to know which
            # thread a file came from; without it everything would land in a
            # single "Unsorted" folder, which is worse than staying flat.
            group_folders = self.group_by_conversation.get()
            if group_folders and index is None:
                group_folders = False
                self.log("ℹ Grouping by conversation needs the export's json/ history — "
                         "saving all files to one folder instead")
            elif group_folders:
                self.log("📁 Grouping into one folder per conversation / group chat")

            self.log(f"🖼 Overlay mode: {self.overlay_mode.get()}")
            self.log("🌍 Timezone: system (chat media has no GPS data)")
            self.log("")

            idx = 0
            success = 0
            skipped = 0
            errors = 0

            # Direct sends first (no overlays possible)
            for record in standalone:
                if self.stop_download:
                    break
                idx += 1
                logs, ok, was_skipped = self._process_chat_media_item(
                    idx, total, record, None, output_path, group_folders)
                for line in logs:
                    self.log(line)
                if was_skipped:
                    skipped += 1
                elif ok:
                    success += 1
                else:
                    errors += 1
                self.update_progress(idx, total)

            # Snap bundles: pair captions with their media per date
            unmatched_overlays = []
            for day in sorted(zip_by_date):
                if self.stop_download:
                    break
                kinds = zip_by_date[day]
                pair_logs = []
                pairs, leftover = chat_media_utils.pair_overlays(
                    kinds, log_fn=pair_logs.append)
                unmatched_overlays.extend(leftover)

                sidecars = kinds.get("metadata", [])
                publisher = None
                for sc in sidecars:
                    meta = chat_media_utils.parse_metadata_sidecar(sc["path"])
                    if meta and meta.get("publisher_formal_name"):
                        publisher = meta["publisher_formal_name"]

                first_of_day = True
                for media_record, overlay_record in pairs:
                    if self.stop_download:
                        break
                    idx += 1
                    logs, ok, was_skipped = self._process_chat_media_item(
                        idx, total, media_record, overlay_record, output_path,
                        group_folders)
                    if first_of_day:
                        logs[1:1] = ["  " + line.strip() for line in pair_logs]
                        if publisher:
                            logs.insert(1, f"  📰 Publisher content: {publisher}")
                        first_of_day = False
                    for line in logs:
                        self.log(line)
                    if was_skipped:
                        skipped += 1
                    elif ok:
                        success += 1
                    else:
                        errors += 1
                    self.update_progress(idx, total)

            if self.stop_download:
                self.log("\n⚠ Stopped by user")

            # Preserve captions we could not attach to any media
            if unmatched_overlays and not self.stop_download:
                unmatched_dir = output_path / "unmatched_overlays"
                unmatched_dir.mkdir(exist_ok=True)
                for ov in unmatched_overlays:
                    try:
                        copy_file(ov["path"], unmatched_dir / ov["fname"])
                    except Exception:
                        pass
                self.log(f"\nℹ {len(unmatched_overlays)} caption overlay(s) could not be "
                         f"paired to media — copied to {unmatched_dir}")

            self.log("")
            self.log("━" * 40)
            self.log(f"✓ Processed: {success:,}   ⏭ Skipped: {skipped:,}   ✗ Errors: {errors:,}")

            if group_folders and not self.stop_download:
                counts = {}
                all_records = list(standalone)
                for kinds in zip_by_date.values():
                    all_records.extend(kinds.get("media", []))
                for record in all_records:
                    folders = [chat_media_utils.conversation_folder(record)]
                    folders += chat_media_utils.extra_conversation_folders(record)
                    for folder in folders:
                        counts[folder] = counts.get(folder, 0) + 1
                unsorted_n = counts.pop(chat_media_utils.UNSORTED_FOLDER, 0)
                self.log(f"📁 {len(counts):,} conversation folder(s):")
                for folder, count in sorted(counts.items(), key=lambda kv: -kv[1]):
                    self.log(f"    • {folder} — {count:,} file(s)")
                if unsorted_n:
                    self.log(f"    • {chat_media_utils.UNSORTED_FOLDER} — {unsorted_n:,} "
                             f"file(s) that matched no conversation")

            self.log(f"Output: {output_path}")

        except Exception as exc:
            self.log(f"✗ Chat media processing failed: {exc}")
            logging.error(f"process_chat_media_thread: {exc}", exc_info=True)
        finally:
            self.download_complete()

    def _process_chat_media_item(self, idx, total, record, overlay_record, output_path,
                                 group_folders=False):
        """Process one chat media file: name by capture time, merge overlay,
        write metadata. Returns (log_lines, ok, was_skipped)."""
        logs = [f"[{idx}/{total}] {record['fname']}"]

        def log_local(msg):
            logs.append(msg)

        try:
            is_video = record["is_video"]
            ext = record["ext"]

            date_obj_utc, source = chat_media_utils.resolve_timestamp(record)
            log_local(f"  🕒 {date_obj_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC ({source})")

            match = record.get("match")
            if match is not None:
                sender = match.get("From", "?")
                conversation = match.get("_conversation") or ""
                if conversation and conversation != sender:
                    log_local(f"  💬 From {sender} in \"{conversation}\"")
                else:
                    log_local(f"  💬 From {sender}")

            # Chat media never has GPS — always use the system timezone.
            try:
                local_dt, tz_name, tz_off_str = snap_utils.convert_to_local_timezone(
                    date_obj_utc, None, None, force_system_tz=True
                )
            except Exception:
                local_dt = date_obj_utc
                tz_off_str = "+00:00"

            date_str = local_dt.strftime("%Y%m%d_%H%M%S")
            overlay_mode = self.overlay_mode.get()
            out_name = f"{date_str}_{idx}{ext}"

            dest_dir = output_path
            if group_folders:
                folder = chat_media_utils.conversation_folder(record)
                dest_dir = output_path / folder
                dest_dir.mkdir(parents=True, exist_ok=True)
                out_name = f"{folder}/{out_name}"

            out_file = str(dest_dir / f"{date_str}_{idx}{ext}")

            if self.skip_existing_local.get() and os.path.exists(out_file):
                log_local(f"  ⏭ Already exists → {out_name}")
                return logs, True, True

            overlay_path = overlay_record["path"] if overlay_record else None

            if (overlay_path and overlay_mode in ("merge", "both")
                    and zip_utils.is_scof_overlay(overlay_path)):
                # 1st-gen Spectacles overlay isn't an image (issue #17)
                aside = zip_utils.set_aside_overlay(overlay_path, output_path)
                log_local("  ℹ Spectacles overlay can't be merged — keeping original"
                          + (f" (overlay copied to {zip_utils.UNSUPPORTED_OVERLAY_DIR}/)"
                             if aside else ""))
                overlay_path = None

            if overlay_path and overlay_mode in ("merge", "both"):
                merged_is_video = is_video
                if is_video:
                    ok, result = merge_video_overlay(record["path"], overlay_path, out_file)
                else:
                    ok, result = merge_images(record["path"], overlay_path, out_file)
                    if ok and result != out_file:
                        # animated overlay: photo became a looping .mp4
                        out_file = result
                        out_name = os.path.basename(result) if not group_folders \
                            else f"{folder}/{os.path.basename(result)}"
                        merged_is_video = True

                if ok:
                    log_local(f"  ✓ Merged caption → {out_name}")
                    _apply_file_metadata(out_file, merged_is_video, local_dt, None, None,
                                         tz_off_str, log_local)
                else:
                    log_local(f"  ⚠ Merge failed ({result}), copying original instead")
                    _copy_file_with_metadata(record["path"], out_file, is_video, local_dt,
                                             None, None, tz_off_str, log_local)

                if overlay_mode == "both":
                    orig_name = f"{date_str}_{idx}_original{ext}"
                    orig_out = str(dest_dir / orig_name)
                    _copy_file_with_metadata(record["path"], orig_out, is_video, local_dt,
                                             None, None, tz_off_str, log_local)
                    log_local(f"  ✓ Saved original → {orig_name}")
            else:
                _copy_file_with_metadata(record["path"], out_file, is_video, local_dt,
                                         None, None, tz_off_str, log_local)
                log_local(f"  ✓ → {out_name}")

            # A snap sent to several conversations is filed under each one
            if group_folders:
                for extra in chat_media_utils.extra_conversation_folders(record):
                    extra_dir = output_path / extra
                    extra_dir.mkdir(parents=True, exist_ok=True)
                    for written in (out_file, str(dest_dir / f"{date_str}_{idx}_original{ext}")):
                        if os.path.exists(written):
                            copy_file(written, extra_dir / os.path.basename(written))
                    log_local(f"  ✓ Also sent to \"{extra}\" → copied")

            return logs, True, False

        except Exception as exc:
            logs.append(f"  ✗ Error: {exc}")
            logging.error(f"_process_chat_media_item {record['fname']}: {exc}", exc_info=True)
            return logs, False, False

    def _process_local_file(self, idx, total, fname, file_path, overlay_path,
                             json_entry, utc_mtime, output_path):
        """Copy one memory file to output_path with metadata applied."""
        logs = [f"[{idx}/{total}] {fname}"]

        def log_local(msg):
            logs.append(msg)

        try:
            ext = os.path.splitext(fname)[1].lower()
            is_video = ext in (".mp4", ".mov", ".m4v", ".avi", ".mkv")

            if json_entry:
                try:
                    date_obj_utc = parse_date(json_entry["Date"])
                except Exception:
                    date_obj_utc = utc_mtime.replace(tzinfo=timezone.utc)
                latitude, longitude = parse_location(json_entry.get("Location", ""))
                log_local(f"  ✓ JSON match: {json_entry['Date']}")
                if latitude is not None:
                    log_local(f"  📍 {latitude:.5f}, {longitude:.5f}")
                else:
                    log_local("  📍 No GPS in JSON entry")
            else:
                date_obj_utc = utc_mtime.replace(tzinfo=timezone.utc)
                latitude, longitude = None, None
                log_local(f"  ⚠ No JSON match — using file timestamp: "
                          f"{utc_mtime.strftime('%Y-%m-%d %H:%M:%S')} UTC")

            try:
                force_sys = not self.use_gps_tz.get()
                local_dt, tz_name, tz_off_str = snap_utils.convert_to_local_timezone(
                    date_obj_utc, latitude, longitude, force_system_tz=force_sys
                )
                log_local(f"  🌍 {tz_name} ({tz_off_str})")
            except Exception:
                local_dt = date_obj_utc
                tz_off_str = "+00:00"

            date_str = local_dt.strftime("%Y%m%d_%H%M%S")
            overlay_mode = self.overlay_mode.get()

            has_overlay = overlay_path and os.path.exists(overlay_path)
            primary_output = None

            # Sort into a Year/Month/Day folder under output_path
            media_output_dir = get_memory_output_dir(output_path, local_dt)

            if has_overlay and overlay_mode in ("merge", "both"):
                out_name = f"{date_str}_{idx}{ext}"
                out_file = str(media_output_dir / out_name)

                merged_is_video = is_video
                if is_video:
                    ok, result = merge_video_overlay(file_path, overlay_path, out_file)
                else:
                    ok, result = merge_images(file_path, overlay_path, out_file)
                    if ok and result != out_file:
                        # animated overlay: photo became a looping .mp4
                        out_file = result
                        out_name = os.path.basename(result)
                        merged_is_video = True

                if ok:
                    log_local(f"  ✓ Merged overlay → {out_name}")
                    _apply_file_metadata(result, merged_is_video, local_dt, latitude, longitude,
                                        tz_off_str, log_local)
                    primary_output = out_file
                else:
                    log_local(f"  ⚠ Merge failed ({result}), copying original instead")
                    out_file = str(media_output_dir / out_name)
                    _copy_file_with_metadata(file_path, out_file, is_video, local_dt,
                                             latitude, longitude, tz_off_str, log_local)
                    primary_output = out_file

                if overlay_mode == "both":
                    orig_name = f"{date_str}_{idx}_original{ext}"
                    orig_out = str(media_output_dir / orig_name)
                    _copy_file_with_metadata(file_path, orig_out, is_video, local_dt,
                                             latitude, longitude, tz_off_str, log_local)
                    log_local(f"  ✓ Saved original → {orig_name}")

            else:
                out_name = f"{date_str}_{idx}{ext}"
                out_file = str(media_output_dir / out_name)
                _copy_file_with_metadata(file_path, out_file, is_video, local_dt,
                                         latitude, longitude, tz_off_str, log_local)
                log_local(f"  ✓ → {out_name}")
                primary_output = out_file

            return logs, True, False, primary_output

        except Exception as exc:
            logs.append(f"  ✗ Error: {exc}")
            logging.error(f"_process_local_file {fname}: {exc}", exc_info=True)
            return logs, False, True, None

# Export folders that never hold memories
_NOT_MEMORIES = {"chat_media", "json", "html", "__MACOSX"}
# How far below the selected folder to look for memories
_MAX_SCAN_DEPTH = 5


def find_memories_files(root_dir):
    """Find the memories at or under root_dir, however the export is arranged.

    Folder names don't matter: an unzipped export can hold "memories 2" when
    Finder keeps both copies, or extra folder levels. A file that appears again
    with the same name and size (an export unzipped twice) is listed only once.

    Returns [(folder, sorted file names)], without folders that add nothing.
    """
    found = []
    seen = {}  # file name -> paths already listed

    def is_copy(name, path):
        others = seen.get(name)
        if not others:
            return False
        try:
            size = os.path.getsize(path)
            return any(os.path.getsize(other) == size for other in others)
        except OSError:
            return False

    root_dir = os.path.normpath(root_dir)
    base_depth = root_dir.rstrip(os.sep).count(os.sep)
    for folder, subfolders, files in os.walk(root_dir):
        depth = folder.rstrip(os.sep).count(os.sep) - base_depth
        subfolders[:] = [] if depth >= _MAX_SCAN_DEPTH else sorted(
            d for d in subfolders if d not in _NOT_MEMORIES and not d.startswith("."))
        names = []
        for name in sorted(filter(_is_main_media, files)):
            path = os.path.join(folder, name)
            if not is_copy(name, path):
                seen.setdefault(name, []).append(path)
                names.append(name)
        if names:
            found.append((folder, names))
    return found


def _apply_file_metadata(path, is_video, date_obj, lat, lon, tz_offset, log_fn):
    """Write EXIF / MP4 metadata and set file timestamps."""
    ext = os.path.splitext(path)[1].lower()
    if is_video:
        # Local Snapchat exports usually come as H.264 already. They are
        # remuxed losslessly; only HEVC/other codecs, or High-profile /
        # full-range H.264 when the user opted into iCloud compatibility
        # (iCloud's web uploader rejects those), are re-encoded (issue #14).
        if HAS_PYAV or check_ffmpeg():
            try:
                failed_dir = str(Path(path).parent / "failed_conversions")
                ok, result = convert_hevc_to_h264(path, output_path=path, failed_dir_path=failed_dir)
                if ok:
                    log_fn("    ✓ Video ready (H.264 kept lossless when possible)")
                else:
                    log_fn(f"    ⚠ Conversion failed: {result}")
            except Exception as exc:
                log_fn(f"    ⚠ Conversion error: {exc}")
        meta_set = False
        try:
            if set_video_metadata_ffmpeg(path, date_obj, lat, lon, tz_offset):
                log_fn("    ✓ Video metadata (ffmpeg)")
                meta_set = True
        except Exception:
            pass
        if not meta_set and HAS_PYAV:
            try:
                if set_video_metadata_pyav(path, date_obj, lat, lon, tz_offset):
                    log_fn("    ✓ Video metadata (PyAV)")
                    meta_set = True
            except Exception:
                pass
        if not meta_set and HAS_MUTAGEN:
            try:
                if set_video_metadata(path, date_obj, lat, lon, tz_offset):
                    log_fn("    ✓ Video metadata (mutagen)")
                    meta_set = True
                    if lat is not None and lon is not None:
                        log_fn("    ⚠ Location saved in a format Apple Photos can't read")
            except Exception as exc:
                log_fn(f"    ⚠ Metadata error: {exc}")
        if not meta_set:
            log_fn("    ℹ Video metadata not set")
    else:
        if HAS_PIEXIF and ext in (".jpg", ".jpeg"):
            try:
                if set_image_exif_metadata(path, date_obj, lat, lon, tz_offset):
                    log_fn("    ✓ EXIF metadata")
                else:
                    log_fn("    ⚠ EXIF metadata not written (damaged/truncated or not a real JPEG), file left unchanged")
            except Exception as exc:
                log_fn(f"    ⚠ EXIF error: {exc}")
    set_file_timestamps(path, date_obj)


def _copy_file_with_metadata(src, dst, is_video, date_obj, lat, lon, tz_offset, log_fn):
    """Copy src → dst and apply metadata."""
    copy_file(src, dst)
    _apply_file_metadata(dst, is_video, date_obj, lat, lon, tz_offset, log_fn)


# ==================== Main ====================

def _mark_as_running():
    """Let the Windows installer and uninstaller notice an open app (AppMutex
    in installer/windows.iss). Windows releases the mutex when the app exits."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "AllInOneSnapchatDownloaderRunning")


def main():
    """Main function to run the GUI."""
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        import self_test  # used by installer/build.py to check a finished build
        sys.exit(self_test.run(sys.argv[2]))
    _mark_as_running()
    root = tk.Tk()
    SnapchatDownloaderGUI(root)
    root.mainloop()

if __name__ == "__main__":
    main()