# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/llm.py @ 1938d81. Edit it there and run tools/sync-aegis.sh.
"""One small client for any OpenAI-compatible chat endpoint: OpenRouter, or a local model served
by OpenClaw / Ollama / LM Studio. Standard library only, so it ships inside the trader exe.

Language models never decide trades. The operator uses one to understand a message and to word a
reply; the repair agent uses one to read logs and propose a patch that tests must then pass.
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Callable, List, Optional


@dataclass
class Model:
    base_url: str  # e.g. https://openrouter.ai/api/v1 or http://127.0.0.1:11434/v1
    model: str
    api_key: str = ""
    timeout: float = 120.0

    def chat(self, messages: List[dict], temperature: float = 0.2, max_tokens: int = 1500) -> str:
        body = json.dumps({"model": self.model, "messages": messages, "temperature": temperature,
                           "max_tokens": max_tokens}).encode()
        h = {"Content-Type": "application/json", "X-Title": "Aegis"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.base_url.rstrip("/") + "/chat/completions", body, h)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            d = json.loads(r.read())
        return d["choices"][0]["message"]["content"] or ""


def from_config(cfg: Optional[dict]) -> Optional[Callable[[List[dict]], str]]:
    """{"base_url", "model", "api_key"} -> chat function, or None when not configured."""
    if not cfg or not cfg.get("base_url") or not cfg.get("model"):
        return None
    m = Model(cfg["base_url"], cfg["model"], cfg.get("api_key", ""), float(cfg.get("timeout", 120)))
    return m.chat


def transcribe(cfg: Optional[dict], audio: bytes, filename: str = "voice.ogg") -> Optional[str]:
    """Speech to text through an OpenAI-compatible /audio/transcriptions endpoint (local whisper
    server or a hosted one). None when not configured or it fails."""
    if not cfg or not cfg.get("base_url"):
        return None
    boundary = "aegisvoiceboundary"
    parts = []
    for k, v in (("model", cfg.get("model", "whisper-1")),):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 f"Content-Type: application/octet-stream\r\n\r\n".encode() + audio + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if cfg.get("api_key"):
        h["Authorization"] = f"Bearer {cfg['api_key']}"
    try:
        req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/audio/transcriptions", b"".join(parts), h)
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout", 120))) as r:
            return json.loads(r.read()).get("text")
    except Exception:
        return None
