"""Cost of an accepted turn, scoped to a single authenticated workspace."""

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from heapq import heappush, heappushpop
from itertools import groupby
from time import time_ns

from . import reports, store

_UNIT = reports.MILLION**2
_DAYS = (1, 7, 14, 30)
_CASES = ("failed", "all", "unscored", "missing", "passed")


def _cohort(db, start, end):
    _families(db, """SELECT trace_id,trace_id FROM turn_data
            WHERE is_subagent=0 AND start_ns>=? AND start_ns<?""", (start, end))


def _families(db, roots, params=()):
    """Build the parent index once for all selected roots. SQL is internal only."""
    # As in the waterfall, never accept a cross-origin parent link. An explicit
    # delegation can legitimately change the harness, e.g. a LangGraph worker.
    db.execute("""CREATE TEMP TABLE children AS
        SELECT t.trace_id, t.parent_trace_id FROM turn_view t
        JOIN turn_data p ON p.trace_id=t.parent_trace_id
        JOIN turn_receipts r ON r.trace_id=t.trace_id
        JOIN turn_receipts src ON src.trace_id=p.trace_id
        WHERE t.is_subagent=1 AND p.session_id=t.session_id AND p.user_id=t.user_id
          AND r.source=src.source AND r.source_verified=src.source_verified
          AND (NOT r.source_verified OR NOT ambiguous_source(r.source))""")
    db.execute("CREATE INDEX child_parent ON children(parent_trace_id)")
    db.execute(
        f"""CREATE TEMP TABLE members AS
        WITH RECURSIVE family(root,trace_id) AS (
            {roots}
            UNION
            SELECT f.root,c.trace_id FROM family f JOIN children c ON c.parent_trace_id=f.trace_id
        )
        SELECT f.root,t.trace_id FROM family f JOIN turn_view t USING(trace_id)
        WHERE {store.COUNTED}""",
        params,
    )
    db.execute("CREATE UNIQUE INDEX root_member ON members(root,trace_id)")


def _turns(db):
    """Stream billing projections. No transcript parsing in the aggregate path."""
    rates = reports._rates(db)
    rows = db.execute("""SELECT m.root,m.trace_id,t.start_ns,t.harness,t.status,t.total_tokens,
            c.kind,c.name,c.input_tokens,c.output_tokens,c.duration_ms,
            u.start_ns AS call_ns,u.cache_read,u.cache_write
        FROM members m CROSS JOIN turn_data t ON t.trace_id=m.trace_id
        LEFT JOIN call_metrics c ON c.trace_id=t.trace_id
        LEFT JOIN report_usage u ON u.trace_id=c.trace_id AND u.span_id=c.span_id
        ORDER BY m.root,m.trace_id""")
    for root, family in groupby(rows, lambda row: row["root"]):
        usage = Counter()
        totals = {"tokens": 0, "pending": 0, "failed": 0}
        last_trace = None
        for row in family:
            # One row per call. Turn-level quantities count once, even on
            # traces with several tools and models or no billable call at all.
            if row["trace_id"] != last_trace:
                last_trace = row["trace_id"]
                if last_trace == root:
                    totals["harness"] = row["harness"]
                    totals["start_ns"] = row["start_ns"]
                totals["tokens"] += row["total_tokens"]
                totals["pending"] += row["status"] == "running"
                totals["failed"] += row["status"] == "error"
            if row["kind"] and row["duration_ms"] is None:
                usage["pending"] = 1
            if row["kind"] != "model":
                continue
            if row["call_ns"] is None:
                usage["missing_usage"] += 1
                continue
            usage.update(
                reports._charge(
                    rates,
                    row["name"],
                    row["call_ns"],
                    row["input_tokens"],
                    row["output_tokens"],
                    row["cache_read"],
                    row["cache_write"],
                )
            )
        yield root, totals, usage


def _classify(usage, totals, score, threshold):
    if totals["pending"] or usage["pending"]:
        return "pending", None, None
    outcome = (
        "error"
        if totals["failed"]
        else "unscored"
        if score is None
        else "passed"
        if score >= threshold
        else "below"
    )
    if usage["missing_usage"] or not totals["tokens"]:
        return outcome, None, "usage"
    if totals["tokens"] != usage["tokens"]:
        return outcome, None, "unassigned"
    if usage["priced_tokens"] != totals["tokens"]:
        return outcome, None, "price"
    return outcome, usage["total_cost"], None


