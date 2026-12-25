from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from runtime.domain import ModelRequest, Workload
from runtime.providers import (
    OllamaError,
    OllamaModel,
    StaticModel,
    validate_loopback_url,
)


class _MockOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        req_body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path != "/api/generate":
            self.send_response(404)
            self.end_headers()
            return
        resp = json.dumps({"model": req_body["model"], "response": f"mock-ollama:{req_body['prompt']}"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


def test_ollama_rejects_non_loopback_url() -> None:
    assert validate_loopback_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert validate_loopback_url("http://localhost:11434") == "http://localhost:11434"
    for bad in ("http://example.com:11434", "http://10.0.0.2:11434", "file:///tmp/ollama"):
        with pytest.raises(ValueError):
            OllamaModel(base_url=bad)


def test_ollama_model_generates_against_mock_loopback_server() -> None:
    httpd = HTTPServer(("127.0.0.1", 0), _MockOllamaHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        model = OllamaModel(base_url=f"http://127.0.0.1:{port}", model="gemma4:test", timeout=5.0)
        out = model.generate(ModelRequest(Workload.CHAT, "hello world"))
        assert out == "mock-ollama:hello world"
        assert StaticModel(model.provider).generate(ModelRequest(Workload.CHAT, "x")) == "ollama-local:x"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_ollama_model_raises_on_unreachable_port() -> None:
    model = OllamaModel(base_url="http://127.0.0.1:1", timeout=0.5)
    with pytest.raises(OllamaError):
        model.generate(ModelRequest(Workload.CHAT, "ping"))
