"""One version everywhere: the Python package, the browser extension, the web panel and the changelog."""

from __future__ import annotations

import json
import re
from pathlib import Path

from leanqa import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_every_part_carries_the_same_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    manifest = json.loads((ROOT / "src/leanqa/extension/manifest.json").read_text())
    panel = json.loads((ROOT / "web/package.json").read_text())
    assert manifest["version"] == panel["version"] == __version__


def test_the_changelog_has_an_entry_for_the_version():
    assert f"## [{__version__}]" in (ROOT / "CHANGELOG.md").read_text()
