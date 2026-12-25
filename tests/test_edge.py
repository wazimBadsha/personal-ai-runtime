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
