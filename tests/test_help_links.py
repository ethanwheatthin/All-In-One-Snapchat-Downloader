"""The wizard's guide links must open sections that exist in this README."""

import re
from pathlib import Path

import pytest

import wizard_ui

README = Path(__file__).resolve().parent.parent / "README.md"
REPO_URL = "https://github.com/ethanwheatthin/All-In-One-Snapchat-Downloader"


def _readme_anchors():
    """GitHub-style anchors for every heading outside code blocks."""
    text = re.sub(r"```.*?```", "", README.read_text(encoding="utf-8"), flags=re.S)
    return {
        re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", text, re.M)
    }


@pytest.mark.parametrize("name", ["GUIDE_GET_DATA", "GUIDE_LOCAL_FILES", "GUIDE_CHAT_MEDIA"])
def test_guide_link_opens_an_existing_readme_section(name):
    url, _, anchor = getattr(wizard_ui, name).partition("#")
    assert url == REPO_URL
    assert anchor in _readme_anchors()
