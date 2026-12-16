# RunFlag Community

Run a single-user agent trace explorer on your own computer. Collect OTLP/HTTP traces, inspect spans and sessions, compare batch runs, review outcomes and track model costs in SQLite. The dashboard is in Korean.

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

## Local access and data

The UI and review API trust local processes. Only ingestion uses a bearer token. Do not expose this service through a public proxy or shared network. Trace content can contain sensitive text. Set `RUNFLAG_OTLP_MODE=metadata` before collecting if content is unnecessary. Use a fresh database for Community. The default is `~/.runflag/community.sqlite3`. Set `RUNFLAG_DB` to override it. Stop the server before copying its database and any WAL files.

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
