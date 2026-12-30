"""Helpers for processing Snapchat data-export ZIPs directly.

Snapchat delivers large exports as several mydata~*.zip files whose
contents share one layout (memories/, chat_media/, json/, html/ at the
top level). These helpers let the app be pointed at the folder of ZIPs
as downloaded: the ZIPs are merge-extracted into a single
``<folder>/extracted`` root that looks exactly like one extracted
export, which the existing local-files and chat-media pipelines already
understand.

Extraction restores each file's modification time from the ZIP entry
(zipfile does not do this by itself) because the chat-media pipeline
uses the export's file times as a timestamp source. Already-extracted
files with a matching size are skipped, so an interrupted extraction
resumes where it left off.

A stamp file records which ZIPs were fully extracted; on later runs the
app skips the expensive per-member re-scan when those ZIPs are unchanged.
"""

import json
import logging
import os
import re
import shutil
import struct
import time
import zipfile

from fs_utils import is_macos_metadata
from datetime import datetime, timezone

# Top-level names that identify a Snapchat export ZIP
EXPORT_TOP_LEVEL_HINTS = ("memories", "chat_media", "json", "html", "index.html")

# How many wrapper folders may sit above the export layout inside a ZIP
MAX_WRAPPER_DEPTH = 3

EXTRACT_DIRNAME = "extracted"
EXTRACT_STAMP_NAME = ".export_extract_stamp.json"

MEMORIES_JSON_SUFFIX = "json/memories_history.json"


def default_extract_root(zip_dir):
    """Where a folder of export ZIPs gets extracted to."""
    return os.path.join(zip_dir, EXTRACT_DIRNAME)


def _zip_fingerprint(zip_paths):
    """Stable identity for a set of export ZIPs (name + size + mtime)."""
    rows = []
    for path in zip_paths:
        try:
            st = os.stat(path)
            rows.append({
                "name": os.path.basename(path),
                "size": st.st_size,
                "mtime_ns": getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000)),
            })
        except OSError:
            rows.append({"name": os.path.basename(path), "size": None, "mtime_ns": None})
    rows.sort(key=lambda r: r["name"])
    return rows


def extract_stamp_path(dest_root):
    return os.path.join(dest_root, EXTRACT_STAMP_NAME)


def write_extract_stamp(dest_root, zip_paths):
    """Record that dest_root is a complete extract of these ZIPs."""
    payload = {
        "version": 1,
        "zips": _zip_fingerprint(zip_paths),
        "completed_at": time.time(),
    }
    path = extract_stamp_path(dest_root)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
    except OSError as exc:
        logging.warning(f"Could not write extract stamp {path}: {exc}")


def extract_is_up_to_date(dest_root, zip_paths):
    """True when dest_root was fully extracted from these exact ZIPs already."""
    if not zip_paths or not os.path.isdir(dest_root):
        return False
    path = extract_stamp_path(dest_root)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    stamped = payload.get("zips")
    if not isinstance(stamped, list):
        return False
    return stamped == _zip_fingerprint(zip_paths)


def zip_wrapper_prefix(names):
    """Locate the export layout inside a ZIP's member names.

    Most exports keep memories/, json/, ... at the ZIP's top level, but a
    ZIP may also nest them under wrapper folders (``mydata~123/json/...``).
    Returns the prefix to strip (``""`` for top level, ``"mydata~123/"``
    for a wrapper), or None when no export layout is found.
    """
    for name in names:
        if is_macos_metadata(name):
            continue
        parts = name.replace("\\", "/").split("/")
        for depth, part in enumerate(parts[:MAX_WRAPPER_DEPTH + 1]):
            is_last = depth == len(parts) - 1
            if part in EXPORT_TOP_LEVEL_HINTS and (not is_last or part == "index.html"):
                return "".join(p + "/" for p in parts[:depth])
    return None


def _strip_prefix(name, prefix):
    """Member path relative to the export root, or None if outside it."""
    name = name.replace("\\", "/")
    if not prefix:
        return name
    return name[len(prefix):] if name.startswith(prefix) else None


