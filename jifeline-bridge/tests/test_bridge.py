import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from jifeline_bridge.app import create_app
from jifeline_bridge.client import (
    Config, ConfigurationError, CustomerClient, DRAFTS, OPERATIONS, UpstreamError, build_request,
)

TOKEN = "a" * 64
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def http(tmp_path):
    token = tmp_path / "bridge-token"
    token.write_text(TOKEN)
    return TestClient(create_app(CustomerClient(Config()), str(token)))


def test_auth_denies_all_endpoints(http):
    assert http.get("/jifeline/status").status_code == 401
    assert http.get("/jifeline/operations").status_code == 401
    assert http.post("/jifeline/read", json={"operation": "connectors"}).status_code == 401
    assert http.post("/jifeline/draft", json={"kind": "control_message", "id": "1", "payload": {}}).status_code == 401
    assert http.get("/docs").status_code == 404
    assert http.get("/openapi.json").status_code == 404
    assert http.get("/jifeline/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_missing_or_short_secret_fails_closed(tmp_path):
    file = tmp_path / "token"
    client = TestClient(create_app(CustomerClient(Config()), str(file)))
    assert client.get("/jifeline/status", headers=HEADERS).status_code == 401
    file.write_text("short")
    assert client.get("/jifeline/status", headers={"Authorization": "Bearer short"}).status_code == 401


def test_mock_is_labeled_and_never_calls_transport(http):
    status = http.get("/jifeline/status", headers=HEADERS)
    assert status.json()["mode"] == "mock"
    assert status.json()["live_writes_enabled"] is False
    assert status.headers["cache-control"] == "no-store"
    result = http.post("/jifeline/read", headers=HEADERS, json={"operation": "connectors"})
    assert result.status_code == 200
    assert result.json()["source"] == "mock"
    assert result.json()["data"]["result"][0]["id"] == 910101043
    def bomb(*args):
        raise AssertionError("mock called network")
    assert CustomerClient(Config(mock=True), bomb).read("products")["source"] == "mock"


def test_all_drafts_stay_local_even_if_live_read_enabled(tmp_path):
    def bomb(*args):
        raise AssertionError("draft contacted network")
    client = CustomerClient(Config(mock=False, allow_live_read=True, id_token_file="/nonexistent"), bomb)
    examples = {
        "ticket": ({"vin": "JFL91010104591010", "vehicle_model_id": 1, "vehicle_model_variant_id": 2, "connector_id": 3, "product_ids": [4], "metadata": {}}, None),
        "cart": ({"vehicle_model_id": 1, "vehicle_model_variant_id": 2, "product_ids": [4]}, None),
        "vehicle_scan": ({"vin": "JFL91010104591010", "connector_id": "344bafb4-cc5e-425e-afb7-3f061961edec", "vehicle": {"make_id": 1}}, None),
        "csat": ({"score": 1}, "3"),
        "employee": ({"given_name": "A", "family_name": "B", "username": "fixture@example.test"}, None),
        "control_message": ({}, "3"),
    }
    for kind, (payload, item_id) in examples.items():
        response = client.draft(kind, payload, item_id)
        assert response["state"] == "draft" and response["sent"] is False
        assert response["payload"] == payload
    assert set(examples) == set(DRAFTS)


def test_write_enable_environment_has_no_effect(monkeypatch, http):
    monkeypatch.setenv("JIFELINE_ALLOW_LIVE_WRITE", "true")
    monkeypatch.setenv("ALLOW_EXTERNAL_SEND", "true")
    response = http.post("/jifeline/draft", headers=HEADERS,
        json={"kind": "vehicle_scan", "payload": {"vin": "JFL91010104591010", "connector_id": "344bafb4-cc5e-425e-afb7-3f061961edec", "vehicle": {"make_id": 1}}})
    assert response.json()["sent"] is False
    # No endpoint exists that submits a ticket or sends a control message.
    assert http.post("/jifeline/tickets", headers=HEADERS, json={}).status_code == 404


def test_path_and_query_validation():
    assert build_request("connector", "3", {}) == "/v1/connectors/3"
    assert build_request("vehicle_search", None, {"vin": "A&B"}) == "/v1/vehicles/search?vin=A%26B"
    for item in ("../../tickets", "x?y", "x%2Fy", "x/y", "https://example.com"):
        with pytest.raises(ValueError):
            build_request("connector", item, {})
    with pytest.raises(ValueError):
        build_request("vehicle_search", None, {})
    with pytest.raises(ValueError):
        build_request("connectors", None, {"url": "http://example.com"})
    with pytest.raises(ValueError):
        build_request("arbitrary", None, {})


def test_reads_require_explicit_live_enable_and_token_file(tmp_path):
    calls = []
    def transport(path, token, timeout):
        calls.append((path, token, timeout))
        return 200, {"result": []}
    token = tmp_path / "id-token"
    token.write_text("fake-id-token")
    c = CustomerClient(Config(mock=False, allow_live_read=False, id_token_file=str(token)), transport)
    with pytest.raises(ConfigurationError):
        c.read("connectors")
    assert calls == []
    c = CustomerClient(Config(mock=False, allow_live_read=True, id_token_file=str(token)), transport)
    assert c.read("connectors", query={"limit": 5})["source"] == "jifeline"
    assert calls == [("/v1/connectors?limit=5", "fake-id-token", 15.0)]


def test_protected_read_draft_validation(http):
    assert http.post("/jifeline/read", headers=HEADERS, json={"operation": "vehicle_search"}).status_code == 400
    assert http.post("/jifeline/read", headers=HEADERS, json={"operation": "ticket_submit"}).status_code == 400
    assert http.post("/jifeline/draft", headers=HEADERS, json={"kind": "ticket", "payload": {}}).status_code == 400
    assert http.post("/jifeline/draft", headers=HEADERS, json={"kind": "csat", "id": "3", "payload": {"score": 4}}).status_code == 400
    assert http.post("/jifeline/draft", headers=HEADERS, json={"kind": "vehicle_scan", "payload": {"vin": "JFL91010104591010", "connector_id": "invalid", "vehicle": {}}}).status_code == 400
    response = http.post("/jifeline/draft", headers=HEADERS, json={"kind": "csat", "id": "3", "payload": {"score": 1}})
    assert response.json()["path"] == "/v1/tickets/3/csat"
    assert response.json()["sent"] is False


def test_mcp_stdio_mock_and_draft():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jifeline_read", "arguments": {"operation": "connectors"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "jifeline_draft", "arguments": {"kind": "control_message", "id": "3", "payload": {}}}},
    ]
    env = {**os.environ, "JIFELINE_MOCK_MODE": "true"}
    result = subprocess.run([sys.executable, "-m", "jifeline_bridge.mcp_stdio"], input="\n".join(map(json.dumps, messages)) + "\n", text=True, capture_output=True, env=env, check=True)
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert responses[0]["result"]["protocolVersion"] == "2025-03-26"
    assert {t["name"] for t in responses[1]["result"]["tools"]} == {"jifeline_status", "jifeline_read", "jifeline_draft"}
    assert json.loads(responses[2]["result"]["content"][0]["text"])["source"] == "mock"
    assert json.loads(responses[3]["result"]["content"][0]["text"])["sent"] is False
