"""Authenticated loopback-only HTTP bridge for BRADIX. No public docs UI."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .client import Config, ConfigurationError, CustomerClient, DRAFTS, OPERATIONS, UpstreamError


def flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"true", "1", "yes", "on"}


def create_app(client: CustomerClient | None = None, auth_file: str | None = None) -> FastAPI:
    client = client or CustomerClient(Config(
        mock=flag("JIFELINE_MOCK_MODE", True),
        allow_live_read=flag("JIFELINE_ALLOW_LIVE_READ", False),
        id_token_file=os.getenv("JIFELINE_ID_TOKEN_FILE", ""),
    ))
    auth_file = auth_file if auth_file is not None else os.getenv("BRIDGE_AUTH_TOKEN_FILE", "/run/bridge-secrets/bridge-token")
    app = FastAPI(title="BRADIX Jifeline bridge", docs_url=None, redoc_url=None, openapi_url=None)

    def authenticate(authorization: str | None = Header(default=None)) -> None:
        try:
            expected = Path(auth_file).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            expected = ""
        supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        # Fail closed if missing/short; never return or log either token.
        if (len(expected) < 32 or not expected.isascii() or not supplied or not supplied.isascii()
                or not hmac.compare_digest(supplied, expected)):
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    class ReadRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")
        operation: str = Field(max_length=64)
        id: str | None = Field(default=None, max_length=128)
        query: dict[str, Any] = Field(default_factory=dict)

    class DraftRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")
        kind: str = Field(max_length=64)
        id: str | None = Field(default=None, max_length=128)
        payload: dict[str, Any] = Field(default_factory=dict)

    # Pydantic evaluates local model annotations against module globals when
    # postponed annotations are enabled; register them for FastAPI.
    globals()["ReadRequest"] = ReadRequest
    globals()["DraftRequest"] = DraftRequest

    @app.get("/jifeline/status", dependencies=[Depends(authenticate)])
    def status() -> dict[str, Any]:
        return {"service": "bradix-jifeline", **client.status()}

    @app.get("/jifeline/operations", dependencies=[Depends(authenticate)])
    def operations() -> dict[str, Any]:
        return {"reads": sorted(OPERATIONS), "drafts": sorted(DRAFTS)}

    @app.post("/jifeline/read", dependencies=[Depends(authenticate)])
    def read(payload: ReadRequest) -> dict[str, Any]:
        try:
            return client.read(payload.operation, payload.id, payload.query)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except UpstreamError as exc:
            raise HTTPException(status_code=502, detail={"message": str(exc), "upstream_status": exc.status}) from exc

    @app.post("/jifeline/draft", dependencies=[Depends(authenticate)])
    def draft(payload: DraftRequest) -> dict[str, Any]:
        try:
            return client.draft(payload.kind, payload.payload, payload.id)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()
