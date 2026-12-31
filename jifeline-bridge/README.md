# BRADIX · Jifeline Customer API bridge

A separate, authenticated, loopback-only bridge for garage-side Jifeline data. It does not modify or start the existing BRADIX services. Defaults to mock fixtures and local drafts. No live ticket, scan, programming, chat/control message, CSAT, or other upstream write is implemented, even if environment flags are changed.

## What works

- Allowlisted Customer API GET operations for connectors, vehicles, products, users, employees, tickets, ticket notes, channels, wallet and service-centre status. [Jifeline Customer API documentation](https://customer-api-docs-001.prd.jifeline.cloud/) is authoritative.
- Draft builders for a ticket, cart price request, vehicle-insights scan, CSAT, employee creation and channel control message. Drafts are returned only to the authorized caller; they are not persisted or submitted. They check required fields and key types, including the documented CSAT range, but do not validate the complete upstream schema.
- MCP stdio interface for local BRADIX/OpenClaw agents. It has no network listener. All mock responses are marked `source: mock` and are not real vehicle data.
- Authenticated REST API, bound to `127.0.0.1:18081`, in a standalone Compose stack. The existing PWA and existing BRADIX API are **not** connected to it: they require a separately secured server-side adapter/session before exposing Jifeline data in the UI.

Cart totals are draft-only: the bridge does not contact Jifeline to calculate actual prices. It cannot start or perform a diagnostic session.

## Deploy on the Ubuntu NUC

These commands require Docker Engine and the Docker Compose plugin already installed. They do not use the repository's installers or start its existing stack. From a checkout containing this integration:

```bash
cd ~/Bradyx/jifeline-bridge
umask 077
mkdir -p secrets
chmod 700 secrets
[ -f secrets/bridge-token ] || openssl rand -hex 32 > secrets/bridge-token
chmod 600 secrets/bridge-token
export BRIDGE_UID="$(id -u)" BRIDGE_GID="$(id -g)"
docker compose up -d --build
```

The generated bridge token is a local access secret, not a Jifeline credential. It stays in the ignored `secrets/` directory and is mounted read-only. Keep the directory and files private; this bridge holds real vehicle/customer information when live reads are eventually enabled.

Check authentication fails closed and then check mock status. The token is supplied to curl on standard input, not in the command arguments:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18081/jifeline/status
# 401
printf 'header = "Authorization: Bearer %s"\nurl = "http://127.0.0.1:18081/jifeline/status"\n' "$(cat secrets/bridge-token)" | curl -fsS --config -
# mode=mock, live_writes_enabled=false
printf 'header = "Authorization: Bearer %s"\nurl = "http://127.0.0.1:18081/jifeline/read"\n' "$(cat secrets/bridge-token)" | curl -fsS --config - -H 'Content-Type: application/json' --data '{"operation":"connectors"}'
# source=mock; fixture only
```

The bridge is not directly reachable from another device. For remote administration, use an authenticated SSH tunnel to the NUC, and protect the token. Do not publish the port, bind it to `0.0.0.0`, or place it behind an unauthenticated reverse proxy. Keep `ALLOW_EXTERNAL_SEND=false` in the existing BRADIX environment. Do not use the existing root `docker-compose.yml`, `BRADIX_DEPLOY.sh`, or one-click installers to deploy this bridge: their wider exposure and behavior are outside this isolated service.

## MCP access

On the NUC, from this directory, attach the following stdio command in the MCP host (no HTTP server required):

```json
{
  "command": "python3",
  "args": ["-m", "jifeline_bridge.mcp_stdio"],
  "cwd": "/home/ubuntu/Bradyx/jifeline-bridge",
  "env": { "JIFELINE_MOCK_MODE": "true", "JIFELINE_ALLOW_LIVE_READ": "false" }
}
```

Adjust `cwd` for the actual checkout; some MCP hosts use a different setting or require the module directory on `PYTHONPATH`. MCP tools: `jifeline_status`, `jifeline_read`, `jifeline_draft`. The MCP host's local process permissions control access to its token file and results. MCP stdio is independent of the bridge's HTTP bearer token.

## REST contract

Every endpoint requires `Authorization: Bearer <contents of secrets/bridge-token>`:

- `GET /jifeline/status`: mock/live-read mode and ID-token-file presence, never token values.
- `GET /jifeline/operations`: supported read operations and draft types.
- `POST /jifeline/read`: `{ "operation": "connectors", "id": null, "query": {"limit": 20} }`. This is a local POST that triggers only a fixed-host upstream GET in live-read mode. For per-resource calls, provide `id`; allowed query parameters and required fields match the checked-in client mapping. Example: `{"operation":"vehicle_search","query":{"vin":"..."}}`.
- `POST /jifeline/draft`: `{ "kind": "ticket", "payload": {"vin":"...","vehicle_model_id":1,"vehicle_model_variant_id":2,"connector_id":3,"product_ids":[4],"metadata":{}} }`. Returns `state: draft` and `sent: false`. For CSAT or control-message drafts supply `id` too.

No bearer token should be embedded in a browser bundle or exposed via the existing unauthenticated BRADIX API. The HTTP service does not support CORS; integration should be server-to-server over loopback with authentication.

## Provisioning and live reads

The published spec describes Cognito/OAuth and `JifelineAuthorizer`; the OTP-login response describes `id_token` as the API authentication token. It does **not** document the Partner API's `/oauth2/token` client-credentials endpoint on the Customer API host. Do not use Partner credentials as a substitute.

Once the customer account, J-ReX registration, and supported login/token mechanism are confirmed by Jifeline, place an issued Customer API ID token in `secrets/jifeline-id-token` with mode 600. This bridge accepts a pre-issued token only: it does not perform OAuth login, OTP exchange, token refresh, or automatic credential rotation. Confirm token/header behavior with the provisioned account; replace the token when it expires. Then set these values in a local, ignored `.env`:

```dotenv
JIFELINE_MOCK_MODE=false
JIFELINE_ALLOW_LIVE_READ=true
ALLOW_EXTERNAL_SEND=false
```

Restart with `docker compose up -d`, then call status and one read endpoint. Live data has `source: jifeline`. Turning on live reads never enables live writes. A future live ticket/session/control capability requires a separate implementation and explicit user approval.

## Run tests without live services

```bash
cd ~/Bradyx/jifeline-bridge
python3 -m venv /tmp/bradix-jifeline-test
/tmp/bradix-jifeline-test/bin/pip install -r requirements.txt pytest httpx
/tmp/bradix-jifeline-test/bin/python -m pytest -q
```

Tests use fixtures and injected transports; they do not call Jifeline. Docker deployment also requires an actual Docker build on the NUC.

## Source and deployment status

- OpenAPI spec: [Customer API](https://customer-api-docs-001.prd.jifeline.cloud/) (host `https://customer-api-001.prd.jifeline.cloud`). The [Partner API](https://partner-api-docs-001.prd.jifeline.cloud/) is a separate provider-side product and is out of scope.
- Target-host access is required for deployment. Live reads additionally need Customer API provisioning and a valid token.
