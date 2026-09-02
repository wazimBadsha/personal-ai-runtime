# Personal AI Runtime

A runnable reference implementation of a user-controlled personal AI runtime built around:

- persistent local memory
- human-readable Markdown memory
- SQLite indexing
- workload-level model routing
- explicit `local_only` policy enforcement
- scoped tool execution
- durable workflow state
- bounded worker orchestration
- backend-mediated integration ports

This repository is an engineering implementation, not an educational pseudocode project.

## Architecture

```text
                     ┌──────────────────────────┐
                     │       HTTP / CLI         │
                     └────────────┬─────────────┘
                                  │
                     ┌────────────▼─────────────┐
                     │      Application Layer    │
                     │ Memory / Routing / Agent  │
                     │ Workflow / Orchestration  │
                     └───────┬─────────┬─────────┘
                             │         │
              ┌──────────────▼───┐ ┌──▼────────────────┐
              │ Domain Ports      │ │ Policy Boundary   │
              │ Model / Tool /    │ │ standard/local_  │
              │ Integration       │ │ only             │
              └───────┬───────────┘ └───────────────────┘
                      │
        ┌─────────────┼──────────────────┐
        │             │                  │
┌───────▼──────┐ ┌────▼─────────┐ ┌─────▼────────────┐
│ SQLite       │ │ Model Router │ │ Tool Registry    │
│ + Markdown   │ │ local/cloud  │ │ scoped execution │
└──────────────┘ └──────────────┘ └──────────────────┘
```

The core is intentionally provider-neutral. A local model adapter, hosted provider, or BYOK provider can implement the same model port. The policy layer decides whether a route is permitted before any provider is called.

## Runtime boundaries

| Boundary | Responsibility |
|---|---|
| `memory` | Canonical records, chunk persistence, retrieval |
| `routing` | Workload-to-provider selection and health-gated fallback |
| `policy` | Prevents cloud inference in `local_only` mode |
| `tools` | Capability registration and scope checks |
| `workflows` | Durable state transitions and resumable execution |
| `orchestrator` | Bounded workers, retries, cancellation, result tracking |
| `integrations` | External-service access behind a backend port |

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

The test suite is the primary verification gate.

## Design decisions

### Memory

Memory is stored twice by design:

1. SQLite is the indexed runtime store.
2. Markdown is the user-readable source representation.

Writes use deterministic IDs and atomic Markdown replacement. SQLite rows retain provenance and content hashes.

### Routing

Routing is workload-specific. A task can require `chat`, `reasoning`, `embedding`, or `vision`.

`local_only` is a policy, not a preference. A route that resolves to a cloud provider is rejected before the provider adapter is invoked.

### Orchestration

Workers have explicit lifecycle states and bounded concurrency. Every job has an idempotency key. Retries only occur for retryable failures.

### Tools

Tools are registered with scopes. A worker cannot invoke a tool unless its execution context contains the required scope.

## Repository status

The project is intentionally small enough to audit but complete enough to exercise the architectural boundaries in tests.
