from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from runtime.providers import OllamaModel


class _MockEmbedHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/api/tags":
            raw = json.dumps({"models": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path == "/api/embeddings":
            prompt = str(body.get("prompt", "")).lower()
            vec = [1.0, 0.0, 0.0] if "lantern" in prompt else [0.0, 1.0, 0.0]
            raw = json.dumps({"embedding": vec}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()


def test_ollama_embed_and_doctor_cli(tmp_path: Path) -> None:
    httpd = HTTPServer(("127.0.0.1", 0), _MockEmbedHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        model = OllamaModel(base_url=f"http://127.0.0.1:{port}", model="nomic-embed-text")
        vec = model.embed("Zephyr lantern note")
        assert vec == [1.0, 0.0, 0.0]

        cfg_file = tmp_path / "edge.toml"
        cfg_file.write_text(
            'bind_host = "127.0.0.1"\nbind_port = 8000\nrate_limit_per_minute = 60\n'
            'bearer_token_env = "DOCTOR_TEST_TOKEN"\n\n[public_exposure]\nenabled = false\n',
            encoding="utf-8",
        )
        secret_val = "ULTRA_SECRET_TOKEN_VALUE"
        env = {**os.environ, "DOCTOR_TEST_TOKEN": secret_val}
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "runtime.cli",
                "doctor",
                "--config",
                str(cfg_file),
                "--data-dir",
                str(tmp_path / "data"),
                "--ollama-url",
                f"http://127.0.0.1:{port}",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        assert secret_val not in proc.stdout
        report = json.loads(proc.stdout)
        assert report["ok"] is True
        assert report["config"]["token_present"] is True
        assert report["ollama"]["reachable"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
