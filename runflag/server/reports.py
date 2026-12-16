"""Workspace price history and calendar reporting. No external price feed or prompt export."""

import json
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from . import ratecard, store, teams

PARTS = ("input", "cache_read", "cache_write", "output")
MILLION = 1_000_000
DAY = timedelta(days=1)
EPOCH = date(1970, 1, 1)
FIELDS = (
    "turn_count",
    "finished",
    "error_count",
    "calls",
    "missing_usage",
    "input",
    "cache_read",
    "cache_write",
    "output",
    "tokens",
    "priced_tokens",
    "default_tokens",
    "manual_tokens",
    "feedback_count",
    "llm_count",
)


def _usage_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS report_usage(
        trace_id TEXT NOT NULL, span_id TEXT NOT NULL, start_ns INTEGER NOT NULL,
        cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
        PRIMARY KEY(trace_id,span_id),
        FOREIGN KEY(trace_id,span_id) REFERENCES call_metrics(trace_id,span_id) ON DELETE CASCADE
    ) WITHOUT ROWID""")


def _cache(span):
    attrs = span["attributes"]
    details = store._content(attrs.get("langfuse.observation.usage_details"))
    if not isinstance(details, dict):
        details = {}

    def count(attr_keys, detail_keys):
        value = store._first(attrs, *attr_keys)
        if value is None:
            value = store._first(details, *detail_keys)
        try:
            return max(0, min(int(value), 2**52))
        except (TypeError, ValueError, OverflowError):
            return 0

    read = count(
        (
            "gen_ai.usage.cache_read.input_tokens",
            "llm.token_count.prompt_details.cache_read",
        ),
        ("input_cached_tokens", "cache_read_input_tokens", "input_cache_read"),
    )
    write = count(
        (
            "gen_ai.usage.cache_write.input_tokens",
            "gen_ai.usage.cache_creation.input_tokens",
            "llm.token_count.prompt_details.cache_write",
        ),
        (
            "input_cache_creation",
            "cache_creation_input_tokens",
            "input_cache_write_tokens",
        ),
    )
    return span["trace_id"], span["span_id"], span["start_ns"], read, write


def index_usage(db, trace_id, spans):
    # Called after store._index_calls replaces a trace's call_metrics in the same transaction.
    rows = [
        _cache(s)
        for s in spans
        if s["kind"] in ("generation", "llm", "embedding", "reranker")
    ]
    if rows:
        _usage_table(db)
        db.executemany("INSERT OR REPLACE INTO report_usage VALUES(?,?,?,?,?)", rows)


def _prepare(db):
    _usage_table(db)
    db.execute("""CREATE TABLE IF NOT EXISTS model_prices(
        model TEXT NOT NULL, effective TEXT NOT NULL, input INTEGER NOT NULL,
        cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL, output INTEGER NOT NULL,
        PRIMARY KEY(model,effective)) WITHOUT ROWID""")


def _backfill(db):
    # Only pre-upgrade spans lack the projection. Keep reads of transcript bodies out
    # of normal dashboard queries. Small batches let live ingestion continue.
    missing = """FROM call_metrics m LEFT JOIN report_usage r USING(trace_id,span_id)
                 WHERE m.kind='model' AND r.span_id IS NULL"""
    if not db.execute("SELECT 1 " + missing + " LIMIT 1").fetchone():
        return
    while True:
        with db:
            db.execute("BEGIN IMMEDIATE")
            spans = db.execute("""SELECT s.body FROM call_metrics m JOIN spans s USING(trace_id,span_id)
                LEFT JOIN report_usage r USING(trace_id,span_id)
                WHERE m.kind='model' AND r.span_id IS NULL LIMIT 250""").fetchall()
            if not spans:
                break
            db.executemany(
                "INSERT INTO report_usage VALUES(?,?,?,?,?)",
                (_cache(json.loads(row[0])) for row in spans),
            )


def _day(value):
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("날짜를 YYYY-MM-DD 형식으로 입력하세요.") from None
    if day.isoformat() != value or not EPOCH <= day <= date(2262, 4, 10):
        raise ValueError("날짜 범위를 확인하세요.")
    return day


def _money(value):
    # Store microdollars per million tokens. Accumulate integer picodollars.
    try:
        rate = Decimal(str(value))
        if rate.is_finite() and 0 <= rate <= MILLION and rate.as_tuple().exponent >= -6:
            return int(rate * MILLION)
    except InvalidOperation:
        pass
    raise ValueError(
        "100만 토큰당 단가를 0~1,000,000 USD 범위에서 소수점 6자리까지 입력하세요."
    )


def _price(row):
    return {
        "model": row["model"],
        "effective": row["effective"],
        **{part: row[part] / MILLION for part in PARTS},
    }


def prices():
    with closing(store.connect()) as db:
        _prepare(db)
        db.execute("BEGIN")
        rates = [
            _price(r)
            for r in db.execute(
                "SELECT * FROM model_prices ORDER BY model,effective DESC"
            )
        ]
        known = [
            dict(r)
            for r in db.execute("""SELECT call_metrics.name AS model,COUNT(*) AS calls,
                     MIN(substr(start_time,1,10)) AS first_seen
                 FROM call_metrics JOIN turn_data USING(trace_id)
                 WHERE kind='model' GROUP BY model ORDER BY calls DESC,model""")
        ]
        return {"rates": rates, "models": known, "defaults": ratecard.presets()}


def set_price(body):
    model = body.get("model")
    if (
        not isinstance(model, str)
        or not 1 <= len(model.strip()) <= 256
        or not model.isprintable()
    ):
        raise ValueError("모델 ID를 1~256자로 입력하세요.")
    model = model.strip()
    effective = _day(body.get("effective")).isoformat()
    rates = [_money(body.get(k)) for k in PARTS]
    with closing(store.connect()) as db, db:
        _prepare(db)
        row = db.execute(
            """INSERT INTO model_prices VALUES(?,?,?,?,?,?)
            ON CONFLICT(model,effective) DO UPDATE SET input=excluded.input,output=excluded.output,
            cache_read=excluded.cache_read,cache_write=excluded.cache_write RETURNING *""",
            (model, effective, *rates),
        ).fetchone()
        return _price(row)


def _bounds(period, end, count, utc_offset):
    try:
        n, offset = int(count), int(utc_offset)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("기간 수와 시간대를 확인하세요.") from None
    if (
        not 1 <= n <= 60
        or not -720 <= offset <= 840
        or period not in ("day", "week", "month")
    ):
        raise ValueError("집계 기간 또는 시간대가 올바르지 않습니다.")
    now = datetime.now(UTC) + timedelta(minutes=offset)
    last = _day(end) if end else now.date()
    marker = last
    dates = [last + DAY]
    for _ in range(n):
        if period == "month":
            marker = marker.replace(day=1)
        elif period == "week":
            marker -= marker.weekday() * DAY
        dates.append(marker)
        marker -= DAY
    dates.reverse()
    times = [(d - EPOCH).days * store.DAY_NS - offset * 60_000_000_000 for d in dates]
    return dates, times


def _finish(counter):
    row = {k: counter[k] for k in FIELDS}
    covered = row["priced_tokens"]
    row["coverage"] = covered / row["tokens"] if row["tokens"] else None
    row["success_rate"] = (
        1 - row["error_count"] / row["finished"] if row["finished"] else None
    )
    for key in ("feedback", "llm"):
        n = row[key + "_count"]
        row[key + "_avg"] = counter[key + "_sum"] / n if n else None
    for k in (*PARTS, "total", "savings"):
        row[k + "_usd"] = counter[k + "_cost"] / (MILLION**2) if covered else None
    return row


def _charge(rate_book, model, stamp, inp, out, read=0, write=0):
    read = min(inp, read)
    write = min(inp - read, write)
    result = Counter(
        calls=1,
        input=inp - read - write,
        cache_read=read,
        cache_write=write,
        output=out,
        tokens=inp + out,
        missing_usage=int(not (inp or out)),
    )
    if model is not None:
        dates, rates = rate_book[model]
        index = bisect_right(dates, stamp) - 1
        rate = rates[index] if index >= 0 else ratecard.default_price(model, inp)
        if rate is not None:
            result["manual_tokens" if index >= 0 else "default_tokens"] = inp + out
            result["priced_tokens"] = inp + out
            for k in PARTS:
                result[k + "_cost"] = rate[k] * result[k]
                result["total_cost"] += result[k + "_cost"]
            result["savings_cost"] = read * (rate["input"] - rate["cache_read"])
    return result


def _rates(db):
    book = defaultdict(lambda: ([], []))
    for row in db.execute("SELECT * FROM model_prices ORDER BY effective"):
        dates, rates = book[row["model"]]
        dates.append((_day(row["effective"]) - EPOCH).days * store.DAY_NS)
        rates.append(row)
    return book


def _judge_spend(db, rates, target, personal):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='judge_jobs'").fetchone():
        return
    receipts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='judge_receipts'"
    ).fetchone()
    if receipts:
        # Older receipt tables are upgraded only when a new provider reply is stored.
        has_writes = any(row[1] == "cache_write" for row in db.execute("PRAGMA table_info(judge_receipts)"))
        write = "r.cache_write" if has_writes else "NULL"
        usage = f"""COALESCE(r.received_at,j.updated_at) AS updated_at,
            CASE WHEN r.job_id IS NULL THEN j.input_tokens ELSE r.input_tokens END AS input_tokens,
            CASE WHEN r.job_id IS NULL THEN j.output_tokens ELSE r.output_tokens END AS output_tokens,
            r.cached,{write} AS cache_write,r.credits,r.resolved_model,r.accepted IS 0 AS rejected"""
        join = "LEFT JOIN judge_receipts r ON r.job_id=j.id"
        included = "j.status='completed' OR r.job_id IS NOT NULL"
    else:
        usage = """j.updated_at,j.input_tokens,j.output_tokens,NULL AS cached,NULL AS cache_write,
                   NULL AS credits,NULL AS resolved_model,0 AS rejected"""
        join, included = "", "j.status='completed'"
    for row in db.execute(f"""SELECT j.model,j.provider,{usage},
            s.attributed IS 0 AS unassigned
            FROM judge_jobs j {join} LEFT JOIN session_targets s
              ON j.scope='session' AND s.session_id=j.target_id
            WHERE ({included}) AND (
            (j.scope='turn' AND j.target_id IN (SELECT trace_id FROM cohort)) OR
            s.session_id IS NOT NULL)"""):
        # A late-arriving collision can make a previously valid charge unattributable.
        # Preserve the actual workspace spend exactly once, never charge both people.
        if row["unassigned"] and personal:
            continue
        target["rejected_calls"] += row["rejected"]
        if row["provider"] == "systemone":
            if row["credits"] is None:
                target["missing_credit_calls"] += 1
            else:
                target["systemone_credits"] += row["credits"]
        if row["input_tokens"] is None or row["output_tokens"] is None:
            charge = Counter(calls=1, missing_usage=1)
        else:
            stamp = (
                datetime.fromisoformat(row["updated_at"]).astimezone(UTC).date() - EPOCH
            ).days
            charge = _charge(
                rates,
                row["resolved_model"] or row["model"],
                stamp * store.DAY_NS,
                row["input_tokens"],
                row["output_tokens"],
                row["cached"] or 0,
                row["cache_write"] or 0,
            )
            if not charge["priced_tokens"] and row["resolved_model"] != row["model"]:
                charge = _charge(
                    rates,
                    row["model"],
                    stamp * store.DAY_NS,
                    row["input_tokens"],
                    row["output_tokens"],
                    row["cached"] or 0,
                    row["cache_write"] or 0,
                )
        target.update(charge)
        if row["unassigned"]:
            target["unassigned_calls"] += 1
            target["unassigned_cost"] += charge["total_cost"]
            target["unassigned_priced_tokens"] += charge["priced_tokens"]


def _collect(db, team, times, user, groups, buckets, summary, judges):
    _prepare(db)
    _backfill(db)
    db.execute("BEGIN")
    rates = _rates(db)
    db.execute(
        f"""CREATE TEMP TABLE cohort AS
           SELECT trace_id,start_ns,user_id,session_id,status,input_tokens,output_tokens,harness,
                  is_subagent, COALESCE(r.source,'unknown') AS source,
                  COALESCE(r.source_verified,0) AS source_verified
           FROM turn_view LEFT JOIN turn_receipts r USING(trace_id)
           WHERE start_ns>=? AND start_ns<? AND {store.COUNTED}
           {"AND user_id=?" if user else ""}""",
        (times[0], times[-1], *((user,) if user else ())),
    )
    db.execute("CREATE UNIQUE INDEX cohort_turn ON cohort(trace_id)")
    db.execute("CREATE INDEX cohort_session ON cohort(session_id)")
    # Scope the lookup to root turns in the report but check *all* workspace
    # roots for conflicts, even origins hidden by the time or person filter.
    db.execute(f"""CREATE TEMP TABLE session_targets AS
        SELECT c.session_id, {store.safe_session_sql("c.session_id")} AS attributed
        FROM (SELECT DISTINCT session_id FROM cohort WHERE is_subagent=0) c""")
    db.execute("CREATE UNIQUE INDEX target_session ON session_targets(session_id)")
    team_total = groups["teams"][team]
    _judge_spend(db, rates, judges, bool(user))
    # Attribute feedback to the selected execution cohort, not the submission date.
    feedback = defaultdict(Counter)
    for (
        row
    ) in db.execute("""SELECT scope,target_id,mode,COUNT(*) AS n,SUM(score) AS points
        FROM scores WHERE mode IN ('llm','posthoc') AND (
        (scope='turn' AND target_id IN (SELECT trace_id FROM cohort)) OR
        (scope='session' AND target_id IN (SELECT session_id FROM session_targets WHERE attributed)))
        GROUP BY scope,target_id,mode"""):
        key = "llm" if row["mode"] == "llm" else "feedback"
        score = feedback[(row["scope"], row["target_id"])]
        score[key + "_count"] = row["n"]
        score[key + "_sum"] = row["points"]
    sessions = set()
    turns = db.execute("SELECT * FROM cohort ORDER BY start_ns,trace_id")
    for turn in turns:
        trace = turn["trace_id"]
        session = turn["session_id"]
        owner = turn["user_id"]
        totals = Counter(
            turn_count=1,
            finished=int(turn["status"] != "running"),
            error_count=int(turn["status"] == "error"),
        )
        totals.update(feedback[("turn", trace)])
        used_in = used_out = 0
        for call in db.execute(
            """SELECT m.name,m.input_tokens,m.output_tokens,r.start_ns,r.cache_read,
                r.cache_write FROM call_metrics m JOIN report_usage r USING(trace_id,span_id)
                WHERE m.trace_id=? AND m.kind='model'""",
            (trace,),
        ):
            used_in += call["input_tokens"]
            used_out += call["output_tokens"]
            billed = _charge(
                rates,
                call["name"],
                call["start_ns"],
                call["input_tokens"],
                call["output_tokens"],
                call["cache_read"],
                call["cache_write"],
            )
            totals.update(billed)
            groups["models"][call["name"]].update(billed)
        # Some instrumentation attaches tokens only to the parent span. Preserve
        # them in coverage but never assign them to a guessed model.
        missing_in = max(0, turn["input_tokens"] - used_in)
        missing_out = max(0, turn["output_tokens"] - used_out)
        if missing_in or missing_out:
            unassigned = Counter(
                input=missing_in, output=missing_out, tokens=missing_in + missing_out
            )
            totals.update(unassigned)
            groups["models"][None].update(unassigned)
        groups["traces"][team, trace, owner, turn["harness"]] = totals.copy()
        if not turn["is_subagent"] and session not in sessions:
            totals.update(feedback[("session", session)])
            sessions.add(session)
        origin = (owner, turn["harness"], turn["source"], turn["source_verified"])
        groups["sessions"][team, session, *origin].update(totals)
        groups["users"][team, owner].update(totals)
        buckets[bisect_right(times, turn["start_ns"]) - 1].update(totals)
        team_total.update(totals)
        summary.update(totals)


def _rows(group, data):
    def row(key, values):
        if group in ("teams", "models"):
            tags = {"name": key}
        else:
            tags = {"team": key[0], "name": key[1]}
            if group == "traces":
                tags.update(user_id=key[2], harness=key[3])
            if group == "sessions":
                tags.update(
                    user_id=key[2],
                    harness=key[3],
                    source=key[4],
                    source_verified=bool(key[5]),
                )
        return tags | _finish(values)

    ranking = sorted(
        data.items(), key=lambda x: (-x[1]["total_cost"], -x[1]["tokens"], str(x[0]))
    )
    return [row(key, values) for key, values in ranking[:100]]


def dashboard(
    scope="team", user_id="", period="day", end="", count=14, utc_offset=0, **_
):
    actor = teams.current.get()
    # A team read key (MCP, runflag ops) may read its own team and person reports.
    if actor.role not in (*teams.ROLES, "admin", "read"):
        raise teams.Problem(403, "이 보고서를 조회할 수 없습니다.")
    if scope in ("team", "person"):
        workspaces = [{"id": "local", "name": "RunFlag"}]
    else:
        raise ValueError("집계 범위를 확인하세요.")
    if scope == "person" and not user_id:
        raise ValueError("조회할 사용자를 선택하세요.")
    dates, times = _bounds(period, end, count, utc_offset)
    buckets = [Counter() for _ in times[1:]]
    groups = {
        k: defaultdict(Counter)
        for k in ("teams", "users", "models", "sessions", "traces")
    }
    summary, judges = Counter(), Counter()
    for workspace in workspaces:
        token = teams.current.set(replace(actor, workspace=workspace["id"]))
        try:
            with closing(store.connect()) as db:
                _collect(
                    db,
                    workspace["name"],
                    times,
                    user_id if scope == "person" else "",
                    groups,
                    buckets,
                    summary,
                    judges,
                )
        finally:
            teams.current.reset(token)
    return {
        "start": dates[0].isoformat(),
        "end": (dates[-1] - DAY).isoformat(),
        "period": period,
        "scope": scope,
        "utc_offset": int(utc_offset),
        "summary": _finish(summary),
        "judges": _finish(judges)
        | {
            "rejected_calls": judges["rejected_calls"],
            "systemone_credits": judges.get("systemone_credits"),
            "missing_credit_calls": judges["missing_credit_calls"],
            "unassigned_calls": judges["unassigned_calls"],
            "unassigned_usd": judges["unassigned_cost"] / MILLION**2
            if judges["unassigned_priced_tokens"]
            else None,
        },
        "session_count": len(groups["sessions"]),
        "user_count": len(groups["users"]),
        "team_count": len(workspaces),
        "timeline": [
            {"start": d.isoformat(), "end": (e - DAY).isoformat()} | _finish(totals)
            for d, e, totals in zip(dates, dates[1:], buckets)
        ],
        **{name: _rows(name, data) for name, data in groups.items()},
    }