def looks_like_export_zip(zip_path, unreadable=None):
    """True if the ZIP contains the Snapchat export layout (possibly nested).

    If unreadable is a list, a ZIP that can't be opened is appended to it as
    (file name, reason).
    """
    try:
        with zipfile.ZipFile(zip_path) as z:
            return zip_wrapper_prefix(z.namelist()) is not None
    except Exception as exc:
        logging.warning(f"Could not inspect ZIP {zip_path}: {exc}")
        if unreadable is not None:
            unreadable.append((os.path.basename(zip_path), str(exc)))
    return False


def find_export_zips(directory, errors=None, unreadable=None):
    """Return Snapchat export ZIPs directly inside directory (sorted by name).

    If errors is a list, a message is appended when the folder can't be read
    (e.g. a macOS privacy permission denial) instead of failing silently.
    unreadable likewise collects (file name, reason) for ZIPs that won't open.
    """
    try:
        entries = sorted(os.listdir(directory))
    except Exception as exc:
        if errors is not None:
            errors.append(f"Can't read folder {directory}: {exc}")
        return []
    zips = []
    for entry in entries:
        path = os.path.join(directory, entry)
        if entry.lower().endswith(".zip") and not is_macos_metadata(entry) \
                and os.path.isfile(path) \
                and looks_like_export_zip(path, unreadable):
            zips.append(path)
    return zips


def find_zip_subfolders(directory):
    """Names of folders directly inside directory that hold export ZIPs."""
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return []
    return [entry for entry in entries
            if entry != EXTRACT_DIRNAME
            and os.path.isdir(os.path.join(directory, entry))
            and find_export_zips(os.path.join(directory, entry))]


def describe_unreadable_zips(unreadable):
    """One user-facing line about ZIPs that wouldn't open."""
    name, reason = unreadable[0]
    more = f" and {len(unreadable) - 1} more" if len(unreadable) > 1 else ""
    return (f"⚠ Couldn't open {name}{more} ({reason}). "
            f"Try copying or downloading again.")


def explain_missing_zips(directory, unreadable):
    """Why no export ZIP was usable in directory, or None if there's no clue."""
    if unreadable:
        return describe_unreadable_zips(unreadable)
    subfolders = find_zip_subfolders(directory)
    if subfolders:
        return (f"⚠ Your export ZIPs are in a subfolder. "
                f"Select this folder instead: {subfolders[0]}")
    return None


def total_zip_size(zip_paths):
    total = 0
    for path in zip_paths:
        try:
            total += os.path.getsize(path)
        except Exception:
            pass
    return total


def format_size(num_bytes):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num_bytes < 1024 or unit == "TB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{num_bytes} B"
        num_bytes /= 1024


def _folder_size(folder):
    total = 0
    for base, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


# Finished files are named <date>_<time>_<number>, see the GUI's process_* methods.
_FINISHED_FILE = re.compile(r"^\d{8}_\d{6}_\d+")
_YEAR_FOLDER = re.compile(r"^\d{4}$")


def _finished_size(output_dir, chat_media=False):
    """Bytes of finished files from an earlier run in output_dir.

    A new run skips or replaces these, so they need no extra room. Memories are
    in year folders; chat media is in output_dir itself or one folder below it.
    Only those places are searched, because output_dir may hold unrelated files.
    """
    total = 0

    def add_files(folder):
        nonlocal total
        subfolders = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            subfolders.append(entry)
                        elif _FINISHED_FILE.match(entry.name):
                            total += entry.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        return subfolders

    if chat_media:
        for sub in add_files(output_dir):
            if not _YEAR_FOLDER.match(sub.name):
                add_files(sub.path)
    else:
        try:
            years = [name for name in os.listdir(output_dir) if _YEAR_FOLDER.match(name)]
        except OSError:
            years = []
        pending = [os.path.join(output_dir, year) for year in years]
        while pending:
            pending += [sub.path for sub in add_files(pending.pop())]
    return total


