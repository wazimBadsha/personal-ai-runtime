"""CLI entrypoint for the loopback personal-ai-runtime daemon."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import urllib.request
from pathlib import Path

from .config import load_daemon_config
from .server import build_default_services, create_server


def main() -> None:
    parser = argparse.ArgumentParser(prog="personal-ai-runtime", description="Loopback Personal AI Runtime daemon")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve")
    serve.add_argument("--config", default="config/edge.toml")
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--data-dir", default=".personal-ai-runtime")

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
    execute.add_argument("--require-approval", action="store_true")
    execute.add_argument("--run-id", default=None)
    execute.add_argument("--config", default="config/edge.toml")
    execute.add_argument("--url", default=None)

    kill_switch = sub.add_parser("kill-switch")
    kill_switch.add_argument("--action", choices=["status", "activate", "deactivate"], default="status")
    kill_switch.add_argument("--run-id", default=None)
    kill_switch.add_argument("--config", default="config/edge.toml")
    kill_switch.add_argument("--url", default=None)

    args = parser.parse_args()

    if args.command == "serve":
        cfg = load_daemon_config(args.config)
        port = cfg.bind_port if args.port is None else args.port
        services = build_default_services(cfg, data_dir=args.data_dir)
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
        with urllib.request.urlopen(req, timeout=30) as resp:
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


if __name__ == "__main__":
    main()
