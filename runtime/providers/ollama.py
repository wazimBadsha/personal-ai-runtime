"""Loopback-only Ollama ModelPort and redacted external escalation adapter."""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any, Protocol
from urllib.parse import urlparse

from runtime.domain import ModelRequest, Provider, ProviderKind


class OllamaError(RuntimeError):
    """Raised on invalid URL, transport failure, or malformed Ollama response."""


def validate_loopback_url(base_url: str) -> str:
    """Restrict base_url strictly to http(s) on 127.0.0.1, ::1, or localhost."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"invalid loopback URL: {base_url!r}")
    host = parsed.hostname.lower()
    if host != "localhost":
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise ValueError(f"Ollama base_url must target loopback only, got {host!r}")
    return base_url.rstrip("/")


class OllamaModel:
    """Stdlib urllib.request client implementing ModelPort against loopback Ollama."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "gemma4:latest",
        timeout: float = 30.0,
        provider_name: str = "ollama-local",
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.model = model
        self.timeout = float(timeout)
        self.provider = Provider(provider_name, ProviderKind.LOCAL, healthy=True)

    def _post_json(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OllamaError(f"Ollama request failed: {exc}") from exc
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaError("Ollama returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise OllamaError("Ollama response must be a JSON object")
        return parsed

    def generate(self, request: ModelRequest) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": request.payload,
            "stream": False,
        }
        result = self._post_json("/api/generate", payload)
        text = result.get("response")
        if not isinstance(text, str):
            msg = result.get("message")
            if isinstance(msg, Mapping) and isinstance(msg.get("content"), str):
                text = msg["content"]
            else:
                raise OllamaError("Ollama response missing 'response' text")
        return text

    def embed(self, text: str, model: str | None = None) -> list[float]:
        """Request an embedding vector from loopback Ollama /api/embeddings."""
        payload = {"model": model or self.model, "prompt": text}
        result = self._post_json("/api/embeddings", payload)
        embedding = result.get("embedding")
        if not isinstance(embedding, list) or not embedding:
            raise OllamaError("Ollama response missing non-empty 'embedding' list")
        try:
            return [float(value) for value in embedding]
        except (TypeError, ValueError) as exc:
            raise OllamaError("Ollama embedding contains non-numeric values") from exc


class EscalationAdapter(Protocol):
    """Pluggable external escalation interface receiving ONLY redacted resolve_with_egress() payloads."""

    def invoke_redacted(
        self,
        provider: Provider,
        redacted_payload: Mapping[str, Any],
    ) -> str:
        ...