def _existing_parent(path):
    """path, or the closest folder above it that already exists."""
    path = os.path.abspath(path)
    while not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def find_space_shortfalls(source_dir, output_dir, chat_media=False):
    """Drives that probably can't hold the results of processing source_dir.

    Returns a list of (drive or folder, bytes needed, bytes free). This is an
    estimate: extracting takes about as much as the ZIPs themselves (media
    hardly compresses), and the finished files about as much again, minus what
    an earlier run already finished. Reads whole folders, so it can take a while.
    """
    zips = find_export_zips(source_dir)
    if zips:
        media_size = total_zip_size(zips)
        extract_root = default_extract_root(source_dir)
        to_extract = 0
        if not extract_is_up_to_date(extract_root, zips):
            to_extract = max(0, media_size - _folder_size(extract_root))
    else:
        media_size = _folder_size(source_dir)
        to_extract = 0

    to_write = max(0, media_size - _finished_size(output_dir, chat_media))

    drives = {}
    for folder, size in ((source_dir, to_extract), (output_dir, to_write)):
        try:
            existing = _existing_parent(folder)
            device = os.stat(existing).st_dev
            free = shutil.disk_usage(existing).free
        except OSError as exc:
            logging.warning(f"Could not check free space for {folder}: {exc}")
            continue
        label = os.path.splitdrive(existing)[0] or existing
        label, needed, _ = drives.get(device, (label, 0, free))
        drives[device] = (label, needed + size, free)
    return [d for d in drives.values() if d[1] > d[2]]


def _safe_target(dest_root_abs, member_name):
    """Resolve a ZIP member to a path inside dest_root, or None (zip-slip)."""
    target = os.path.abspath(os.path.join(dest_root_abs, member_name))
    if target == dest_root_abs or target.startswith(dest_root_abs + os.sep):
        return target
    return None


def _zip_ut_mtime(info):
    """Exact Unix mtime from the entry's 'UT' extra field (0x5455), or None."""
    extra = info.extra or b""
    i = 0
    while i + 4 <= len(extra):
        header_id, size = struct.unpack("<HH", extra[i:i + 4])
        body = extra[i + 4:i + 4 + size]
        if header_id == 0x5455 and len(body) >= 5 and body[0] & 1:
            return struct.unpack("<I", body[1:5])[0]
        i += 4 + size
    return None


def _restore_mtime(target, info):
    """Set the extracted file's mtime from the ZIP entry's timestamp.

    The DOS field only has 2-second resolution, so two snaps saved a second
    apart get the same time and can be paired with each other's JSON entry.
    Snapchat also writes the exact second in the UT extra field; when present
    its UTC wall clock is used instead. Both are applied the same way — the
    UTC wall time read as local, like every extractor does with the DOS
    field — so downstream offset detection behaves exactly as before.
    """
    try:
        wall = info.date_time
        ut = _zip_ut_mtime(info)
        if ut is not None:
            wall = datetime.fromtimestamp(ut, timezone.utc).timetuple()[:6]
        ts = time.mktime(datetime(*wall).timetuple())
        os.utime(target, (ts, ts))
    except Exception:
        pass  # invalid/pre-1980 timestamp — keep extraction time


def extract_memories_json(zip_paths, dest_root):
    """Extract the export's json/ folder (memories/chat history) if present.

    Cheap enough to run at browse time: the json/ folder is a handful of
    files. Returns the path to the extracted memories_history.json, or
    None if no ZIP contains one.
    """
    json_path = None
    for zip_path in zip_paths:
        try:
            with zipfile.ZipFile(zip_path) as z:
                prefix = zip_wrapper_prefix(z.namelist())
                if prefix is None:
                    continue
                infos = [(i, rel) for i in z.infolist()
                         if not i.is_dir() and not is_macos_metadata(i.filename)
                         for rel in [_strip_prefix(i.filename, prefix)]
                         if rel and rel.startswith("json/")]
                if not any(rel.endswith(MEMORIES_JSON_SUFFIX) for _, rel in infos):
                    continue
                dest_root_abs = os.path.abspath(dest_root)
                for info, rel in infos:
                    target = _safe_target(dest_root_abs, rel)
                    if target is None:
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(info) as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            dst.write(chunk)
                    _restore_mtime(target, info)
                    if rel.endswith(MEMORIES_JSON_SUFFIX):
                        json_path = target
                return json_path
        except Exception as exc:
            logging.warning(f"Could not read json/ from {zip_path}: {exc}")
    return None


