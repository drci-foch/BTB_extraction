"""Minimal Ollama client for schema-guided BTB extraction.

Uses the local Ollama HTTP API (no external SDK). JSON mode is requested so the
model returns a parseable object. Temperature is pinned to 0 for reproducibility.
"""

import json
import logging

import requests

from src.config import OLLAMA_HOST, OLLAMA_MODEL, OLLAMA_TIMEOUT

log = logging.getLogger(__name__)


class OllamaError(RuntimeError):
    pass


def is_available(host: str | None = None) -> bool:
    """Return True if an Ollama server answers on the configured host."""
    host = host or OLLAMA_HOST
    try:
        r = requests.get(f"{host}/api/tags", timeout=5)
        return r.status_code == 200
    except requests.RequestException:
        return False


def list_models(host: str | None = None) -> list[str]:
    host = host or OLLAMA_HOST
    r = requests.get(f"{host}/api/tags", timeout=10)
    r.raise_for_status()
    return [m["name"] for m in r.json().get("models", [])]


def chat_json(
    system: str,
    user: str,
    model: str | None = None,
    host: str | None = None,
    timeout: int | None = None,
) -> dict:
    """Send a chat request in JSON mode and return the parsed object.

    Raises OllamaError on transport failure or unparseable output.
    """
    model = model or OLLAMA_MODEL
    host = host or OLLAMA_HOST
    timeout = timeout or OLLAMA_TIMEOUT

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0, "num_ctx": 8192},
    }
    try:
        r = requests.post(f"{host}/api/chat", json=payload, timeout=timeout)
        r.raise_for_status()
    except requests.RequestException as e:
        raise OllamaError(f"Ollama request failed ({model}): {e}") from e

    content = r.json().get("message", {}).get("content", "")
    if not content:
        raise OllamaError(f"Empty response from model {model}")
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        # Some models wrap JSON in prose; salvage the first {...} block.
        start, end = content.find("{"), content.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(content[start : end + 1])
            except json.JSONDecodeError:
                pass
        raise OllamaError(f"Non-JSON response from {model}: {content[:200]!r}") from e
