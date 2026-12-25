# External Zero-Trust Remote Access (No Runtime Coupling)

`personal-ai-runtime` intentionally binds **only** to loopback (`127.0.0.1` / `::1` / `localhost`) and refuses startup when `public_exposure.enabled = true`. Any remote access must sit in an external zero-trust boundary outside the runtime process.

## Option 1: Tailscale Private Mesh (Recommended)
- Keep `config/edge.toml` on `bind_host = "127.0.0.1"` and `bind_port = 8000`.
- Install Tailscale on the host and authorized client devices only; disable Funnel/public ingress.
- Proxy via `tailscale serve --bg http://127.0.0.1:8000` (tailnet-only WireGuard + SSO ACLs).
- Enforce least-privilege Tailscale ACL tags and keep `PERSONAL_AI_RUNTIME_EDGE_TOKEN` required on every request.

## Option 2: Self-Hosted `frp` with TLS/mTLS
- Copy `deploy/frp/frps.toml.example` and `deploy/frp/frpc.toml.example` outside the repo and populate secrets via root-only token files and private PKI certificates (never commit keys or tokens).
- Require mutual TLS (`certFile`, `keyFile`, `trustedCaFile`, `transport.tls.force = true`) plus file-sourced token auth.
- Point `frpc` strictly at `localIP = "127.0.0.1"`, `localPort = 8000`.
- Place an external edge proxy (OAuth2/OIDC or mTLS, IP allowlist, rate limiting, request-size cap) in front of the relay port.

## Required Controls Before Any Remote Access
1. Loopback-only runtime bind (`bind_host = "127.0.0.1"`).
2. Bearer token set strictly through `PERSONAL_AI_RUNTIME_EDGE_TOKEN`.
3. External TLS/mTLS termination + identity auth + rate limiting.
4. `aibpe` flight-recorder audit persistence and active `/v1/kill-switch` verification.
