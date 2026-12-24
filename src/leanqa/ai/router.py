"""Decides whether a question is allowed to reach a model at all, and which one.

LeanQA solves everything it can locally. When it cannot, it climbs a ladder and stops at the first
rung that gives a usable answer:

1. cache            - the same question was answered before: free;
2. models           - cheapest first (local models cost nothing), then the next cheapest, ...;
3. the coding agent - if an agent started the run, ask it one short question (rare, capped).

Gates in front of the ladder: the AI mode (``off`` never asks anyone) and the per-run budget.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from PIL import Image

from ..config import Settings
from ..db import Database
from .client import AiError, Completion, chat

SYSTEM = "You are a meticulous QA engineer. Be brief and factual. Follow the requested output format exactly."
Accept = Callable[[str], bool]
AgentAsker = Callable[[str, str], Awaitable[str | None]]  # (purpose, question) -> answer
LookAsker = Callable[[str, str, str], Awaitable[str | None]]  # (purpose, question, image file) -> answer


class AiRouter:
    def __init__(self, settings: Settings, db: Database, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.db = db
        self.transport = transport  # injectable for tests
        self.agent_askers: dict[str, AgentAsker] = {}
        # Agents that can view images (capability view_images): asked about a screenshot when no vision model is set.
        self.look_askers: dict[str, LookAsker] = {}
        self._agent_questions: dict[str, int] = {}
        self._failures: dict[str, list[str]] = {}  # run id -> why each model gave no usable answer
        self._dead: dict[str, dict[str, str]] = {}  # run id -> models that failed for good -> why

    # --- what is available -------------------------------------------------
    @property
    def mode(self) -> str:
        return self.settings.ai_mode

    def models(self, kind: str) -> list[dict[str, Any]]:
        """Usable models for ``text`` or ``vision``, cheapest first."""
        if self.mode == "off":
            return []
        rows = self.settings.env_models() + self.db.query("SELECT * FROM models WHERE enabled = 1")
        usable = [m for m in rows if m["kind"] in (kind, "both")]
        usable.sort(key=lambda m: (float(m.get("price_in") or 0) + float(m.get("price_out") or 0), m["name"]))
        return usable

    @property
    def text_enabled(self) -> bool:
        return bool(self.models("text"))

    @property
    def vision_enabled(self) -> bool:
        return bool(self.models("vision"))

    def can_look(self, run_id: str = "") -> bool:
        """Can a question about an image be answered: a vision model, or an agent that views images."""
        return self.vision_enabled or (run_id in self.look_askers and self._agent_available(run_id))

    async def _ask_agent_to_look(self, purpose: str, question: str, image: bytes, run_id: str, project_id: str,
                                 accept: Accept | None) -> str | None:
        """No vision model: an agent that declared view_images looks at the screenshot instead."""
        if run_id not in self.look_askers or not self._agent_available(run_id):
            return None
        folder = self.settings.artifacts_dir / run_id
        folder.mkdir(parents=True, exist_ok=True)
        self._agent_questions[run_id] = self._agent_questions.get(run_id, 0) + 1
        path = folder / f"look-{self._agent_questions[run_id]}.jpg"
        path.write_bytes(shrink_image(image, self.settings.vision_max_side))
        answer = await self.look_askers[run_id](purpose, question, str(path))
        self._record(run_id, project_id, "agent", purpose, "coding-agent", Completion(answer or ""), 0.0, False)
        return answer if answer and (accept is None or accept(answer)) else None

    def can_ask_text(self, run_id: str = "") -> bool:
        return self.text_enabled or self._agent_available(run_id)

    def _agent_available(self, run_id: str) -> bool:
        return (
            self.mode != "off" and self.settings.agent_help and run_id in self.agent_askers
            and self._agent_questions.get(run_id, 0) < self.settings.agent_max_questions
        )

    # --- public API -------------------------------------------------------
    async def ask_text(self, purpose: str, prompt: str, *, run_id: str = "", project_id: str = "",
                       json_mode: bool = False, max_tokens: int = 1500, accept: Accept | None = None,
                       ask_agent: bool = True) -> str | None:
        """Climb the ladder until ``accept`` is satisfied. ``None`` means nobody could help."""
        self._failures[run_id] = []
        if not self.models("text"):
            self._failures[run_id].append("AI is off" if self.mode == "off" else "no text model is configured")
        for model in self.models("text"):
            answer = await self._ask(model, "text", purpose, prompt, None, json_mode, max_tokens, run_id, project_id, accept)
            if answer:
                return answer
        if ask_agent and self._agent_available(run_id):
            self._agent_questions[run_id] = self._agent_questions.get(run_id, 0) + 1
            answer = await self.agent_askers[run_id](purpose, prompt)
            self._record(run_id, project_id, "agent", purpose, "coding-agent", Completion(answer or ""), 0.0, False)
            if answer and (accept is None or accept(answer)):
                return answer
        return None

    async def ask_json(self, purpose: str, prompt: str, *, run_id: str = "", project_id: str = "",
                       max_tokens: int = 1500, accept: Callable[[Any], bool] | None = None,
                       ask_agent: bool = True) -> Any:
        def usable(text: str) -> bool:
            parsed = parse_json(text)
            return parsed is not None and (accept is None or accept(parsed))

        text = await self.ask_text(purpose, prompt, run_id=run_id, project_id=project_id, json_mode=True,
                                   max_tokens=max_tokens, accept=usable, ask_agent=ask_agent)
        return parse_json(text) if text else None

    async def ask_vision(self, purpose: str, question: str, image: bytes, *, run_id: str = "",
                         project_id: str = "", json_mode: bool = False, max_tokens: int = 500,
                         accept: Accept | None = None) -> str | None:
        """Ask a vision model about an image. The image is downscaled first to keep tokens low."""
        models = self.models("vision")
        if not models:
            return await self._ask_agent_to_look(purpose, question, image, run_id, project_id, accept)
        small = shrink_image(image, self.settings.vision_max_side)
        for model in models:
            answer = await self._ask(model, "vision", purpose, question, small, json_mode, max_tokens, run_id, project_id, accept)
            if answer:
                return answer
        return None

    def explain_failure(self, run_id: str = "") -> str:
        """Why the last question of this run got no usable answer, in words a person can act on."""
        reasons = self._failures.get(run_id) or []
        return "; ".join(reasons) if reasons else "no model gave a usable answer"

    def spent(self, run_id: str) -> float:
        return self.db.ai_spend(run_id)

    def forget_run(self, run_id: str) -> None:
        self.agent_askers.pop(run_id, None)
        self._agent_questions.pop(run_id, None)
        self._failures.pop(run_id, None)
        self._dead.pop(run_id, None)

    # --- internals --------------------------------------------------------
    async def _ask(self, model: dict[str, Any], tier: str, purpose: str, prompt: str, image: bytes | None,
                   json_mode: bool, max_tokens: int, run_id: str, project_id: str,
                   accept: Accept | None = None) -> str | None:
        """One model, one question. Only answers that pass ``accept`` are returned and cached."""
        digest = hashlib.sha256()
        for part in (model["model"], model["base_url"], "json" if json_mode else "text", prompt):
            digest.update(part.encode())
            digest.update(b"\0")
        if image:
            digest.update(image)
        key = digest.hexdigest()
        model_key = f"{model['model']}|{model['base_url']}"

        cached = self.db.one("SELECT response FROM ai_cache WHERE key = ?", [key])
        if cached and accept is not None and not accept(cached["response"]):
            # Kept for a caller that asked for less: this caller's check refuses it, and the same model asked the
            # same question again would most likely say the same. The caller moves on to the next model.
            self._fail(run_id, f"{model['model']}'s remembered answer to this question is not in the format "
                               "requested now; it was not used")
            return None
        if cached:
            self._record(run_id, project_id, tier, purpose, model["model"], Completion(cached["response"]), 0.0, True)
            return cached["response"]

        dead = self._dead.setdefault(run_id, {}).get(model_key)
        if dead:
            self._fail(run_id, dead)  # it failed for good earlier in this run: not asked again
            return None

        price_in, price_out = float(model.get("price_in") or 0), float(model.get("price_out") or 0)
        paid = price_in > 0 or price_out > 0
        if paid and run_id and self.spent(run_id) >= self.settings.ai_budget_usd:
            self._fail(run_id, f"the AI budget of this run (${self.settings.ai_budget_usd}) is used up")
            return None  # budget exhausted: paid models behave as if they were off

        try:
            completion = await chat(
                base_url=model["base_url"], api_key=model.get("api_key") or "local", model=model["model"],
                prompt=prompt, system=SYSTEM, image_jpeg=image, json_mode=json_mode, max_tokens=max_tokens,
                transport=self.transport,
            )
        except AiError as exc:
            reason = f"{model['model']} could not be reached ({str(exc)[:120]})"
            if exc.permanent:
                reason += ("; it is not asked again in this run. Check its address, key and name with the Test "
                           "button in Settings → AI")
                self._dead[run_id][model_key] = reason
            self._fail(run_id, reason)
            return None  # AI is always optional; a failing provider must not fail the test run
        cost = (completion.tokens_in * price_in + completion.tokens_out * price_out) / 1_000_000
        self._record(run_id, project_id, tier, purpose, model["model"], completion, cost, False)
        if not completion.text.strip() or (accept is not None and not accept(completion.text)):
            self._fail(run_id, f"{model['model']} answered, but not in the requested format (it may be too small "
                               "for this task; add a stronger model, e.g. gemini-3.5-flash-lite)")
            return None  # unusable: the caller moves on to the next model, and nothing is cached
        self.db.insert("ai_cache", {"key": key, "model": model["model"], "response": completion.text,
                                    "created_at": time.time()})
        return completion.text

    def _fail(self, run_id: str, reason: str) -> None:
        self._failures.setdefault(run_id, []).append(reason)

    def _record(self, run_id: str, project_id: str, tier: str, purpose: str, model: str,
                completion: Completion, cost: float, cached: bool) -> None:
        self.db.insert("ai_usage", {
            "run_id": run_id, "project_id": project_id, "tier": tier, "purpose": purpose, "model": model,
            "tokens_in": 0 if cached else completion.tokens_in, "tokens_out": 0 if cached else completion.tokens_out,
            "cost_usd": cost, "cached": cached, "ts": time.time(),
        })


def shrink_image(data: bytes, max_side: int) -> bytes:
    """Re-encode as a small JPEG; vision tokens scale with pixels."""
    try:
        image = Image.open(io.BytesIO(data))
        image = image.convert("RGB")
        image.thumbnail((max_side, max_side))
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=72, optimize=True)
        return out.getvalue()
    except Exception:
        return data


def parse_json(text: str | None) -> Any:
    """Models wrap JSON in prose or code fences often enough to make a tolerant parser worthwhile."""
    if not text:
        return None
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue
    return None
