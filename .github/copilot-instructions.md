# Copilot / AI Agent Quick Instructions

Purpose: Short, actionable guidance to help an AI agent be productive immediately in this repository.

## Big picture
- Single desktop app (Windows, macOS, Linux) with a Tkinter GUI: entrypoint is `download_snapchat_memories_gui.py`.
- Main responsibilities are split into small modules (see `REFACTOR.md`):
  - `snap_utils.py` — date parsing, location parsing, file extension helpers, timestamp setting, file validation
  - `exif_utils.py` — writes EXIF to JPEGs (uses `piexif` + `Pillow` when available)
  - `video_utils.py` — video conversion (PyAV, ffmpeg fallback), metadata writing (`mutagen`)
  - `zip_utils.py` — ZIP handling and merge logic for `-main`/`-overlay` pairs
  - `downloader.py` — network download logic with retries and ZIP handling

## Developer workflows (run / build / debug)
- Run from source (development):
  - uv run download_snapchat_memories_gui.py
- Tests: uv run pytest
- Build the downloads for the current OS: uv run installer/build.py
- FFmpeg is pinned in `tool_installer.py` and bundled into every build. Run it through `subprocess_env.run_tool`.
- Debugging tips:
  - Check `debug.log` in the per-user app data folder (logging is configured at DEBUG level) for stack traces and progress logs
  - Many features fall back gracefully if optional deps are missing, so check `HAS_*` checks in modules

## Project-specific patterns & conventions
- ZIP overlay pattern: look for `-main` and `-overlay` members inside ZIPs; `zip_utils.process_zip_overlay` merges these into `-merged` files.
- Output naming: merged and downloaded files are renamed to `YYYYMMDD_HHMMSS.ext` (see `zip_utils.py` and `download_snapchat_memories_gui.py`).
- Download validation: files < ~100 bytes or unrecognized magic headers are treated as failures (see `snap_utils.validate_downloaded_file`).
- `downloader.download_media(url, output_path, progress_callback=None, date_obj=None)`
  - Retries with exponential backoff; returns `(True, None)`, `(True, [merged_files])`, or `(False, None)` depending on outcome.
- Optional dependencies guarded by `HAS_*` flags (e.g., `HAS_PIEXIF`, `HAS_PYAV`, `HAS_MUTAGEN`). Code should handle their absence.
- Temp/backup conventions: rotated or converted files get suffixes like `.rotated`, `.temp.mp4`, `.backup` or moved into `downloads/failed_conversions` when necessary.

## Integration & packaging notes
- PyInstaller settings, including hidden imports, live in `AllInOneSnapchatDownloader.spec`.

## Helpful files to inspect when changing code
- `download_snapchat_memories_gui.py` — primary UI + coordinator; has wrappers delegating to the smaller modules
- `REFACTOR.md` — rationale and module split notes
- `zip_utils.py`, `video_utils.py`, `downloader.py`, `snap_utils.py`, `exif_utils.py` — core behavior examples
- `installer/build.py` and `pyproject.toml` — build & dependencies

## Example quick tasks an agent may be asked to do
- Add unit smoke tests: run `parse_date(date_string)`, `snap_utils.get_file_extension('Video')`, `video_utils.check_ffmpeg()` in a small script.
- Improve robustness: when adding features that touch FFmpeg, add explicit runtime detection and informative messages to the GUI/log.
- Packaging changes: update `AllInOneSnapchatDownloader.spec` if you add a new binary dependency or a new hidden import.

---
If anything here is unclear or you'd like more strict style/PR guidance (tests, commit message templates, CI), tell me what to add and I'll iterate on this file. 
