"""Track a logical batch across distributed workers, retries and OTLP retransmissions."""

from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_entries(
    trace_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, item_id TEXT,
    attempt INTEGER NOT NULL, expected INTEGER
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS batch_by_job ON batch_entries(batch_id,item_id,attempt);
CREATE TRIGGER IF NOT EXISTS drop_batch AFTER DELETE ON turn_data
BEGIN
    DELETE FROM batch_entries WHERE trace_id=OLD.trace_id;
END;
"""


def _key(value):
    if type(value) is int:
        value = str(value)
    if (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value == value.strip()
        and all(ord(c) >= 32 and ord(c) != 127 for c in value)
    ):
        return value
    return None


def _number(value):
    if type(value) is int and 1 <= value <= 2147483647:
        return value
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdigit()
        and len(value) <= 10
    ):
        return _number(int(value))
    return None


def index_root(db, trace, root, child):
    # A nested batch inside a normal turn must not claim the enclosing trace.
    attrs = root["attributes"]
    resource = root["resource"]

    def field(key):
        name = "runflag.batch." + key
        return attrs.get(name, resource.get(name))

    job = _key(field("id"))
    if child or root["parent_span_id"] or not job:
        return
    db.execute(
        "INSERT OR REPLACE INTO batch_entries VALUES(?,?,?,?,?)",
        (
            trace,
            job,
            _key(field("item_id")),
            _number(field("attempt")) or 1,
            _number(field("size")),
        ),
    )


def _costs(db):
    """Include retries and separately traced, same-origin subagents exactly once."""
    from . import outcomes

    outcomes._families(db, "SELECT trace_id,trace_id FROM ranked")
    cost = priced = tokens = 0
    for _, totals, usage in outcomes._turns(db):
        tokens += totals["tokens"]
        if outcomes._classify(usage, totals, None, 0)[1] is not None:
            priced += 1
            cost += usage["total_cost"]
    return {
        "priced": priced,
        "cost_usd": cost / outcomes._UNIT if priced else None,
        "tokens": tokens,
    }


def listing(filters):
    from . import reports, store

    limit, offset = store._page(filters)
    selected = bool(filters.get("batch_id"))
    if selected and (
        not filters.get("harness")
        or filters.get("source_verified") not in ("0", "1", 0, 1)
    ):
        raise ValueError("배치와 함께 실행 환경 및 수집원 인증 여부를 지정하세요.")
    view = filters.get("show", "latest")
    if view not in ("latest", "error", "pending", "retried", "history"):
        raise ValueError("배치 표시 범위를 확인하세요.")
    where, args = store._where(
        filters,
        ("batch_id", "harness", "source_verified"),
        () if selected else ("batch_id", "harness"),
    )
    # Session/user are properties of each input. A single job may be executed
    # on many machines. Never mix verified workers with unverified exports.
    group = "batch_id,harness,source_verified"
    key = group + ",item_id IS NULL,coalesce(item_id,trace_id)"
    rank = f"""SELECT batch_id,item_id,attempt,expected,trace_id,harness,source_verified,
           status,start_ns,start_time,duration_ms,source,user_id,session_id,total_tokens,
           row_number() OVER (PARTITION BY {key} ORDER BY attempt DESC,start_ns DESC,trace_id DESC) AS rn,
           count(*) OVER (PARTITION BY {key}) AS attempts
        FROM batch_entries CROSS JOIN {store._observed()} USING(trace_id)
        WHERE is_subagent=0 AND {where}"""
    with closing(store.connect()) as db:
        if selected:
            reports._prepare(db)
        db.execute("BEGIN")
        if selected:
            db.execute("CREATE TEMP TABLE ranked AS " + rank, args)
        prefix = "" if selected else "WITH ranked AS (" + rank + ")"
        groups = store._rows(
            db,
            f"""{prefix} SELECT {group}, max(start_time) AS last_start,
                min(expected) AS smallest,max(expected) AS expected,
                count(*) AS total_attempts,sum(rn=1) AS received,
                sum(rn=1 AND status='ok') AS succeeded,sum(rn=1 AND status='error') AS failed,
                sum(rn=1 AND status='running') AS running,sum(rn=1 AND status='stale') AS stale,
                sum(rn=1 AND attempts>1) AS retried,sum(rn>1 AND status='error') AS prior_errors,
                sum(item_id IS NULL) AS anonymous,count(DISTINCT source) AS sources
                FROM ranked GROUP BY {group} ORDER BY max(start_ns) DESC,{group} LIMIT ? OFFSET ?""",
            (1, 0) if selected else (*args, limit, offset),
        )
        for row in groups:
            expected = row["expected"]
            row["size_conflict"] = row.pop("smallest") != expected or bool(
                expected and row["received"] > expected
            )
            row["missing"] = (
                None
                if not expected or row["size_conflict"]
                else expected - row["received"]
            )
            row["finished"] = row["succeeded"] + row["failed"]
        if not selected:
            return {"rows": groups}
        if not groups:
            raise LookupError("현재 공간에서 이 배치를 찾을 수 없습니다.")
        condition = {
            "latest": "rn=1",
            "error": "rn=1 AND status='error'",
            "pending": "rn=1 AND status IN ('running','stale')",
            "retried": "attempts>1",
            "history": "1",
        }[view]
        search, params = store._where(
            filters, (), ("item_id", "trace_id", "session_id", "user_id")
        )
        rows = store._rows(
            db,
            f"""SELECT * FROM ranked WHERE {condition} AND {search}
            ORDER BY coalesce(item_id,trace_id),attempt DESC,start_ns DESC,trace_id DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        )
        return {"summary": groups[0] | _costs(db), "rows": rows}
