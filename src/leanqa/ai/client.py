"""A tiny client for any OpenAI-compatible ``/chat/completions`` endpoint.

Works with hosted providers and with local servers (Ollama, LM Studio, vLLM, ...). Nothing else is
needed, so no heavyweight SDK is pulled in.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

import httpx

# Errors that will not go away by asking again in a few seconds: wrong key, wrong address, unknown model.
PERMANENT = {401, 403, 404}


class AiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status  # HTTP status, or None when the endpoint could not be reached at all

    @property
    def permanent(self) -> bool:
        return self.status is None or self.status in PERMANENT


def normalize_base_url(url: str) -> str:
    """The address the chat endpoint lives under, whatever form it was pasted in.

    ``…/chat/completions`` and trailing slashes are removed, and Google's address without its OpenAI-compatible
    part (``…/v1beta``) gets ``/openai`` added: without it every request answers 404.
    """
    url = (url or "").strip().rstrip("/")
    url = re.sub(r"/chat/completions$", "", url).rstrip("/")
    if "generativelanguage.googleapis.com" in url and not url.endswith("/openai"):
        if re.search(r"/(v1beta|v1)$", url):
            url += "/openai"
    return url


@dataclass
class Completion:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0


async def chat(
    *,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    system: str | None = None,
    image_jpeg: bytes | None = None,
    json_mode: bool = False,
    max_tokens: int = 1500,
    timeout: float = 60.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Completion:
    content: object = prompt
    if image_jpeg is not None:
        data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode()
        content = [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": data_url}}]
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": content})
    body: dict[str, object] = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    headers = {"Content-Type": "application/json"}
    if api_key and api_key != "local":
        headers["Authorization"] = f"Bearer {api_key}"
    url = normalize_base_url(base_url) + "/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            response = await client.post(url, json=body, headers=headers)
            if response.status_code == 400 and json_mode:  # some servers reject response_format
                body.pop("response_format")
                response = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise AiError(f"could not reach the model endpoint: {exc}") from exc
    if response.status_code >= 400:
        raise AiError(f"model endpoint returned {response.status_code}: {response.text[:300]}", response.status_code)
    try:
        data = response.json()
        text = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AiError("model endpoint returned an unexpected response", response.status_code) from exc
    if isinstance(text, list):  # some providers return content parts
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    usage = data.get("usage") or {}
    return Completion(
        text=text,
        tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0),
    )
