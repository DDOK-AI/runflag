import argparse
import os
import secrets
from pathlib import Path
from importlib.metadata import version
from flask import Flask, jsonify, request, send_from_directory
from .server import batches, insights, protocol, reports, store
from .server.teams import Problem

STATIC = Path(__file__).parent / "static"
READS = {f.__name__: f for f in (store.turns, store.sessions, store.users, store.evaluations,
                                 store.analytics, store.active, store.activity)}


def create_app(key):
    if not key or not key.isascii() or len(key) < 16:
        raise ValueError("Set RUNFLAG_API_KEY to a random ASCII value of at least 16 characters")
    app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")
    app.config.update(TRUSTED_HOSTS=["localhost", "127.0.0.1"], MAX_CONTENT_LENGTH=protocol.MAX_BODY)
    app.json.ensure_ascii = False

    @app.before_request
    def local_only():
        if request.remote_addr not in ("127.0.0.1", "::1"):
            raise Problem(403, "Local access only")
        if request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
            raise Problem(403, "Invalid origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            raise Problem(403, "Cross-site request denied")

    @app.after_request
    def private(response):
        response.headers.update({"Cache-Control":"no-store", "X-Frame-Options":"DENY",
                                 "X-Content-Type-Options":"nosniff", "Referrer-Policy":"no-referrer"})
        return response

    @app.errorhandler(Problem)
    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(detail=str(error)), getattr(error, "status", 400)

    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/api/turns/<trace>")
    def detail(trace):
        item = store.detail(trace)
        if not item:
            raise Problem(404, "Trace not found")
        return jsonify(item)

    @app.get("/api/<section>")
    def read(section):
        params = request.args.to_dict()
        for k in ("limit", "offset"):
            if k in params:
                params[k] = int(params[k])
                if not 0 <= params[k] < 2**63 or k=="limit" and not 1 <= params[k] <= 500:
                    raise ValueError("Invalid pagination")
        if section == "health":
            return jsonify(status="ok")
        if section in READS:
            return jsonify(READS[section](**params))
        if section == "reports":
            return jsonify(reports.dashboard(**params))
        if section == "prices":
            return jsonify(reports.prices())
        if section == "insights":
            return jsonify(insights.session(params))
        if section == "batches":
            return jsonify(batches.listing(params))
        raise Problem(404, "Unknown collection")

    @app.post("/api/prices")
    @app.post("/api/evaluations")
    def review():
        body = protocol.body_data(request.data, request.content_type or "", "")
        return jsonify((store.evaluate if request.path.endswith("evaluations") else reports.set_price)(body))

    @app.post("/v1/traces")
    @app.post("/api/public/otel/v1/traces")
    def ingest():
        if not secrets.compare_digest(request.headers.get("Authorization", "").encode(), ("Bearer "+key).encode()):
            raise Problem(401, "Invalid ingestion key")
        payload = protocol.body_data(request.data, request.content_type or "", request.headers.get("Content-Encoding"), telemetry=True)
        store.ingest(payload)
        if request.mimetype == "application/x-protobuf":
            return app.response_class(b"", mimetype=request.mimetype)
        return jsonify({})

    return app


def main():
    parser = argparse.ArgumentParser(description="RunFlag Community (local, single-user)")
    parser.add_argument("--port", type=int, default=18428)
    parser.add_argument("--version", action="version", version="RunFlag "+version("runflag"))
    args = parser.parse_args()
    from waitress import serve
    key = os.getenv("RUNFLAG_API_KEY")
    if not key:
        parser.error("Set RUNFLAG_API_KEY before startup. See README.md.")
    print(f"RunFlag Community http://127.0.0.1:{args.port}", flush=True)
    serve(create_app(key), host="127.0.0.1", port=args.port, max_request_body_size=protocol.MAX_BODY)


if __name__ == "__main__":
    main()
