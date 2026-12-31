"""Jifeline Customer API: allowlisted reads and local drafts only.

The upstream host and allowed methods are fixed; callers cannot supply a URL or
perform a ticket, scan, CSAT, chat-control or other device-affecting write.
Mock responses are explicitly labelled and never contact the network.
"""
from __future__ import annotations

import http.client
import json
import math
import re
import socket
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

HOST = "customer-api-001.prd.jifeline.cloud"
MAX_RESPONSE_BYTES = 2_000_000

# operation -> (documented path, allowed query keys, required query keys)
PAGINATION = {"offset", "limit"}
OPERATIONS: dict[str, tuple[str, set[str], set[str]]] = {
    "connectors": ("/v1/connectors", PAGINATION, set()),
    "connector": ("/v1/connectors/{id}", set(), set()),
    "connector_v2": ("/v2/connectors/{id}", set(), set()),
    "active_ticket": ("/v1/connectors/{id}/active-ticket", set(), set()),
    "user": ("/v1/users/me", set(), set()),
    "customer": ("/v1/customers/me", set(), set()),
    "branding": ("/v1/customers/me/branding-profile", set(), set()),
    "employees": ("/v1/employees", PAGINATION, set()),
    "employee": ("/v1/employees/{id}", set(), set()),
    "products": ("/v1/products", PAGINATION | {"vehicle_model_id", "vehicle_model_group_id", "vehicle_make_id", "product_group_id", "product_bundle_id", "favorites", "query"}, set()),
    "product_groups": ("/v1/product-groups", {"vehicle_model_id"}, set()),
    "product_bundles": ("/v1/product-bundles", {"product_group_id", "vehicle_model_id", "vehicle_model_variant_id"}, {"vehicle_model_id", "vehicle_model_variant_id"}),
    "product_prerequisites": ("/v1/product-prerequisites", {"vehicle_model_id", "vehicle_model_variant_id", "product_id"}, {"vehicle_model_id", "vehicle_model_variant_id", "product_id"}),
    "prepared_tickets": ("/v1/prepared-tickets", PAGINATION | {"vin"}, {"vin"}),
    "historical_tickets": ("/v1/historical-tickets", {"vin", "connector_id"}, set()),
    "historical_ticket": ("/v1/historical-tickets/{id}", set(), set()),
    "historical_vehicles": ("/v1/historical-vehicles", PAGINATION, set()),
    "ticket_notes": ("/v1/tickets/{id}/notes", set(), set()),
    "ticket_script_channel": ("/v1/tickets/{id}/customer-script-ui-channel", set(), set()),
    "channel": ("/v1/channels/{id}", set(), set()),
    "channel_messages": ("/v1/channels/{id}/messages", {"nextToken"}, set()),
    "channel_attachments": ("/v1/channel-attachments", {"channel_id", "file_reference"}, {"channel_id", "file_reference"}),
    "vehicle_search": ("/v1/vehicles/search", {"vin"}, {"vin"}),
    "vehicle_makes": ("/v1/vehicles/makes", PAGINATION, set()),
    "vehicle_make": ("/v1/vehicles/makes/{id}", set(), set()),
    "vehicle_model_groups": ("/v1/vehicles/model-groups", PAGINATION | {"vehicle_make_id"}, {"vehicle_make_id"}),
    "vehicle_model_group": ("/v1/vehicles/model-groups/{id}", set(), set()),
    "vehicle_models": ("/v1/vehicles/models", PAGINATION | {"query", "vehicle_model_group_id"}, set()),
    "vehicle_model": ("/v1/vehicles/models/{id}", set(), set()),
    "vehicle_model_variants": ("/v1/vehicles/model-variants", PAGINATION | {"vehicle_model_id"}, {"vehicle_model_id"}),
    "vehicle_model_variant": ("/v1/vehicles/model-variants/{id}", set(), set()),
    "service_center": ("/v1/service-center", set(), set()),
    "service_center_status": ("/v1/service-center-status", set(), set()),
    "wallet": ("/v1/customer-wallet", set(), set()),
    "countries": ("/v1/system/countries", set(), set()),
    "currencies": ("/v1/system/currencies", set(), set()),
}

