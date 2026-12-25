"""CLI entrypoint for the loopback personal-ai-runtime daemon."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

from .config import load_daemon_config
from .providers.ollama import validate_loopback_url
from .server import build_default_services, create_server


def main() -> None:
    parser = argparse.ArgumentParser(prog="personal-ai-runtime", description="Loopback Personal AI Runtime daemon")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve")
    serve.add_argument("--config", default="config/edge.toml")
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--data-dir", default=".personal-ai-runtime")
    serve.add_argument("--ollama-url", default=None, help="Loopback Ollama URL (env: PERSONAL_AI_RUNTIME_OLLAMA_URL, default: http://127.0.0.1:11434)")
    serve.add_argument("--ollama-model", default=None, help="Ollama model name (env: PERSONAL_AI_RUNTIME_OLLAMA_MODEL, default: qwen3-vl:4b)")

    sync = sub.add_parser("sync")
    sync.add_argument("--payload", required=True)
    sync.add_argument("--config", default="config/edge.toml")
    sync.add_argument("--url", default=None)

    verify = sub.add_parser("verify-audit")
    verify.add_argument("run_id")
    verify.add_argument("--db", default=".personal-ai-runtime/flight_recorder.db")

    execute = sub.add_parser("execute", aliases=["chat"])
    execute.add_argument("--task", required=True)
    execute.add_argument("--workload", default="chat")
    execute.add_argument("--context", default="")
    execute.add_argument("--memory-query", default=None)
    execute.add_argument("--risk-score", type=float, default=0.0)
    execute.add_argument("--scope", default=None)
    execute.add_argument("--token-budget", type=int, default=500)
    execute.add_argument("--timeout", type=float, default=180.0)
    execute.add_argument("--require-approval", action="store_true")
    execute.add_argument("--run-id", default=None)
    execute.add_argument("--config", default="config/edge.toml")
    execute.add_argument("--url", default=None)

    kill_switch = sub.add_parser("kill-switch")
    kill_switch.add_argument("--action", choices=["status", "activate", "deactivate"], default="status")
    kill_switch.add_argument("--run-id", default=None)
    kill_switch.add_argument("--config", default="config/edge.toml")
    kill_switch.add_argument("--url", default=None)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--config", default="config/edge.toml")
    doctor.add_argument("--data-dir", default=".personal-ai-runtime")
    doctor.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    doctor.add_argument("--run-id", default=None)
    doctor.add_argument("--require-ollama", action="store_true")

    args = parser.parse_args()

    if args.command == "serve":
        cfg = load_daemon_config(args.config)
        port = cfg.bind_port if args.port is None else args.port
        services = build_default_services(
            cfg,
            data_dir=args.data_dir,
            ollama_url=args.ollama_url,
            ollama_model=args.ollama_model,
        )
        server = create_server(cfg.bind_host, port, services)
        print(json.dumps({"listening": f"http://{cfg.bind_host}:{server.server_address[1]}"}, sort_keys=True))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()

    elif args.command == "sync":
        cfg = load_daemon_config(args.config)
        token = os.environ[cfg.bearer_token_env]
        target = args.url or f"http://{cfg.bind_host}:{cfg.bind_port}/v1/memory/sync"
        payload = Path(args.payload).read_bytes()
        req = urllib.request.Request(
            target,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))

    elif args.command == "verify-audit":
        sqlite_mod = importlib.import_module("aibpe.sqlite_store")
        verify_mod = importlib.import_module("aibpe.verify")
        index = sqlite_mod.SQLiteIndex(args.db)
        events = index.events_for_run(args.run_id)
        ok, message = verify_mod.verify_chain(events)
        print(json.dumps({"run_id": args.run_id, "ok": ok, "message": message, "event_count": len(events)}, indent=2))
        raise SystemExit(0 if ok else 1)

    elif args.command in {"execute", "chat"}:
        cfg = load_daemon_config(args.config)
        token = os.environ[cfg.bearer_token_env]
        target = args.url or f"http://{cfg.bind_host}:{cfg.bind_port}/v1/execute"
        body: dict[str, object] = {
            "task": args.task,
            "workload": args.workload,
            "context": args.context,
            "risk_score": args.risk_score,
            "context_token_budget": args.token_budget,
            "requires_human_approval": args.require_approval,
        }
        if args.memory_query is not None:
            body["memory_query"] = args.memory_query
        if args.scope is not None:
            body["scope"] = args.scope
        if args.run_id is not None:
            body["run_id"] = args.run_id
        req = urllib.request.Request(
            target,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            print(resp.read().decode("utf-8"))

    elif args.command == "kill-switch":
        cfg = load_daemon_config(args.config)
        token = os.environ[cfg.bearer_token_env]
        target = args.url or f"http://{cfg.bind_host}:{cfg.bind_port}/v1/kill-switch"
        body = {"action": args.action}
        if args.run_id is not None:
            body["run_id"] = args.run_id
        req = urllib.request.Request(
            target,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))

    elif args.command == "doctor":
        report: dict[str, object] = {"ok": True}
        failed = False

        # 1. Config loopback safety + token presence (never log token value)
        try:
            cfg = load_daemon_config(args.config)
            report["config"] = {
                "ok": True,
                "bind_host": cfg.bind_host,
                "bind_port": cfg.bind_port,
                "bearer_token_env": cfg.bearer_token_env,
                "token_present": True,
                "rate_limit_per_minute": cfg.rate_limit_per_minute,
            }
        except ValueError as exc:
            failed = True
            report["config"] = {"ok": False, "error": str(exc)}

        # 2. Data directory + SQLite readability
        data_dir = Path(args.data_dir)
        db_checks: dict[str, object] = {}
        data_dir_exists = data_dir.exists()
        for name in ("memory.db", "control_plane.db", "flight_recorder.db"):
            db_path = data_dir / name
            if not db_path.exists():
                db_checks[name] = {"exists": False, "ok": True}
                continue
            try:
                with closing(sqlite3.connect(db_path)) as conn:
                    tables = sorted(
                        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    )
                db_checks[name] = {"exists": True, "ok": True, "tables": tables}
            except sqlite3.Error as exc:
                failed = True
                db_checks[name] = {"exists": True, "ok": False, "error": type(exc).__name__}
        report["sqlite"] = {"data_dir_exists": data_dir_exists, "writable": os.access(data_dir if data_dir_exists else data_dir.parent, os.W_OK), "dbs": db_checks}

        # 3. Optional Ollama loopback reachability
        try:
            base = validate_loopback_url(args.ollama_url)
            try:
                with urllib.request.urlopen(f"{base}/api/tags", timeout=2.0) as resp:
                    ollama_ok = 200 <= resp.status < 300
                report["ollama"] = {"loopback_valid": True, "reachable": ollama_ok}
            except (urllib.error.URLError, TimeoutError, OSError):
                report["ollama"] = {"loopback_valid": True, "reachable": False}
                if args.require_ollama:
                    failed = True
        except ValueError as exc:
            failed = True
            report["ollama"] = {"loopback_valid": False, "reachable": False, "error": str(exc)}

        # 4. Optional aibpe chain verification
        flight_db = data_dir / "flight_recorder.db"
        if args.run_id:
            try:
                sqlite_mod = importlib.import_module("aibpe.sqlite_store")
                verify_mod = importlib.import_module("aibpe.verify")
                index = sqlite_mod.SQLiteIndex(flight_db)
                ok, msg = verify_mod.verify_chain(index.events_for_run(args.run_id))
                report["aibpe"] = {"available": True, "run_id": args.run_id, "ok": ok, "message": msg}
                if not ok:
                    failed = True
            except ModuleNotFoundError:
                failed = True
                report["aibpe"] = {"available": False, "ok": False, "error": "aibpe_not_installed"}
        else:
            try:
                importlib.import_module("aibpe.verify")
                report["aibpe"] = {"available": True, "ok": True}
            except ModuleNotFoundError:
                report["aibpe"] = {"available": False, "ok": True}

        report["ok"] = not failed
        print(json.dumps(report, indent=2, sort_keys=True))
        raise SystemExit(0 if not failed else 1)


if __name__ == "__main__":
    main()
