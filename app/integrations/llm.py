"""Adapter chat completion API kompatibel OpenAI (default Gemini). Tanpa akses DB; API key tidak pernah dicatat."""
from dataclasses import dataclass

import httpx


class LlmError(Exception):
    pass


@dataclass(frozen=True)
class LlmResponse:
    message: dict          # {"role": "assistant", "content": str | None, "tool_calls": [...]?} apa adanya
    tokens: int            # usage.total_tokens (0 bila tidak dilaporkan)


async def chat(
    client: httpx.AsyncClient, *, base_url: str, api_key: str, model: str, messages: list[dict],
    tools: list[dict] | None, temperature: float, timeout: float,
) -> LlmResponse:
    """POST /chat/completions. tools=None → model wajib menjawab teks (tanpa function calling)."""
    body: dict = {"model": model, "messages": messages, "temperature": temperature}
    if tools:
        body["tools"] = tools
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}/chat/completions", json=body,
            headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout,
        )
    except httpx.HTTPError as err:
        raise LlmError(f"LLM tidak dapat dihubungi: {type(err).__name__}") from err
    if resp.status_code >= 400:
        raise LlmError(f"LLM menolak permintaan: HTTP {resp.status_code}")
    try:
        data = resp.json()
        message = data["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError) as err:
        raise LlmError("Respons LLM tidak dikenali") from err
    if not isinstance(message, dict):
        raise LlmError("Respons LLM tidak dikenali")
    tokens = (data.get("usage") or {}).get("total_tokens") or 0
    return LlmResponse(message=message, tokens=int(tokens))
