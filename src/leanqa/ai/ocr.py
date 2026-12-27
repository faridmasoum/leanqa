"""Reads the text in an image: a screenshot, a banner, a chart. Local first, and nothing is ever required.

The ladder, first usable answer wins:

1. cache        - the same image was read before (``ai_cache``, keyed by the image's bytes and the engine);
2. local OCR    - the optional extra ``leanqa[ocr]`` (RapidOCR on ONNX Runtime, models in the wheel, no download,
                  no network): free, private, and allowed in every AI mode because no model service is asked;
3. vision model - the cheapest configured one, through the router (follows the AI mode and the run's budget);
4. the agent    - one that declared ``view_images`` looks at the image (the router's own last rung);
5. nothing      - the result says why and how to turn a rung on; the caller decides what that means.

The local engine is heavy to start (seconds) and light to call, so it is built once per process, lazily, and
called in a worker thread so the event loop keeps serving the run.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from PIL import Image

if TYPE_CHECKING:
    from .router import AiRouter

log = logging.getLogger("leanqa.ocr")

LOCAL_ENGINE = "rapidocr-local"
CACHE_VERSION = "ocr-v1"  # part of the cache key: a new engine or reading rule must not reuse old readings
MIN_SCORE = 0.5  # lines the engine is less sure of than this are mostly noise (textures, icons read as letters)
# The detector misses text in wide or tall images (2000x900 or a 1280x6000 page: nothing; 1600x1000: read), so a
# large image is read in near-square tiles that overlap by more than a line of text, and a line read twice in an
# overlap is kept once.
TILE = 1280
OVERLAP = 160
MAX_WIDTH = 2560  # wider images are scaled down first (two tiles across); text in a screenshot survives that
MAX_TILES = 30  # a longer page is scaled down until it fits: OCR time grows with tiles (about 0.3 s each)
INSTALL_HINT = "install the OCR extra (pip install 'leanqa[ocr]') for free local reading"
VISION_PROMPT = (
    "Transcribe every piece of text visible in this image, one line of text per output line, top to bottom, left "
    "to right, exactly as written. Output only the text. If there is no text, output nothing."
)

_engine: Any = None
_engine_error = ""
_engine_lock = threading.Lock()


@dataclass
class OcrResult:
    """What was read. ``engine`` is the rung that answered ("" = none could); ``note`` says why, for a person."""

    text: str = ""
    lines: list[dict[str, Any]] = field(default_factory=list)  # {text, score, box: [x0, y0, x1, y1]} (local only)
    engine: str = ""
    cached: bool = False
    note: str = ""

    @property
    def read(self) -> bool:
        return bool(self.engine)

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "lines": self.lines, "engine": self.engine, "cached": self.cached,
                "note": self.note}


def local_available() -> bool:
    """The extra is installed (both halves: the reader and the runtime it needs)."""
    return importlib.util.find_spec("rapidocr") is not None and importlib.util.find_spec("onnxruntime") is not None


def local_error() -> str:
    """Why the local engine could not be built in this process, if it was tried and failed."""
    return _engine_error


def status(router: AiRouter | None, run_id: str = "") -> tuple[str, str]:
    """(rung, sentence): which rung reads an image right now, for doctor and get_ai_status."""
    if local_available() and not _engine_error:
        return "local", "local OCR (leanqa[ocr]): free, on this machine"
    why = f"local OCR failed to start ({_engine_error})" if _engine_error else f"no local OCR ({INSTALL_HINT})"
    if router is not None and router.vision_enabled:
        return "vision", f"{why}; the vision model reads images (costs tokens)"
    if router is not None and run_id and router.can_look(run_id):
        return "agent", f"{why}; the connected agent is asked to look (view_images)"
    return "none", f"{why}; no vision model and no agent that views images: text in images is not read"


def _build_engine() -> Any:
    global _engine, _engine_error
    with _engine_lock:
        if _engine is not None or _engine_error:
            return _engine
        started = time.monotonic()
        try:
            from rapidocr import RapidOCR

            _engine = RapidOCR(params={"Global.log_level": "critical"})
            log.info("ocr: local engine ready in %.1fs", time.monotonic() - started)
        except Exception as exc:  # a broken install must not break a run: the ladder moves on
            _engine_error = str(exc).splitlines()[0][:160] if str(exc) else type(exc).__name__
            log.warning("ocr: local engine could not start: %s", _engine_error)
        return _engine


def _starts(length: int) -> list[int]:
    """Where the tiles along one side begin: TILE apart less the overlap, the last one flush with the edge."""
    if length <= TILE:
        return [0]
    step = TILE - OVERLAP
    starts = list(range(0, length - TILE, step))
    return [*starts, length - TILE]


def _fit(picture: Image.Image) -> Image.Image:
    """Scaled down (never up) until it is at most MAX_WIDTH wide and MAX_TILES tiles."""
    scale = min(1.0, MAX_WIDTH / picture.width)
    while True:
        width, height = max(1, round(picture.width * scale)), max(1, round(picture.height * scale))
        if len(_starts(width)) * len(_starts(height)) <= MAX_TILES or scale < 0.05:
            break
        scale *= 0.85
    return picture if scale >= 1.0 else picture.resize((width, height), Image.LANCZOS)


def _prepare(image: bytes) -> bytes:
    """RGB PNG that fits the tiling: what every rung reads the same way."""
    picture = _fit(Image.open(io.BytesIO(image)).convert("RGB"))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


def _lines_of(output: Any, left: int, top: int, min_score: float) -> list[dict[str, Any]]:
    texts = getattr(output, "txts", None) or ()
    scores = getattr(output, "scores", None) or ()
    boxes = getattr(output, "boxes", None)
    lines = []
    for index, text in enumerate(texts):
        score = float(scores[index]) if index < len(scores) else 0.0
        if not str(text).strip() or score < min_score:
            continue
        box: list[int] = []
        if boxes is not None and index < len(boxes):
            xs = [float(p[0]) + left for p in boxes[index]]
            ys = [float(p[1]) + top for p in boxes[index]]
            box = [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))]
        lines.append({"text": str(text).strip(), "score": round(score, 3), "box": box})
    return lines


def _same_line(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """One line read in two overlapping tiles: the same text, or one inside the other, at the same place."""
    if not a["box"] or not b["box"]:
        return False
    ax0, ay0, ax1, ay1 = a["box"]
    bx0, by0, bx1, by1 = b["box"]
    overlap_w = min(ax1, bx1) - max(ax0, bx0)
    overlap_h = min(ay1, by1) - max(ay0, by0)
    if overlap_w <= 0 or overlap_h <= 0:
        return False
    smaller = min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0)) or 1
    return overlap_w * overlap_h / smaller > 0.5 and (a["text"] in b["text"] or b["text"] in a["text"])


def _reading_order(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Top to bottom, and left to right within a row. A row is every piece whose height overlaps the row's first
    piece by half or more: the engine may cut one printed line in two pieces whose tops differ by a pixel or two, so
    a fixed grid of rows can put the right half first."""
    placed = sorted((line for line in found if line["box"]), key=lambda line: (line["box"][1], line["box"][0]))
    rows: list[list[dict[str, Any]]] = []
    for line in placed:
        _, top, _, bottom = line["box"]
        row = rows[-1] if rows else None
        if row is not None:
            _, row_top, _, row_bottom = row[0]["box"]
            shared = min(bottom, row_bottom) - max(top, row_top)
            if shared * 2 >= min(bottom - top, row_bottom - row_top):
                row.append(line)
                continue
        rows.append([line])
    ordered = [line for row in rows for line in sorted(row, key=lambda line: line["box"][0])]
    if any(len(row) > 1 for row in rows):
        log.debug("ocr: %d piece(s) in %d row(s), pieces of a row put left to right", len(ordered), len(rows))
    return [line for line in found if not line["box"]] + ordered


