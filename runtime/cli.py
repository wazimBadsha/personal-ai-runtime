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


if __name__ == "__main__":
    main()
