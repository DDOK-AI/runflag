# RunFlag Community

Run an agent trace explorer locally or share one workspace behind an internal HTTPS proxy. Collect OTLP/HTTP traces, inspect spans and sessions, compare batch runs, review outcomes and track model costs in SQLite. The dashboard is in Korean.

## Coding agents

[Connect Claude Code or Codex with RunFlag hooks](AGENTS.md). Choose turn-only, tool or subagent events and review the setup before making any changes.

## Quick start

Use Python 3.12 or newer on a trusted, single-user workstation. Install with `python -m pip install runflag`. Generate a random ingestion key and start the server in the same terminal.

PowerShell

```powershell
$env:RUNFLAG_API_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
runflag
```

Linux and macOS

```sh
export RUNFLAG_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
runflag
```

Open [the dashboard](http://127.0.0.1:18428/). In your application's environment set the same key securely. Set `RUNFLAG_ENDPOINT` to `http://127.0.0.1:18428` or pass it directly.

```python
from runflag import Client

client = Client(endpoint="http://127.0.0.1:18428")
with client.turn("Review", session_id="demo", user_id="local") as turn:
    turn.log("Document checked")
```

For OTLP exporters, use `POST /v1/traces` with a bearer token. JSON and protobuf are supported. See the [Python SDK](runflag_sdk/README.md) and [TypeScript SDK](typescript/README.md).

## Trace a backend

Install `pip install "runflag[http]>=0.1.3" fastapi httpx` in each service. Use `from runflag import register` and see the [FastAPI example](runflag_sdk/README.md#fastapi-and-remote-agents) for distributed tracing.

## Choose authentication at setup

The server always listens on loopback. Use `runflag --auth local` (default) on your own computer only. For shared installations, use a same-host HTTPS reverse proxy, preserve the external Host and Origin, restrict ingress to your network, and set `RUNFLAG_PUBLIC_URL=https://traces.example.org`. Persist your choice with `RUNFLAG_AUTH_MODE`. Every signed-in user shares one workspace and may submit reviews and price changes. All modes require a separate ingestion bearer key.

* **password** — Run `runflag --hash-password` for each account. Save a JSON object mapping usernames to the returned scrypt hashes in a private file outside the repository. Set `RUNFLAG_USERS_FILE` to its path and start `runflag --auth password`. Forward Authorization, rate-limit logins at the proxy and restart after account changes. Browsers cache HTTP Basic credentials.
* **proxy** — Configure the SSO proxy to authenticate users, restrict the allowed group and overwrite client-supplied `X-RunFlag-User` and `X-RunFlag-Proxy` headers with the verified identity and a dedicated random secret of at least 32 characters. Set the same `RUNFLAG_PROXY_SECRET` on the server and start `runflag --auth proxy`. Keep the secret out of request logs. Without both headers the dashboard rejects requests. Proxy only the two exact ingestion POST paths separately if SDK access is needed. Preserve the ingestion Authorization header.

## Local access and data

Local mode trusts processes on the same computer. Never publish local mode through a proxy. Trace content can contain sensitive text. Set `RUNFLAG_OTLP_MODE=metadata` before collecting if content is unnecessary. Use a fresh database for Community. The default is `~/.runflag/community.sqlite3`. Set `RUNFLAG_DB` to override it. Stop the server before copying its database and any WAL files.

## Build from source

Use Node.js 22.12+ and Python 3.12+. From a clean checkout run

```sh
npm ci --prefix frontend
npm run build --prefix frontend
python -m pip install .
python -m unittest discover -s tests
```

The web build writes static assets into `runflag/static`. The Python distribution includes these assets. For the Node SDK, run `pnpm install --frozen-lockfile` and `pnpm test` inside `typescript`.

## Licensing

Starting with Community 0.1.1, the server and dashboard are source-available under [Elastic License 2.0](LICENSE). You may run, modify and redistribute them, including for internal business use. Preserve notices, include the license when distributing copies, and mark modified copies prominently. Do not offer third parties a hosted or managed service that exposes a substantial set of the software's features. License key protections must remain intact. See the full license for all terms.

Client SDKs from 1.5.1 use Apache License 2.0. See the [Python client license](runflag_sdk/LICENSE), [TypeScript client license](typescript/LICENSE) and [NOTICE](NOTICE). Prior releases retain their original terms.


## Projects (Community 0.1.4+)

Open the dashboard root to search or create projects. Existing traces and the server startup key stay in the default project. Open a new project → Project settings (프로젝트 설정) → Issue write key (쓰기 키 발급). Save the key immediately. Set RUNFLAG_API_KEY on the sending service and restart it. Keep the same server origin in RUNFLAG_ENDPOINT. Opening a project in the browser never changes the sender. Send a test trace and verify the destination before switching production traffic. Revoking a project key stops ingestion with that key.

Turns, sessions, batches and users share the project's live and 24-hour overview. Batch progress is listed separately. Community refreshes every five seconds. All dashboard users can see and administer every project. Separate installations are required for mutually untrusted groups. Back up the original database and the adjacent <database filename>.projects directory together while the server is stopped. Keep both when upgrading.