def _read_local(image: bytes, min_score: float) -> list[dict[str, Any]] | None:
    engine = _build_engine()
    if engine is None:
        return None
    picture = Image.open(io.BytesIO(image))
    found: list[dict[str, Any]] = []
    for top in _starts(picture.height):
        for left in _starts(picture.width):
            tile = picture.crop((left, top, min(left + TILE, picture.width), min(top + TILE, picture.height)))
            buffer = io.BytesIO()
            tile.save(buffer, format="PNG")
            for line in _lines_of(engine(buffer.getvalue()), left, top, min_score):
                twin = next((kept for kept in found if _same_line(kept, line)), None)
                if twin is None:
                    found.append(line)
                elif len(line["text"]) > len(twin["text"]):  # a line cut by a tile edge: keep the whole one
                    twin.update(line)
    return _reading_order(found)


def _cache_key(image: bytes, engine: str, min_score: float) -> str:
    digest = hashlib.sha256()
    for part in (CACHE_VERSION, engine, f"{min_score:.2f}"):
        digest.update(part.encode())
        digest.update(b"\0")
    digest.update(image)
    return digest.hexdigest()


def _cached(router: AiRouter | None, key: str) -> dict[str, Any] | None:
    if router is None:
        return None
    row = router.db.one("SELECT response FROM ai_cache WHERE key = ?", [key])
    if not row:
        return None
    try:
        data = json.loads(row["response"])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _remember(router: AiRouter | None, key: str, engine: str, result: OcrResult) -> None:
    if router is None:
        return
    try:
        router.db.insert("ai_cache", {"key": key, "model": engine, "created_at": time.time(),
                                      "response": json.dumps({"text": result.text, "lines": result.lines})})
    except Exception as exc:  # the same image read twice at once: the first one is kept
        log.debug("ocr: reading not cached (%s)", exc)