DRAFTS: dict[str, tuple[str, str, set[str]]] = {
    "ticket": ("POST", "/v1/tickets", {"vin", "vehicle_model_id", "vehicle_model_variant_id", "connector_id", "product_ids", "metadata"}),
    "cart": ("POST", "/v1/cart/calculate-prices", {"vehicle_model_id", "vehicle_model_variant_id", "product_ids"}),
    "vehicle_scan": ("POST", "/v1/vehicle-insights/scans", {"vin", "connector_id", "vehicle"}),
    "csat": ("PUT", "/v1/tickets/{id}/csat", {"score"}),
    "employee": ("POST", "/v1/employees", {"given_name", "family_name", "username"}),
    "control_message": ("POST", "/v1/channels/{id}/actions/send-control-message", set()),
}


class BridgeError(Exception):
    pass


class ConfigurationError(BridgeError):
    pass


class UpstreamError(BridgeError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def identifier(value: Any) -> str:
    """Allow only a single safe path segment (IDs may include underscore)."""
    s = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", s):
        raise ValueError("Invalid identifier")
    return s


def build_request(operation: str, item_id: str | None, query: dict[str, Any] | None) -> str:
    if operation not in OPERATIONS:
        raise ValueError("Unknown read operation")
    path, allowed, required = OPERATIONS[operation]
    if "{id}" in path:
        if item_id is None:
            raise ValueError("This operation requires id")
        path = path.replace("{id}", identifier(item_id))
    elif item_id is not None:
        raise ValueError("This operation does not accept id")
    query = query or {}
    if not isinstance(query, dict) or set(query) - allowed:
        raise ValueError("Unsupported query parameter")
    if required - set(query):
        raise ValueError("Missing required query parameter(s): " + ", ".join(sorted(required - set(query))))
    cleaned: dict[str, str] = {}
    for key, value in query.items():
        if not isinstance(value, (str, int, bool)) or len(str(value)) > 1000 or str(value) == "":
            raise ValueError("Invalid query value")
        cleaned[key] = str(value).lower() if isinstance(value, bool) else str(value)
    if cleaned:
        path += "?" + urllib.parse.urlencode(cleaned)
    return path


def build_draft(kind: str, payload: dict[str, Any], item_id: str | None = None) -> dict[str, Any]:
    if kind not in DRAFTS or not isinstance(payload, dict):
        raise ValueError("Unknown draft type or invalid payload")
    method, path, required = DRAFTS[kind]
    missing = required - set(payload)
    if missing:
        raise ValueError("Missing required field(s): " + ", ".join(sorted(missing)))
    if kind in {"ticket", "cart"}:
        for field in ("vehicle_model_id", "vehicle_model_variant_id"):
            if type(payload[field]) is not int:
                raise ValueError(f"{field} must be an integer")
        ids = payload["product_ids"]
        if not isinstance(ids, list) or not ids or any(type(x) is not int for x in ids):
            raise ValueError("product_ids must be a non-empty list of integers")
    if kind == "ticket":
        if type(payload["connector_id"]) is not int or not isinstance(payload["metadata"], dict):
            raise ValueError("ticket connector_id must be an integer and metadata an object")
    if kind in {"ticket", "cart", "vehicle_scan"} and payload.get("vin") is not None:
        if not isinstance(payload["vin"], str) or not re.fullmatch(r"[A-Za-z0-9]{17}", payload["vin"]):
            raise ValueError("vin must contain 17 alphanumeric characters")
    if kind == "vehicle_scan":
        try:
            uuid.UUID(str(payload["connector_id"]))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("vehicle_scan connector_id must be a UUID") from exc
        vehicle = payload["vehicle"]
        if not isinstance(vehicle, dict) or not vehicle:
            raise ValueError("vehicle_scan vehicle must be a non-empty object")
        for key, value in vehicle.items():
            if key not in {"make_id", "model_id", "model_group_id", "model_variant_id"} or type(value) is not int:
                raise ValueError("vehicle_scan vehicle IDs must be documented integer fields")
    if kind == "csat":
        score = payload["score"]
        if type(score) not in {int, float} or not math.isfinite(score) or not -1 <= score <= 1:
            raise ValueError("CSAT score must be between -1 and 1")
        if payload.get("comment") is not None and not isinstance(payload["comment"], str):
            raise ValueError("CSAT comment must be a string")
        if item_id is None or not str(item_id).isdigit():
            raise ValueError("CSAT ticket id must be an integer")
    if kind == "employee" and any(not isinstance(payload[field], str) or not payload[field].strip() for field in required):
        raise ValueError("Employee name and username fields must be non-empty strings")
    if "{id}" in path:
        if item_id is None:
            raise ValueError("This draft requires id")
        path = path.replace("{id}", identifier(item_id))
    elif item_id is not None:
        raise ValueError("This draft does not accept id")
    if len(json.dumps(payload).encode()) > 64_000:
        raise ValueError("Draft too large")
    return {"state": "draft", "sent": False, "method": method, "path": path, "payload": payload,
            "note": "Local draft only; this bridge cannot submit it. Validate against the current Jifeline schema before use."}


def _read_token(path: str) -> str:
    if not path:
        raise ConfigurationError("Jifeline ID token file is not configured")
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigurationError("Jifeline ID token file is unavailable") from exc
    if not token or "\n" in token or "\r" in token:
        raise ConfigurationError("Jifeline ID token file is empty or invalid")
    return token


def https_get(path: str, token: str, timeout: float) -> tuple[int, Any]:
    """Only GET, fixed TLS host, no redirects, no proxy or user-supplied URL."""
    conn = http.client.HTTPSConnection(HOST, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise UpstreamError(502, "Jifeline response exceeds size limit")
        if not 200 <= response.status < 300:
            # Do not echo server responses, URLs, tokens, or personal data in errors.
            raise UpstreamError(response.status, "Jifeline returned a non-success status")
        if not raw:
            return response.status, {}
        try:
            return response.status, json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpstreamError(502, "Jifeline returned invalid JSON") from exc
    except (OSError, socket.timeout, http.client.HTTPException) as exc:
        raise UpstreamError(503, "Jifeline connection failed") from exc
    finally:
        conn.close()


@dataclass(frozen=True)
class Config:
    mock: bool = True
    allow_live_read: bool = False
    id_token_file: str = ""
    timeout: float = 15.0


Transport = Callable[[str, str, float], tuple[int, Any]]


class CustomerClient:
    def __init__(self, config: Config, transport: Transport = https_get):
        self.config = config
        self.transport = transport

    def status(self) -> dict[str, Any]:
        return {"mode": "mock" if self.config.mock else "live-read-only",
                "live_reads_enabled": self.config.allow_live_read and not self.config.mock,
                "live_writes_enabled": False,
                "id_token_file_present": bool(self.config.id_token_file and Path(self.config.id_token_file).is_file())}

    def read(self, operation: str, item_id: str | None = None, query: dict[str, Any] | None = None) -> dict[str, Any]:
        path = build_request(operation, item_id, query)
        if self.config.mock:
            return {"source": "mock", "operation": operation, "data": mock_data(operation)}
        if not self.config.allow_live_read:
            raise ConfigurationError("Live reads are disabled")
        token = _read_token(self.config.id_token_file)
        _, data = self.transport(path, token, self.config.timeout)
        return {"source": "jifeline", "operation": operation, "data": data}

    def draft(self, kind: str, payload: dict[str, Any], item_id: str | None = None) -> dict[str, Any]:
        return build_draft(kind, payload, item_id)


def mock_data(operation: str) -> dict[str, Any]:
    """Clearly synthetic examples; deliberately minimal rather than fake live state."""
    if operation == "connectors":
        return {"total": 1, "offset": 0, "limit": 50, "result": [{"id": 910101043, "is_online": True, "hardware_type": "j-rex", "vin_number": "JFL91010104591010"}]}
    if operation == "products":
        return {"total": 1, "result": [{"id": 52351, "name": "Example diagnostic service", "price": {"currency": "EUR", "value": 4500}}]}
    if operation == "vehicle_search":
        return {"make": {"id": 10, "name": "Example make"}, "model": {"id": 284841, "name": "Example model"}, "model_variant": {"id": 284842, "name": "Example variant"}}
    if operation == "service_center_status":
        return {"state": "opened"}
    return {"result": [], "example_only": True}
