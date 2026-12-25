import hashlib

import pytest

from runtime.edge import EdgeConfig, LoopbackEdge


def test_loopback_edge_rejects_public_bind():
    with pytest.raises(ValueError):
        LoopbackEdge(EdgeConfig(bind_host="0.0.0.0"))


def test_loopback_edge_requires_bearer_token():
    token_hash = hashlib.sha256(b"test-token").hexdigest()
    edge = LoopbackEdge(EdgeConfig(bearer_token_sha256=token_hash))
    edge.guard("127.0.0.1", "Bearer test-token")
    with pytest.raises(PermissionError):
        edge.guard("127.0.0.1", None)


def test_loopback_edge_rejects_remote_host():
    edge = LoopbackEdge(EdgeConfig(bearer_token_sha256=hashlib.sha256(b"test-token").hexdigest()))
    with pytest.raises(PermissionError):
        edge.guard("10.0.0.4", "Bearer test-token")


def test_loopback_edge_rejects_non_positive_rate_limit():
    with pytest.raises(ValueError):
        LoopbackEdge(EdgeConfig(rate_limit_per_minute=0))


def test_loopback_edge_enforces_sliding_window_rate_limit():
    now = [100.0]
    token_hash = hashlib.sha256(b"test-token").hexdigest()
    edge = LoopbackEdge(
        EdgeConfig(bearer_token_sha256=token_hash, rate_limit_per_minute=2),
        clock=lambda: now[0],
    )
    edge.guard("127.0.0.1", "Bearer test-token")
    now[0] = 110.0
    edge.guard("127.0.0.1", "Bearer test-token")
    with pytest.raises(PermissionError, match="rate limit"):
        edge.guard("127.0.0.1", "Bearer test-token")

    # Window slides forward past the first request timestamp (100.0).
    now[0] = 160.1
    edge.guard("127.0.0.1", "Bearer test-token")
