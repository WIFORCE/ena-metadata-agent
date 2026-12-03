"""Local LLM client (stdlib only) with JSON-schema constrained output.

Backends:
  ollama  - Ollama's /api/chat with `format: <schema>`; works with any Ollama model.
  openai  - any OpenAI-compatible server: LM Studio (http://localhost:1234), llama.cpp server
            (http://localhost:8080), vLLM, Jan, ... Uses response_format json_schema, and falls
            back to plain JSON mode for servers that do not support schemas.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_URLS = {"ollama": "http://localhost:11434", "openai": "http://localhost:1234"}
_cfg = {"backend": "ollama", "url": os.environ.get("OLLAMA_URL", DEFAULT_URLS["ollama"]),
        "api_key": os.environ.get("LLM_API_KEY", "")}


def configure(backend: str = "ollama", url: str | None = None, api_key: str | None = None) -> None:
    _cfg["backend"] = backend
    _cfg["url"] = (url or (os.environ.get("OLLAMA_URL") if backend == "ollama" else None)
                   or DEFAULT_URLS[backend]).rstrip("/")
    if api_key is not None:
        _cfg["api_key"] = api_key


def _post(path: str, body: dict, timeout: int) -> dict:
    headers = {"Content-Type": "application/json"}
    if _cfg["api_key"]:
        headers["Authorization"] = f"Bearer {_cfg['api_key']}"
    req = urllib.request.Request(_cfg["url"] + path, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get(path: str, timeout: int = 5) -> dict:
    headers = {"Authorization": f"Bearer {_cfg['api_key']}"} if _cfg["api_key"] else {}
    with urllib.request.urlopen(urllib.request.Request(_cfg["url"] + path, headers=headers),
                                timeout=timeout) as r:
        return json.loads(r.read())


def list_models() -> list[str]:
    """Models available on the configured server. Raises if the server is not reachable."""
    if _cfg["backend"] == "ollama":
        return sorted(m["name"] for m in _get("/api/tags")["models"])
    return sorted(m["id"] for m in _get("/v1/models")["data"])


def _parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()   # reasoning models
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start:end + 1])


def chat_json(model: str, system: str, user: str, schema: dict, timeout: int = 900) -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if _cfg["backend"] == "ollama":
        body = {"model": model, "messages": messages, "format": schema, "stream": False,
                "think": False,  # qwen3 etc.: skip the reasoning trace
                "options": {"temperature": 0, "num_ctx": 16384}}
        try:
            return _parse_json(_post("/api/chat", body, timeout)["message"]["content"])
        except urllib.error.HTTPError as e:
            if e.code == 400 and "think" in e.read().decode("utf-8", "replace"):
                body.pop("think")  # model without thinking support on some Ollama versions
                return _parse_json(_post("/api/chat", body, timeout)["message"]["content"])
            raise

    body = {"model": model, "messages": messages, "temperature": 0,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "result", "schema": schema, "strict": True}}}
    try:
        resp = _post("/v1/chat/completions", body, timeout)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 422):
            raise
        # Server without schema support: ask for JSON and put the schema in the prompt.
        messages[0]["content"] += ("\n\nReply with ONE JSON object only, matching this JSON schema:\n"
                                   + json.dumps(schema))
        body["response_format"] = {"type": "json_object"}
        try:
            resp = _post("/v1/chat/completions", body, timeout)
        except urllib.error.HTTPError:
            body.pop("response_format")
            resp = _post("/v1/chat/completions", body, timeout)
    return _parse_json(resp["choices"][0]["message"]["content"])
