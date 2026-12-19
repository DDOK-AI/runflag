import argparse
import json
from getpass import getpass
from urllib.parse import urlsplit
from werkzeug.security import check_password_hash, generate_password_hash
import os
import secrets
from pathlib import Path
from importlib.metadata import version
from flask import Flask, jsonify, request, send_from_directory
from .server import projects, teams, batches, insights, protocol, reports, store
from .server.teams import Problem

STATIC = Path(__file__).parent / "static"
READS = {f.__name__: f for f in (store.turns, store.sessions, store.users, store.evaluations,
                                 store.analytics, store.active, store.activity)}


def create_app(key, auth=None):
    mode = auth or os.getenv("RUNFLAG_AUTH_MODE", "local")
    if mode not in ("local", "password", "proxy"):
        raise ValueError("Unknown authentication mode")
    origin = os.getenv("RUNFLAG_PUBLIC_URL", "").rstrip("/")
    hosts = ["localhost", "127.0.0.1"]
    if mode == "local" and origin:
        raise ValueError("Choose password or proxy authentication for a shared URL")
    if mode != "local":
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path or url.query or url.fragment or not origin.isascii()
                or any(c.isspace() for c in origin) or not url.port and ":" in url.netloc):
            raise ValueError("Set RUNFLAG_PUBLIC_URL to the HTTPS origin")
        hosts = [url.hostname]
    if mode == "password":
        users = json.loads(Path(os.environ["RUNFLAG_USERS_FILE"]).read_text(encoding="utf8"))
        if not isinstance(users, dict) or not users or not all(
            name and ":" not in name and isinstance(value, str) and value.startswith("scrypt:")
            for name, value in users.items()
        ):
            raise ValueError("Expected a JSON object of usernames and scrypt hashes")
        fallback = generate_password_hash(secrets.token_urlsafe(32), method="scrypt")
    if mode == "proxy":
        token = os.environ.get("RUNFLAG_PROXY_SECRET", "")
        if len(token) < 32 or not token.isascii() or token == key or any(c.isspace() for c in token):
            raise ValueError("Configure a distinct, random RUNFLAG_PROXY_SECRET")

    if not key or not key.isascii() or len(key) < 16:
        raise ValueError("Set RUNFLAG_API_KEY to a random ASCII value of at least 16 characters")
    app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")
    app.config.update(TRUSTED_HOSTS=hosts, MAX_CONTENT_LENGTH=protocol.MAX_BODY)
    app.json.ensure_ascii = False

    @app.before_request
    def local_only():
        if request.remote_addr not in ("127.0.0.1", "::1"):
            raise Problem(403, "Local access only")
        expected = request.host_url.rstrip("/") if mode == "local" else origin
        if mode != "local" and request.host.lower() != url.netloc.lower():
            raise Problem(403, "Invalid host")
        if request.headers.get("Origin", expected) != expected:
            raise Problem(403, "Invalid origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            raise Problem(403, "Cross-site request denied")

        if mode == "local" or request.endpoint == "ingest":
            return
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.headers.get("Origin"):
            raise Problem(403, "Origin required")
        if mode == "proxy":
            verified = request.headers.get("X-RunFlag-Proxy", "").encode()
            if not secrets.compare_digest(verified, token.encode()) or not request.headers.get("X-RunFlag-User", "").strip():
                raise Problem(403, "SSO authentication required")
        else:
            login = request.authorization
            if login and login.type == "basic":
                valid = check_password_hash(users.get(login.username, fallback), login.password or "")
                if valid and login.username in users:
                    return
            return "", 401, {"WWW-Authenticate": 'Basic realm="RunFlag", charset="UTF-8"'}

    @app.before_request
    def scope():
        if request.endpoint == "ingest":
            return
        project = request.headers.get("X-RunFlag-Workspace", "local")
        if project != "local" and not projects.exists(project):
            raise Problem(404, "Project not found")
        request.scope_token = teams.current.set(teams.Identity(workspace=project))

    @app.teardown_request
    def reset(_error):
        token = request.__dict__.pop("scope_token", None)
        if token is not None:
            teams.current.reset(token)

    @app.route("/api/projects", methods=["GET", "POST"])
    def directory():
        if request.method == "GET":
            return jsonify(projects.listing())
        return jsonify(projects.manage(request.get_json(), teams.current.get().workspace))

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

    @app.get("/p/<project>/")
    def project_page(project):
        if project != "local" and not projects.exists(project):
            raise Problem(404, "Project not found")
        return index()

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
        auth_header = request.headers.get("Authorization", "")
        project = "local" if secrets.compare_digest(auth_header.encode(), ("Bearer "+key).encode()) else projects.resolve(auth_header)
        if not project:
            raise Problem(401, "Invalid ingestion key")
        if request.headers.get("X-RunFlag-Workspace", project) != project:
            raise Problem(409, "Project mismatch")
        request.scope_token = teams.current.set(teams.Identity(workspace=project))
        payload = protocol.body_data(request.data, request.content_type or "", request.headers.get("Content-Encoding"), telemetry=True)
        store.ingest(payload)
        if request.mimetype == "application/x-protobuf":
            return app.response_class(b"", mimetype=request.mimetype)
        return jsonify({})

    return app


def main():
    parser = argparse.ArgumentParser(description="RunFlag Community")
    parser.add_argument("--port", type=int, default=18428)
    parser.add_argument("--version", action="version", version="RunFlag "+version("runflag"))
    parser.add_argument("--auth", choices=("local", "password", "proxy"))
    parser.add_argument("--hash-password", action="store_true")
    args = parser.parse_args()
    if args.hash_password:
        password = getpass("New password: ")
        if len(password) < 12 or password != getpass("Confirm password: "):
            parser.error("Use at least 12 characters and confirm the same password.")
        print(generate_password_hash(password, method="scrypt"))
        return
    from waitress import serve
    key = os.getenv("RUNFLAG_API_KEY")
    if not key:
        parser.error("Set RUNFLAG_API_KEY before startup. See README.md.")
    print(f"RunFlag Community http://127.0.0.1:{args.port}", flush=True)
    serve(create_app(key, args.auth), host="127.0.0.1", port=args.port, max_request_body_size=protocol.MAX_BODY)


if __name__ == "__main__":
    main()