def extract_export_zips(zip_paths, dest_root, log=None, progress=None, stop_check=None):
    """Merge-extract every export ZIP into dest_root.

    All ZIPs share one top-level layout, so extracting them into the same
    root yields a single export folder (memories/ and chat_media/ merged
    across ZIPs; file names never collide between ZIPs).

    Args:
        zip_paths: ZIPs to extract.
        dest_root: extraction root (created if missing).
        log: optional callable(str) for user-facing progress lines.
        progress: optional callable(done, total) counting files.
        stop_check: optional callable() -> bool; True aborts cleanly.

    Returns dict with counts: total, extracted, skipped, errors, aborted.
    """
    stats = {"total": 0, "extracted": 0, "skipped": 0, "errors": 0, "aborted": False}
    os.makedirs(dest_root, exist_ok=True)
    dest_root_abs = os.path.abspath(dest_root)

    per_zip_counts = {}
    for zip_path in zip_paths:
        try:
            with zipfile.ZipFile(zip_path) as z:
                count = sum(1 for i in z.infolist()
                            if not i.is_dir() and not is_macos_metadata(i.filename))
        except Exception as exc:
            if log:
                log(f"⚠ Skipping unreadable ZIP {os.path.basename(zip_path)}: {exc}")
            per_zip_counts[zip_path] = None
            continue
        per_zip_counts[zip_path] = count
        stats["total"] += count

    done = 0
    last_progress_at = 0.0
    for zip_path in zip_paths:
        if per_zip_counts.get(zip_path) is None:
            continue
        if stop_check and stop_check():
            stats["aborted"] = True
            return stats
        if log:
            size = format_size(os.path.getsize(zip_path))
            log(f"📦 Extracting {os.path.basename(zip_path)} "
                f"({size}, {per_zip_counts[zip_path]:,} files)...")
        try:
            with zipfile.ZipFile(zip_path) as z:
                prefix = zip_wrapper_prefix(z.namelist()) or ""
                for info in z.infolist():
                    if info.is_dir() or is_macos_metadata(info.filename):
                        continue
                    if stop_check and stop_check():
                        stats["aborted"] = True
                        return stats
                    done += 1
                    rel = _strip_prefix(info.filename, prefix)
                    if not rel:
                        stats["skipped"] += 1
                        continue
                    target = _safe_target(dest_root_abs, rel)
                    if target is None:
                        logging.warning(
                            f"Skipping unsafe ZIP member path: {info.filename}")
                        stats["errors"] += 1
                        continue
                    try:
                        if os.path.isfile(target) \
                                and os.path.getsize(target) == info.file_size:
                            stats["skipped"] += 1
                        else:
                            os.makedirs(os.path.dirname(target), exist_ok=True)
                            with z.open(info) as src, open(target, "wb") as dst:
                                while True:
                                    chunk = src.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    dst.write(chunk)
                            _restore_mtime(target, info)
                            stats["extracted"] += 1
                    except Exception as exc:
                        logging.warning(
                            f"Failed to extract {info.filename} from "
                            f"{os.path.basename(zip_path)}: {exc}")
                        stats["errors"] += 1
                    # Throttle UI progress — per-file redraws dominate on
                    # large exports when almost everything is already present.
                    if progress and (done == stats["total"]
                                     or done % 200 == 0
                                     or time.monotonic() - last_progress_at >= 0.25):
                        progress(done, stats["total"])
                        last_progress_at = time.monotonic()
        except Exception as exc:
            if log:
                log(f"⚠ Error reading {os.path.basename(zip_path)}: {exc}")
            stats["errors"] += 1

    if not stats["aborted"] and stats["errors"] == 0 and zip_paths:
        write_extract_stamp(dest_root, [p for p in zip_paths
                                        if per_zip_counts.get(p) is not None])
    return stats
