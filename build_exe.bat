@echo off
REM Builds the Windows downloads into dist\. All settings live in
REM installer\build.py and AllInOneSnapchatDownloader.spec.
uv run installer\build.py
pause
