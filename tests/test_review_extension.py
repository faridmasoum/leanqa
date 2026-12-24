"""The companion extension's content script acts only on the test bar messages the engine posts in the page itself."""

from __future__ import annotations

import re
from pathlib import Path

CONTENT = Path(__file__).resolve().parent.parent / "src" / "leanqa" / "extension" / "content.js"


def _listener(source: str) -> str:
    start = source.index('window.addEventListener("message"')
    return source[start:source.index("});", start) + 3]


def test_message_listener_checks_sender_before_using_the_data():
    body = _listener(CONTENT.read_text(encoding="utf-8"))
    assert "event.source !== window" in body
    assert "event.origin !== location.origin" in body
    assert "isHudMessage(event.data)" in body
    guard = body.index("isHudMessage(event.data)")
    for check in ("event.source !== window", "event.origin !== location.origin"):
        assert body.index(check) < guard
    # The data reaches the HUD only after those checks.
    assert body.index("hud.update(") > guard
    assert len(re.findall(r"hud\.update\(", body)) == 1


def test_message_shape_is_validated():
    source = CONTENT.read_text(encoding="utf-8")
    start = source.index("function isHudMessage")
    body = source[start:source.index("\n  }\n", start)]
    assert 'data.source !== "leanqa"' in body and 'data.type !== "hud"' in body
    assert "Array.isArray(data)" in body
    assert "typeof data[key] !== \"string\"" in body
    assert "typeof data[key] !== \"boolean\"" in body
    assert "Number.isFinite" in body


def test_the_run_page_is_mounted_anew_for_every_run():
    # Pending flags and error text of cancel / pause / resume must not pass from one run to the next: the route
    # component gives the page the run id as its key, so React builds a new page for another run.
    source = (CONTENT.parents[3] / "web" / "src" / "pages" / "RunView.tsx").read_text(encoding="utf-8")
    route = source[source.index("export default function RunViewRoute"):]
    route = route[:route.index("\n}\n")]
    assert "useParams()" in route and re.search(r"<RunViewPage key=\{id\}", route)
    assert source.count("export default") == 1
