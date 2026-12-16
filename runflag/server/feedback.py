"""Human review queue and exportable score annotations. All reads use the caller's team."""

import json
from contextlib import closing

from . import teams

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_notes (
    score_id INTEGER PRIMARY KEY REFERENCES scores(id) ON DELETE CASCADE,
    reviewer TEXT NOT NULL, tags TEXT NOT NULL, correction TEXT NOT NULL,
    example TEXT
);
CREATE INDEX IF NOT EXISTS score_mode_by_target ON scores(scope,mode,target_id,id);
"""


def save(conn, body, item):
    tags = body.get("tags", [])
    if (
        not isinstance(tags, list)
        or len(tags) > 12
        or any(
            not isinstance(tag, str)
            or not 1 <= len(tag.strip()) <= 40
            or not tag.isprintable()
            for tag in tags
        )
    ):
        raise ValueError("태그는 40자 이내로 최대 12개까지 입력하세요.")
    tags = list(dict.fromkeys(tag.strip() for tag in tags))
    correction = body.get("correction", "")
    if not isinstance(correction, str) or len(correction) > 8000:
        raise ValueError("교정 답변은 8,000자 이내로 입력하세요.")
    include = body.get("save_example", False)
    if not isinstance(include, bool) or (
        include and item["scope"] not in ("turn", "session")
    ):
        raise ValueError("턴 또는 세션에서만 예시를 보관할 수 있습니다.")
    example = None
    if include:
        # store.evaluate checked the origin under the same writer lock. A
        # billable child may count toward costs but is never a session sample.
        where = (
            "session_id=? AND is_subagent=0"
            if item["scope"] == "session"
            else "trace_id=?"
        )
        rows = conn.execute(
            f"SELECT trace_id,input,output FROM turn_data WHERE {where} ORDER BY start_ns,trace_id LIMIT 101",
            (item["target_id"],),
        )
        examples = []
        size = 0
        for row in rows:
            size += len(row["input"] or "") + len(row["output"] or "")
            if len(examples) >= 100 or size > 250_000:
                raise ValueError(
                    "100턴 또는 25만 자를 초과합니다. 개별 턴에서 예시를 저장하세요."
                )
            examples.append(
                {
                    "trace_id": row["trace_id"],
                    "input": json.loads(row["input"] or "null"),
                    "output": json.loads(row["output"] or "null"),
                }
            )
        if not any(x["input"] or x["output"] for x in examples):
            raise ValueError(
                "수집된 입출력이 없습니다. 예시 보관을 해제하면 평가만 저장합니다."
            )
        example = json.dumps(examples, ensure_ascii=False)
    conn.execute(
        "INSERT INTO review_notes VALUES(?,?,?,?,?)",
        (
            item["id"],
            teams.current.get().name,
            json.dumps(tags, ensure_ascii=False),
            correction.strip(),
            example,
        ),
    )


def decorate(conn, rows):
    ids = [row["id"] for row in rows if row["mode"] == "posthoc"]
    if not ids:
        return rows
    notes = {
        row["score_id"]: row
        for row in conn.execute(
            "SELECT score_id,reviewer,tags,correction,example IS NOT NULL AS saved "
            f"FROM review_notes WHERE score_id IN ({','.join('?' for _ in ids)})",
            ids,
        )
    }
    for row in rows:
        if note := notes.get(row["id"]):
            row.update(
                reviewer=note["reviewer"],
                tags=json.loads(note["tags"]),
                correction=note["correction"],
                saved=bool(note["saved"]),
            )
    return rows


def reusable_sql(db, example="n.example"):
    """Check a score aliased as s, including retained pre-fix session samples."""
    from . import store

    # Older versions saved some child turns. Require each retained ID to
    # resolve to a root of this session, without reading current input/output.
    trace = "json_extract(sample.value,'$.trace_id')"
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='native_turns'").fetchone():
        trace = (
            f"COALESCE((SELECT canonical FROM native_turns WHERE id={trace}),{trace})"
        )
    return f"""(s.scope!='session' OR ({store.safe_session_sql("s.target_id")}
        AND NOT EXISTS (
            SELECT 1 FROM json_each({example}) sample
            LEFT JOIN turn_data root ON root.trace_id={trace}
                AND root.session_id=s.target_id AND root.is_subagent=0
            WHERE root.trace_id IS NULL
        )))"""


def dataset(filters):
    """Keyset pagination gives a stable export even when new feedback arrives."""
    from . import store

    with closing(store.connect()) as conn:
        conn.execute("BEGIN")
        include = filters.get("examples") == "1"
        if include and teams.current.get().role not in ("admin", "editor", "reviewer"):
            raise teams.Problem(403, "원문 내보내기에는 평가 권한이 필요합니다.")
        where = ["s.mode='posthoc'", reusable_sql(conn)]
        args = []
        for key, column in (
            ("scope", "s.scope"),
            ("name", "s.name"),
            ("reviewer", "n.reviewer"),
        ):
            if filters.get(key):
                where.append(f"{column}=?")
                args.append(filters[key])
        if tag := filters.get("tag"):
            where.append("EXISTS(SELECT 1 FROM json_each(n.tags) WHERE value=?)")
            args.append(tag)
        if filters.get("saved") == "1":
            where.append("n.example IS NOT NULL")
        if filters.get("before"):
            cursor = int(filters["before"])
            if not 0 < cursor < 2**63:
                raise ValueError("올바른 피드백 번호를 지정하세요.")
            where.append("s.id<?")
            args.append(cursor)
        limit, offset = store._page(filters)
        limit = min(limit, 20 if include else 100)
        fields = ",n.example" if include else ""
        rows = store._rows(
            conn,
            f"""SELECT s.*,n.reviewer,n.tags,n.correction,
            n.example IS NOT NULL AS saved{fields} FROM scores s
            LEFT JOIN review_notes n ON n.score_id=s.id WHERE {" AND ".join(where)}
            ORDER BY s.id DESC LIMIT ? OFFSET ?""",
            (*args, limit + 1, offset),
        )
        more = len(rows) > limit
        rows = rows[:limit]
        for row in rows:
            row["tags"] = json.loads(row["tags"] or "[]")
            if include:
                row["example"] = json.loads(row["example"] or "null")
        return {"rows": rows, "next": rows[-1]["id"] if more else None}


def queue(filters):
    """Prioritize unfinished human reviews after failures or weak automated scores."""
    from . import store

    threshold = float(filters.get("threshold", 0.7))
    if not 0 <= threshold <= 1:
        raise ValueError("검토 기준은 0~1로 입력하세요.")
    reason = filters.get("reason", "priority")
    condition = {
        "priority": "(status='error' OR score<?)",
        "errors": "status='error'",
        "low": "score<?",
        "all": "1",
    }.get(reason)
    if condition is None:
        raise ValueError("검토 대상을 선택하세요.")
    args = [threshold] if "?" in condition else []
    if filters.get("harness"):
        condition += " AND harness=?"
        args.append(filters["harness"])
    with closing(store.connect()) as conn:
        return store._rows(
            conn,
            f"""WITH candidates AS (
            SELECT trace_id,name,session_id,user_id,harness,status,start_time,start_ns,
            (SELECT score FROM scores WHERE scope='turn' AND mode='llm' AND target_id=t.trace_id
             ORDER BY (name LIKE '% · 실행 중') ASC,id DESC LIMIT 1) AS score
            FROM turn_view t WHERE {store.COUNTED} AND status IN ('ok','error')
            AND NOT EXISTS (SELECT 1 FROM scores h WHERE h.scope='turn'
                            AND h.target_id=t.trace_id AND h.mode='posthoc')
            )
            SELECT * FROM candidates WHERE {condition} ORDER BY start_ns DESC,trace_id LIMIT ? OFFSET ?
            """,
            (*args, *store._page(filters)),
        )
