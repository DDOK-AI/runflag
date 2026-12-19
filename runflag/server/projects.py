"""Community shares dashboard access. Each project has an independent SQLite file."""
from contextlib import closing, contextmanager
import hashlib
import secrets
import sqlite3
from . import teams


@contextmanager
def catalog():
    token = teams.current.set(teams.Identity())
    try:
        path = teams.database_path(None)
    finally:
        teams.current.reset(token)
    directory = path.parent / (path.name + ".projects")
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "catalog.sqlite3", timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT UNIQUE, digest BLOB UNIQUE)")
        yield db


def exists(project):
    with catalog() as db:
        return bool(db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone())


def resolve(header):
    if not header.startswith("Bearer sw_"):
        return None
    with catalog() as db:
        row = db.execute("SELECT id FROM projects WHERE digest=?",
                         (hashlib.sha256(header[7:].encode()).digest(),)).fetchone()
        return row[0] if row else None


def listing():
    with catalog() as db:
        return [{"id":"local","name":"기본 프로젝트"}] + [
            {"id":i, "name":n, "active":bool(a)} for i,n,a in
            db.execute("SELECT id,name,digest IS NOT NULL FROM projects ORDER BY rowid")]


def manage(body, current):
    if not isinstance(body, dict):
        raise teams.Problem(400, "Invalid request")
    action = body.get("action")
    with catalog() as db:
        if action == "create":
            name = body.get("name")
            if not isinstance(name,str) or not 1 <= len(name.strip()) <= 80 or name.strip()=="기본 프로젝트":
                raise teams.Problem(400, "다른 프로젝트 이름을 입력하세요.")
            project = secrets.token_hex(16)
            try:
                db.execute("INSERT INTO projects(id,name) VALUES(?,?)", (project,name.strip()))
            except sqlite3.IntegrityError as exc:
                raise teams.Problem(409, "이미 사용 중인 이름입니다.") from exc
            return {"id":project}
        if action in ("issue","revoke") and current != "local" and body.get("id") == current:
            value = "sw_" + secrets.token_urlsafe(32) if action=="issue" else None
            result = db.execute("UPDATE projects SET digest=? WHERE id=? AND (digest IS NULL OR ? IS NULL)",
                                (hashlib.sha256(value.encode()).digest() if value else None, current, value))
            if result.rowcount != 1:
                raise teams.Problem(409, "키 상태를 새로고침하세요.")
            return {"value":value}
    raise teams.Problem(400, "Invalid project action")