async def read_text(image: bytes, router: AiRouter | None = None, *, run_id: str = "", project_id: str = "",
                    purpose: str = "ocr", min_score: float = MIN_SCORE, local: bool = True, models: bool = True,
                    agent: bool = True) -> OcrResult:
    """The text in ``image`` (PNG, JPEG, WebP ...), from the first rung that can read it. Never raises.

    ``models=False`` stops after local OCR (an automatic check that must stay free); ``agent=False`` never asks the
    agent (when the agent is the one asking, as with get_artifact)."""
    try:
        prepared = _prepare(image)
    except Exception as exc:
        return OcrResult(note=f"not an image LeanQA can open ({type(exc).__name__})")

    if local and local_available() and not _engine_error:
        key = _cache_key(prepared, LOCAL_ENGINE, min_score)
        hit = _cached(router, key)
        if hit is not None:
            log.debug("ocr: %s read from the cache", purpose)
            return OcrResult(hit.get("text", ""), hit.get("lines") or [], LOCAL_ENGINE, True)
        try:
            lines = await asyncio.to_thread(_read_local, prepared, min_score)
        except Exception as exc:
            lines = None
            log.warning("ocr: local reading failed for %s: %s", purpose, str(exc)[:160])
        if lines is not None:
            result = OcrResult("\n".join(line["text"] for line in lines), lines, LOCAL_ENGINE)
            _remember(router, key, LOCAL_ENGINE, result)
            log.info("ocr: %s read locally: %d line(s)", purpose, len(lines))
            return result  # not an AI call: no usage row, so "AI: 0 model calls" stays true

    rung, why = status(router, run_id)
    if router is None or rung in ("none", "local") or not models or (rung == "agent" and not agent):
        if not models and rung in ("vision", "agent"):
            why = why.split(";")[0] + "; models are not asked for this check (it stays free)"
        elif rung == "agent" and not agent:
            why = why.split(";")[0] + "; no vision model (the agent is not asked here)"
        log.info("ocr: %s not read: %s", purpose, why)
        return OcrResult(note=why)
    # The router caches model answers itself and falls through to the agent when no vision model is set.
    answer = await router.ask_vision(purpose, VISION_PROMPT, prepared, run_id=run_id, project_id=project_id,
                                     max_tokens=800)
    if answer is None:
        note = f"{why}; it gave no usable answer ({router.explain_failure(run_id)})"
        log.info("ocr: %s not read: %s", purpose, note)
        return OcrResult(note=note)
    text = "\n".join(line.strip() for line in answer.strip().splitlines() if line.strip())
    log.info("ocr: %s read by the %s: %d line(s)", purpose, rung, len(text.splitlines()))
    return OcrResult(text, [], "vision-model" if rung == "vision" else "agent", note=why)
