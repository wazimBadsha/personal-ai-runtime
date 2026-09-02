from runtime.integrations import BackendIntegration


def test_external_service_access_is_behind_backend_port():
    backend = BackendIntegration()
    response = backend.call("calendar", "list_events", {"limit": 10})
    assert response["accepted"] is True
    assert backend.calls == [("calendar", "list_events", {"limit": 10})]
