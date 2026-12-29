#!/usr/bin/env sh
# Builds the macOS or Linux download into dist/. All settings live in
# installer/build.py and AllInOneSnapchatDownloader.spec.
set -e
cd "$(dirname "$0")"
uv run installer/build.py
