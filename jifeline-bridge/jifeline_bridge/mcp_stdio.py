"""MCP JSON-RPC over stdio; no network listener and no live write tools."""
from __future__ import annotations

import json
import os
import sys
from typing import Any

from .client import Config, CustomerClient, ConfigurationError, DRAFTS, OPERATIONS, UpstreamError


def flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"true", "1", "yes", "on"}


def main() -> None:
    client = CustomerClient(Config(mock=flag("JIFELINE_MOCK_MODE", True),
                                   allow_live_read=flag("JIFELINE_ALLOW_LIVE_READ", False),
                                   id_token_file=os.getenv("JIFELINE_ID_TOKEN_FILE", "")))
    tools = [
        {"name": "jifeline_status", "description": "Show mock/live read mode and hard-disabled live writes", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "jifeline_read", "description": "Read an allowlisted Jifeline Customer API resource; results identify mock or live source", "inputSchema": {"type": "object", "required": ["operation"], "properties": {"operation": {"type": "string", "enum": sorted(OPERATIONS)}, "id": {"type": "string"}, "query": {"type": "object"}}}},
        {"name": "jifeline_draft", "description": "Build a local-only draft; never transmits to Jifeline", "inputSchema": {"type": "object", "required": ["kind", "payload"], "properties": {"kind": {"type": "string", "enum": sorted(DRAFTS)}, "id": {"type": "string"}, "payload": {"type": "object"}}}},
    ]
    for line in sys.stdin:
        try:
            message = json.loads(line)
            method, msg_id = message.get("method"), message.get("id")
            if msg_id is None:
                continue
            params = message.get("params") or {}
            if method == "initialize":
                # Support the protocol version requested by the client when known.
                requested = params.get("protocolVersion")
                version = requested if requested in {"2024-11-05", "2025-03-26", "2025-06-18"} else "2024-11-05"
                result: Any = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": {"name": "bradix-jifeline", "version": "1.0.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                try:
                    if name == "jifeline_status":
                        data = client.status()
                    elif name == "jifeline_read":
                        data = client.read(args["operation"], args.get("id"), args.get("query"))
                    elif name == "jifeline_draft":
                        data = client.draft(args["kind"], args["payload"], args.get("id"))
                    else:
                        raise ValueError("Unknown tool")
                    result = {"content": [{"type": "text", "text": json.dumps(data)}], "isError": False}
                except (ValueError, KeyError, TypeError, ConfigurationError, UpstreamError) as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "Method not found"}}) + "\n")
                sys.stdout.flush()
                continue
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
            sys.stdout.flush()
        except (json.JSONDecodeError, AttributeError, TypeError):
            # Invalid input must not expose stack traces or secrets on stdout.
            continue


if __name__ == "__main__":
    main()
