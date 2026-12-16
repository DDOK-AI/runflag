"""SQLite storage for OTLP spans, turn summaries and reviewer scores."""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from itertools import chain, islice
from pathlib import Path

from . import live_merge

from . import batches, feedback, privacy, session_search

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "observatory.sqlite3"

LIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS live_activity (
    trace_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, last_event TEXT,
    last_event_time TEXT, last_span TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS drop_activity AFTER DELETE ON turn_data
BEGIN
    DELETE FROM live_activity WHERE trace_id=OLD.trace_id;
END;
CREATE TABLE IF NOT EXISTS pair_codes (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
"""

# Separate from turn_data so existing dashboards can keep reading the old table
# during rollout. Only unfinished legacy turns have a known server receipt time.
RECEIPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS turn_receipts (
    trace_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_verified INTEGER NOT NULL,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS receipts_by_source ON turn_receipts(source);
CREATE INDEX IF NOT EXISTS turns_by_status ON turn_data(status);
CREATE TRIGGER IF NOT EXISTS drop_receipt AFTER DELETE ON turn_data
BEGIN
    DELETE FROM turn_receipts WHERE trace_id=OLD.trace_id;
END;
INSERT OR IGNORE INTO turn_receipts(trace_id,source,source_verified,updated_at)
SELECT t.trace_id, COALESCE(
    (SELECT NULLIF(substr(trim(COALESCE(
        json_extract(s.body,'$.resource."host.name"'),
        json_extract(s.body,'$.attributes."host.name"'),
        json_extract(s.body,'$.attributes."langfuse.trace.metadata.hostname"')
     )),1,200),'') FROM spans s
     WHERE s.trace_id=t.trace_id AND json_extract(s.body,'$.parent_span_id') IS NULL LIMIT 1),
    'unknown'), 0, a.updated_at
FROM turn_data t LEFT JOIN live_activity a USING(trace_id);
"""

# Also used on older databases, without rebuilding their tables or views.
FAMILY_INDEX = """CREATE INDEX IF NOT EXISTS turns_by_parent ON turn_data(
    explicit_parent,session_id,user_id,harness,turn_index) WHERE is_subagent=1"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(trace_id, span_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS turn_data (
    trace_id TEXT PRIMARY KEY, name TEXT NOT NULL, session_id TEXT NOT NULL,
    user_id TEXT NOT NULL, harness TEXT NOT NULL, turn_index TEXT,
    is_subagent INTEGER NOT NULL, explicit_parent TEXT, start_ns INTEGER NOT NULL,
    start_time TEXT NOT NULL, duration_ms REAL NOT NULL, status TEXT NOT NULL,
    span_count INTEGER NOT NULL, error_spans INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
    total_tokens INTEGER NOT NULL, input TEXT, output TEXT
);
CREATE INDEX IF NOT EXISTS turns_by_time ON turn_data(start_ns DESC);
CREATE INDEX IF NOT EXISTS turns_by_session ON turn_data(session_id,user_id,harness,turn_index,is_subagent);
CREATE INDEX IF NOT EXISTS turns_by_user ON turn_data(user_id);
CREATE TABLE IF NOT EXISTS scores (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, target_id TEXT NOT NULL,
    name TEXT NOT NULL, score REAL NOT NULL, comment TEXT NOT NULL,
    mode TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS realtime_score ON scores(scope,target_id,name) WHERE mode='realtime';
CREATE INDEX IF NOT EXISTS scores_by_target ON scores(scope,target_id);
CREATE TABLE IF NOT EXISTS opencode_edges (
    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, edge TEXT NOT NULL,
    sub_session TEXT, start_ns INTEGER NOT NULL, end_ns INTEGER NOT NULL,
    PRIMARY KEY(trace_id, span_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS opencode_edge_session ON opencode_edges(edge,sub_session);
CREATE TABLE IF NOT EXISTS call_metrics (
    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    failed INTEGER NOT NULL, duration_ms REAL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
    PRIMARY KEY(trace_id,span_id)
) WITHOUT ROWID;
DROP VIEW IF EXISTS turn_view;
CREATE VIEW turn_view AS
SELECT t.*, CASE WHEN explicit_parent IS NOT NULL THEN explicit_parent
                 WHEN is_subagent AND harness='opencode' THEN (
                    SELECT CASE WHEN COUNT(DISTINCT task.trace_id)=1 THEN MIN(task.trace_id) END
                    FROM opencode_edges child JOIN opencode_edges task ON task.edge='task'
                    JOIN turn_data owner ON owner.trace_id=task.trace_id
                    WHERE child.trace_id=t.trace_id AND child.edge='run' AND owner.trace_id!=t.trace_id
                    AND owner.harness=t.harness AND owner.user_id=t.user_id AND owner.session_id=t.session_id
                    AND CASE WHEN child.sub_session IS NOT NULL AND task.sub_session IS NOT NULL
                             THEN child.sub_session=task.sub_session
                             ELSE child.start_ns>=task.start_ns AND child.end_ns>child.start_ns
                                  AND child.end_ns<=task.end_ns END
                    GROUP BY (child.sub_session IS NOT NULL AND task.sub_session IS NOT NULL)
                    ORDER BY (child.sub_session IS NOT NULL AND task.sub_session IS NOT NULL) DESC LIMIT 1
                 )
                 WHEN is_subagent THEN (
                    SELECT CASE WHEN COUNT(*)=1 THEN MIN(p.trace_id) END
                    FROM turn_data p WHERE p.is_subagent=0 AND p.session_id=t.session_id
                    AND p.user_id=t.user_id AND p.harness=t.harness AND p.turn_index=t.turn_index
                 ) END AS parent_trace_id
FROM turn_data t;
"""


def connect() -> sqlite3.Connection:
    from . import teams

    path = teams.database_path(DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        workspace = teams.current.get().workspace
        duplicate_names = None

        def ambiguous_source(name):
            nonlocal duplicate_names
            if duplicate_names is None:
                duplicate_names = teams.ambiguous_sources(workspace)
            return name in duplicate_names

        conn.create_function("ambiguous_source", 1, ambiguous_source)
        conn.execute("PRAGMA foreign_keys=ON")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='call_metrics'").fetchone():
            # Switching journal mode can return BUSY immediately when two server
            # processes both open a new file. The normal busy timeout is skipped
            # by SQLite for this particular lock upgrade.
            deadline = time.monotonic() + 20
            while True:
                try:
                    conn.execute("PRAGMA journal_mode=WAL").fetchone()
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            with conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + LIVE_SCHEMA + RECEIPTS_SCHEMA + session_search.SCHEMA + batches.SCHEMA)
                for row in conn.execute("SELECT trace_id,harness FROM turn_data").fetchall():
                    if row["harness"] == "opencode":
                        _refresh(conn, row["trace_id"], received=False)
                    else:
                        _index_calls(conn, row["trace_id"], _get_spans(conn, row["trace_id"]))
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='turn_receipts'").fetchone():
            with conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + LIVE_SCHEMA + RECEIPTS_SCHEMA)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_notes'").fetchone():
            with conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + feedback.SCHEMA)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='turns_by_parent'").fetchone():
            conn.execute(FAMILY_INDEX)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='dialog_refs'").fetchone():
            with conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + session_search.SCHEMA)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='batch_entries'").fetchone():
            with conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + batches.SCHEMA)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='native_turns'").fetchone() and not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='native_orphans_folded'"
        ).fetchone():
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='native_orphans_folded'").fetchone():
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(native_turns)")}
                    if {"root", "ended", "session", "harness", "user"} <= columns:
                        _fold_native_orphans(conn)
                    conn.execute("CREATE INDEX native_orphans_folded ON native_turns(id)")
        return conn
    except BaseException:
        conn.close()
        raise


START_HOOKS = ("UserPromptSubmit", "agent_start")


def _event_ns(event):
    return int(datetime.fromisoformat(event["time"]).timestamp() * 1_000_000) * 1000


def _fold_native_orphans(conn):
    """Move hook events of closed single-span provisional turns to the real turns.

    Before 0.4.3 a tool or subagent hook that fired after its turn had closed
    opened a new provisional turn that no export ever replaced. Each event goes
    to the latest exported turn of the same session that started before it.
    Orphans that begin with a prompt are real, unexported turns and stay.
    """
    rows = conn.execute(
        """SELECT n.id, n.root, n.session, n.harness, n.user FROM native_turns n
        JOIN turn_data t ON t.trace_id=n.id
        WHERE n.canonical IS NULL AND n.ended IS NOT NULL AND t.span_count=1"""
    ).fetchall()
    for row in rows:
        old = conn.execute(
            "SELECT body FROM spans WHERE trace_id=? AND span_id=?", (row["id"], row["root"])
        ).fetchone()
        if not old:
            continue
        orphan = json.loads(old["body"])
        events = orphan.get("events") or []
        if not orphan["attributes"].get("coding_agent.provisional") or not events:
            continue
        if events[0]["name"].split(" · ")[0] in START_HOOKS:
            continue
        placed = {}
        for event in events:
            target = conn.execute(
                """SELECT trace_id FROM turn_data WHERE session_id=? AND harness=? AND user_id=?
                AND is_subagent=0 AND trace_id<>? AND start_ns<=?
                AND trace_id NOT IN (SELECT id FROM native_turns WHERE canonical IS NULL)
                ORDER BY start_ns DESC LIMIT 1""",
                (row["session"], row["harness"], row["user"], row["id"], _event_ns(event)),
            ).fetchone()
            if not target:
                placed = None
                break
            placed.setdefault(target["trace_id"], []).append(event)
        if not placed:
            continue
        roots = {}
        for trace_id in placed:
            root = next((s for s in _get_spans(conn, trace_id) if not s["parent_span_id"]), None)
            if root is None:
                break
            roots[trace_id] = root
        else:
            for trace_id, root in roots.items():
                merged = {_json(item): item for item in (root.get("events") or []) + placed[trace_id]}
                root["events"] = sorted(merged.values(), key=lambda event: event["time"])
                conn.execute(
                    "UPDATE spans SET body=? WHERE trace_id=? AND span_id=?",
                    (_json(root), trace_id, root["span_id"]),
                )
            last = max(placed, key=lambda t: max(_event_ns(e) for e in placed[t]))
            conn.execute("UPDATE native_turns SET canonical=? WHERE id=?", (last, row["id"]))
            conn.execute("DELETE FROM scores WHERE scope='turn' AND target_id=?", (row["id"],))
            conn.execute("DELETE FROM spans WHERE trace_id=?", (row["id"],))
            conn.execute("DELETE FROM call_metrics WHERE trace_id=?", (row["id"],))
            conn.execute("DELETE FROM turn_data WHERE trace_id=?", (row["id"],))


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class InvalidField(ValueError):
    """An input field has the wrong JSON shape for storage."""


def _object(value, label):
    if not isinstance(value, dict):
        raise InvalidField(f"{label} must be an object")
    return value


def _items(owner, key):
    value = owner.get(key, [])
    if not isinstance(value, list):
        raise InvalidField(f"{key} must be an array")
    return [_object(item, key) for item in value]


def _value(value):
    value = _object(value, "OTLP value")
    if "arrayValue" in value:
        return [_value(v) for v in _items(_object(value["arrayValue"], "arrayValue"), "values")]
    if "kvlistValue" in value:
        return _attrs(_object(value["kvlistValue"], "kvlistValue"), "values")
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("invalid intValue") from exc
    for key in ("stringValue", "boolValue", "doubleValue", "bytesValue"):
        if key in value:
            return value[key]
    return None


def _attrs(owner, key="attributes"):
    result = {}
    for entry in _items(owner, key):
        if not isinstance(entry.get("key"), str):
            raise InvalidField("attribute key must be text")
        result[entry["key"]] = _value(entry.get("value", {}))
    return result


def _id(value, size, *, optional=False):
    if optional and value in ("", None, "0" * (size * 2)):
        return None
    if isinstance(value, str):
        if re.fullmatch(f"[0-9a-fA-F]{{{size * 2}}}", value):
            raw = bytes.fromhex(value)
        else:
            try:
                raw = base64.b64decode(value, validate=True)
            except ValueError:
                raw = b""
        if len(raw) == size and any(raw):
            return raw.hex()
        if optional and raw == bytes(size):
            return None
    raise ValueError(f"expected a nonzero {size}-byte OTLP identifier")


def _nano(value):
    try:
        result = int(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("invalid OTLP timestamp") from exc
    if result < 0 or result > 2**63 - 1:
        raise ValueError("OTLP timestamp outside SQLite integer range")
    return result


def _iso(ns):
    return (
        datetime.fromtimestamp(ns // 1_000_000_000, UTC)
        .replace(microsecond=ns % 1_000_000_000 // 1000)
        .isoformat(timespec="microseconds")
    )


def _content(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _first(mapping, *keys):
    return next((mapping[k] for k in keys if mapping.get(k) not in (None, "")), None)


GEN_AI_KINDS = {
    "chat": "generation",
    "generate_content": "generation",
    "text_completion": "generation",
    "realtime_inference": "generation",
    "invoke_agent": "agent",
    "create_agent": "agent",
    "invoke_workflow": "workflow",
    "invoke_runner": "chain",
    "execute_tool": "tool",
    "retrieval": "retriever",
    "embeddings": "embedding",
}
OPENINFERENCE_KINDS = {
    "agent",
    "chain",
    "tool",
    "retriever",
    "embedding",
    "reranker",
    "guardrail",
    "evaluator",
    "prompt",
    "decision",
}


def _kind(attrs):
    # OTLP SpanKind (CLIENT, INTERNAL, ...) is independent of the AI operation.
    if kind := attrs.get("langfuse.observation.type"):
        return str(kind).lower()
    operation = str(attrs.get("gen_ai.operation.name", "")).lower()
    if operation in GEN_AI_KINDS:
        return GEN_AI_KINDS[operation]
    role = str(attrs.get("openinference.span.kind", "")).lower()
    if role == "llm":
        return "generation"
    return role if role in OPENINFERENCE_KINDS else "span"


def _indexed_items(attrs, prefix):
    # OpenInference flattens lists into e.g. llm.input_messages.0.message.role.
    # Sparse indices are labels, never allocation sizes.
    items = {}
    for key, value in attrs.items():
        if key.startswith(prefix):
            index, _, field = key[len(prefix) :].partition(".")
            if field and index.isascii() and index.isdigit() and len(index) <= 9:
                items.setdefault(int(index), {})[field] = value
    return [items[i] for i in sorted(items)] or None


def _span_content(attrs, direction, kind):
    value = _first(
        attrs,
        f"coding_agent.{direction}",
        f"langfuse.observation.{direction}",
        f"langfuse.trace.{direction}",
        f"gen_ai.{direction}.messages",
    )
    if value is not None:
        return _content(value)
    value = attrs.get(f"{direction}.value")
    if value is not None:
        if attrs.get(f"{direction}.mime_type") == "text/plain":
            return value
        return _content(value)
    incoming = direction == "input"
    if kind == "tool":
        return _content(attrs.get("gen_ai.tool.call.arguments" if incoming else "gen_ai.tool.call.result"))
    if kind == "retriever":
        if incoming:
            return attrs.get("gen_ai.retrieval.query.text")
        documents = _first(attrs, "gen_ai.retrieval.documents", "retrieval.documents")
        return _content(documents) if documents is not None else _indexed_items(attrs, "retrieval.documents.")
    if kind in ("generation", "llm"):
        key = f"llm.{direction}_messages"
        return _content(attrs[key]) if key in attrs else _indexed_items(attrs, key + ".")
    return None


def _span(raw, resource, scope, metadata=False, redactor=None, data_class=None, fields=None):
    clean = redactor or privacy.Redactor(metadata)
    attrs = clean.attributes(_attrs(raw) if fields is None else fields)
    start = _nano(raw.get("startTimeUnixNano", 0))
    end = _nano(raw.get("endTimeUnixNano", 0))
    status = _object(raw.get("status", {}), "status")
    if status.get("message") is not None and not isinstance(status.get("message"), str):
        raise InvalidField("status message must be text")
    is_error = (
        status.get("code") in (2, "2", "STATUS_CODE_ERROR")
        or str(attrs.get("langfuse.observation.level")).upper() == "ERROR"
    )
    finished = bool(end) and attrs.get("coding_agent.timing.has_end", True) is not False
    kind = _kind(attrs)
    span = {
        "trace_id": _id(raw.get("traceId"), 16),
        "span_id": _id(raw.get("spanId"), 8),
        "parent_span_id": _id(raw.get("parentSpanId"), 8, optional=True),
        "name": clean.label(str(raw.get("name") or "span"), kind),
        "kind": kind,
        "start_ns": start,
        "end_ns": end,
        "start_time": _iso(start),
        "duration_ms": max(0, end - start) / 1e6,
        "status": "error" if is_error else "ok" if finished else "running",
        "status_message": None if clean.metadata else clean.mask(
            status.get("message") or attrs.get("langfuse.observation.status_message")
        ),
        "attributes": attrs,
        "resource": resource,
        "scope": scope,
        "input": _span_content(attrs, "input", kind),
        "output": _span_content(attrs, "output", kind),
        "events": [
            {
                "name": clean.label(str(event.get("name", "")), "event"),
                "time": _iso(_nano(event.get("timeUnixNano", 0))),
                "attributes": clean.attributes(_attrs(event)),
            }
            for event in _items(raw, "events")
        ],
        "links": [
            {
                "trace_id": _id(link.get("traceId"), 16),
                "span_id": _id(link.get("spanId"), 8),
                "attributes": clean.attributes(_attrs(link)),
            }
            for link in _items(raw, "links")
        ],
    }
    if data_class:
        span["data_class"] = data_class
    if clean.counts:
        span["redactions"] = dict(clean.counts)
    return span


def _decode(payload):
    server_metadata = privacy.mode() == "metadata"
    _object(payload, "payload")
    if payload and "resourceSpans" not in payload:
        raise ValueError("expected an OTLP ExportTraceServiceRequest with resourceSpans")
    for group in _items(payload, "resourceSpans"):
        raw_resource = _attrs(_object(group.get("resource", {}), "resource"))
        resources = {}
        for entry in _items(group, "scopeSpans"):
            scope = _object(entry.get("scope", {}), "scope")
            name = scope.get("name", "")
            if not isinstance(name, str):
                raise InvalidField("scope name must be text")
            for raw in _items(entry, "spans"):
                fields = _attrs(raw)
                metadata, kr = server_metadata, False
                clean = privacy.Redactor(metadata)
                if (metadata, kr) not in resources:
                    # Count personal data in shared resource fields once per group.
                    resources[(metadata, kr)] = clean.attributes(raw_resource)
                # Traces without any class setting keep their previous stored form.
                labeled = None
                yield _span(raw, resources[(metadata, kr)], _scope_name(name, metadata), metadata,
                            clean, labeled, fields)


def _scope_name(name, metadata):
    if metadata and name not in ("runflag.native", "langfuse-coding-agents"):
        instrument = _scope_harness(name)
        if instrument not in ("langchain", "langgraph", "deepagents", "llamaindex", "openai", "anthropic"):
            return ""
        return name.split(".")[0] if name.startswith("@") else ".".join(name.split(".")[:3])
    return privacy.mask(name)


def _get_spans(conn, trace_id):
    return [
        json.loads(row["body"])
        for row in conn.execute("SELECT body FROM spans WHERE trace_id=?", (trace_id,))
    ]


def _merge_span(old, new):
    # A queued partial export can arrive after the corresponding Stop event.
    def version(span):
        sequence = span["attributes"].get("coding_agent.sequence", 0)
        return (
            span["attributes"].get("langfuse.trace.metadata.complete") is True,
            span["status"] != "running",
            sequence if isinstance(sequence, int) else 0,
            span["end_ns"],
            span["status"] == "error",
        )

    if version(old) > version(new):
        new, old = old, new
    merged = dict(new)
    for key in ("attributes", "resource"):
        merged[key] = old[key] | new[key]
    merged["kind"] = _kind(merged["attributes"])
    for key in ("parent_span_id", "input", "output"):
        if merged[key] is None:
            merged[key] = old[key]
    if merged["status_message"] is None and merged["status"] == old["status"]:
        merged["status_message"] = old["status_message"]
    for key in ("events", "links"):
        merged[key] = list({_json(item): item for item in old[key] + new[key]}.values())
    merged["events"].sort(key=lambda event: event["time"])
    return merged


def _usage(span):
    attrs = span["attributes"]
    details = _content(attrs.get("langfuse.observation.usage_details"))
    if not isinstance(details, dict):
        details = {}

    def count(value):
        try:
            return max(0, min(int(value), 2**52))
        except (TypeError, ValueError, OverflowError):
            return 0

    # The hook's gen_ai totals are already inclusive of cached and reasoning tokens.
    inp = _first(attrs, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens", "llm.token_count.prompt")
    out = _first(
        attrs, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens", "llm.token_count.completion"
    )
    input_count = count(inp if inp is not None else details.get("input"))
    output_count = count(out if out is not None else details.get("output"))
    agent = attrs.get("langfuse.trace.metadata.agent", attrs.get("gen_ai.agent.name"))
    reported_total = count(details.get("total"))
    # OpenCode's native total can already include cached input. Its adapter
    # exports that original total alongside the generic inclusive OTLP fields.
    if agent == "opencode" and reported_total and reported_total >= output_count:
        input_count = reported_total - output_count
    return input_count, output_count


def _index_opencode(conn, trace_id, root, spans, context, is_subagent):
    conn.execute("DELETE FROM opencode_edges WHERE trace_id=?", (trace_id,))
    edges = []
    if is_subagent:
        session_ref = context.get("langfuse.trace.metadata.subagentSessionId")
        edges.append(
            (
                trace_id,
                root["span_id"],
                "run",
                session_ref if isinstance(session_ref, str) else None,
                root["start_ns"],
                root["end_ns"],
            )
        )
    for span in spans:
        if span["kind"] != "tool":
            continue
        attrs = span["attributes"]
        child_session = attrs.get("langfuse.observation.metadata.subagentSessionId")
        if not isinstance(child_session, str):
            child_session = None
        name = str(attrs.get("gen_ai.tool.name", span["name"])).lower()
        if child_session or name in ("tool:task", "task"):
            edges.append((trace_id, span["span_id"], "task", child_session, span["start_ns"], span["end_ns"]))
    conn.executemany("INSERT OR REPLACE INTO opencode_edges VALUES(?,?,?,?,?,?)", edges)


def _index_calls(conn, trace_id, spans):
    # Store the small grouping fields once so live charts never scan transcript bodies.
    conn.execute("DELETE FROM call_metrics WHERE trace_id=?", (trace_id,))
    calls = []
    for span in spans:
        attrs = span["attributes"]
        if span["kind"] in ("generation", "llm", "embedding", "reranker"):
            kind = "model"
            name = _first(
                attrs,
                "gen_ai.response.model",
                "gen_ai.request.model",
                "langfuse.observation.model",
                "llm.response.model_name",
                "llm.model_name",
                "llm.request.model_name",
                "embedding.model_name",
                "reranker.model_name",
            )
        elif span["kind"] == "tool":
            kind = "tool"
            name = _first(attrs, "gen_ai.tool.name", "tool.name")
        else:
            continue
        duration = None if span["status"] == "running" else span["duration_ms"]
        calls.append(
            (
                trace_id,
                span["span_id"],
                kind,
                str(name or span["name"]),
                span["status"] == "error",
                duration,
                *_usage(span),
            )
        )
    conn.executemany("INSERT INTO call_metrics VALUES(?,?,?,?,?,?,?,?)", calls)
    from . import reports
    reports.index_usage(conn, trace_id, spans)


def _scope_harness(scope):
    # Avoid grouping instrumented apps under OpenTelemetry's default "unknown_service".
    if not isinstance(scope, str):
        return None
    for prefix in (
        "openinference.instrumentation.",
        "opentelemetry.instrumentation.",
        "@arizeai/openinference-instrumentation-",
        "@opentelemetry/instrumentation-",
    ):
        if scope.startswith(prefix):
            name = scope[len(prefix) :].split(".")[0].lower()
            return {"llama_index": "llamaindex", "llama-index": "llamaindex"}.get(name, name) or None
    return None


def _host(span):
    # Never attribute an agent to the collector's own machine or infer its
    # device from the end user. The OTLP hostname is only a fallback label.
    label = span["resource"].get("host.name") or _first(
        span["attributes"], "host.name", "langfuse.trace.metadata.hostname"
    )
    return (label.strip()[:200] or None) if isinstance(label, str) else None


def _refresh(conn, trace_id, *, source=None, received=True, fresh=None):
    spans = sorted(
        fresh if fresh is not None else _get_spans(conn, trace_id),
        key=lambda s: (bool(s["parent_span_id"]), s["start_ns"], s["span_id"]),
    )
    _index_calls(conn, trace_id, spans)
    root = spans[0]
    # SDK exporters may put a session or user only on one span in a trace.
    context = {}
    for item in reversed(spans):
        context.update(item["resource"])
        context.update(item["attributes"])

    # A nested framework can introduce its own conversation or user. Prefer the
    # outer operation, even if the two instrumentations use different keys.
    def identity(*keys):
        value = _first(root["attributes"], *keys)
        return value if value is not None else _first(context, *keys)

    session = identity("langfuse.session.id", "gen_ai.conversation.id", "session.id", "session_id")
    user = identity("langfuse.user.id", "user.id", "enduser.id", "user_id")
    tags = context.get("langfuse.trace.tags", [])
    tags = tags if isinstance(tags, list) else []
    harness = context.get("langfuse.trace.metadata.agent") or next(iter(tags), None)
    harness = harness or identity("gen_ai.agent.name", "gen_ai.workflow.name")
    service = str(context.get("service.name") or "")
    if not harness and service and not service.startswith("unknown_service"):
        harness = service
    if not harness:
        harness = next((name for item in spans if (name := _scope_harness(item["scope"]))), "unknown")
    parent = _first(context, "langfuse.trace.metadata.parentTraceId", "coding_agent.parent_trace_id")
    if parent:
        parent = _id(parent, 16)
        if parent == trace_id:
            parent = None
    is_subagent = bool(
        parent or "subagent" in tags or context.get("langfuse.trace.metadata.subagent") is True
    )
    if harness == "opencode":
        _index_opencode(conn, trace_id, root, spans, context, is_subagent)
    timestamp = min(s["start_ns"] for s in spans)
    last = max(max(s["end_ns"], s["start_ns"]) for s in spans)
    errors = sum(s["status"] == "error" for s in spans)
    running = (
        root["status"] == "running" or root["attributes"].get("langfuse.trace.metadata.complete") is False
    )
    usage = list(map(_usage, spans))
    input_tokens, output_tokens = map(sum, zip(*usage))
    data = {
        "trace_id": trace_id,
        "name": str(context.get("langfuse.trace.name") or root["name"]),
        "session_id": str(session or "unknown"),
        "user_id": str(user or "unknown"),
        "harness": str(harness),
        "turn_index": (
            str(context["langfuse.trace.metadata.turnIndex"])
            if "langfuse.trace.metadata.turnIndex" in context
            else None
        ),
        "is_subagent": int(is_subagent),
        "explicit_parent": parent,
        "start_ns": timestamp,
        "start_time": _iso(timestamp),
        "duration_ms": (last - timestamp) / 1e6,
        "status": "running" if running else "error" if errors else "ok",
        "span_count": len(spans),
        "error_spans": errors,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "input": _json(root["input"]),
        "output": _json(root["output"]),
    }
    columns = ",".join(data)
    placeholders = ",".join(":" + key for key in data)
    conn.execute(f"INSERT OR REPLACE INTO turn_data({columns}) VALUES({placeholders})", data)
    now = datetime.now(UTC).isoformat()
    if received:
        conn.execute(
            """INSERT INTO turn_receipts VALUES(?,?,?,?)
            ON CONFLICT(trace_id) DO UPDATE SET
              source=CASE WHEN source_verified OR excluded.source='unknown' AND NOT excluded.source_verified
                          THEN source ELSE excluded.source END,
              source_verified=MAX(source_verified,excluded.source_verified),
              updated_at=excluded.updated_at""",
            (trace_id, source or _host(root) or "unknown", int(bool(source)), now),
        )
    if running and received:
        latest = max(spans, key=lambda span: max(span["start_ns"], span["end_ns"]))
        event = max((e for span in spans for e in span["events"]), key=lambda e: e["time"], default={})
        conn.execute(
            "INSERT OR REPLACE INTO live_activity VALUES(?,?,?,?,?)",
            (trace_id, now, event.get("name"), event.get("time"), latest["name"]),
        )
    elif not running:
        conn.execute("DELETE FROM live_activity WHERE trace_id=?", (trace_id,))
    # This is a deterministic operational score, recomputed as more spans arrive.
    finished = sum(s["status"] != "running" for s in spans)
    if finished:
        score = 1 - errors / finished
        comment = f"종료된 스팬 {finished}개 중 오류 {errors}개"
        conn.execute(
            """
            INSERT INTO scores(scope,target_id,name,score,comment,mode,created_at)
            VALUES ('turn',?, '스팬 성공률',?,?,'realtime',?)
            ON CONFLICT(scope,target_id,name) WHERE mode='realtime'
            DO UPDATE SET score=excluded.score,comment=excluded.comment,created_at=excluded.created_at
        """,
            (trace_id, score, comment, datetime.now(UTC).isoformat()),
        )
    live_merge.reconcile(conn, trace_id, spans, data)
    if fresh is None:
        conn.execute("DELETE FROM batch_entries WHERE trace_id=?", (trace_id,))
    batches.index_root(conn, trace_id, root, is_subagent)
    session_search.index_children(conn, trace_id, spans)


def ingest(payload):
    from . import teams, writer

    source = teams.source_label()
    # Decode typical batches outside the SQLite lock. Keep large requests and
    # partial updates on the streaming, atomic merge path.
    stream = _decode(payload)
    first = list(islice(stream, 257))
    if not first:
        return {}
    trace = first[0]["trace_id"]
    simple = (
        len(first) <= 256
        and all(s["trace_id"] == trace and not s["attributes"].get("coding_agent.provisional") for s in first)
        and len({s["span_id"] for s in first}) == len(first)
    )
    limit = int(os.getenv("RUNFLAG_INGEST_BATCH_SIZE", "1"))
    if not 1 <= limit <= 64:
        raise ValueError("RUNFLAG_INGEST_BATCH_SIZE must be between 1 and 64.")

    def write(conn):
        if simple and not conn.execute("SELECT 1 FROM spans WHERE trace_id=? LIMIT 1", (trace,)).fetchone():
            conn.executemany(
                "INSERT INTO spans(trace_id,span_id,body) VALUES(?,?,?)",
                ((trace, s["span_id"], _json(s)) for s in first),
            )
            _refresh(conn, trace, source=source, fresh=first)
            return
        affected = set()
        for span in chain(first, stream):
            if not live_merge.prepare(conn, span, source=source):
                continue
            key = (span["trace_id"], span["span_id"])
            old = conn.execute("SELECT body FROM spans WHERE trace_id=? AND span_id=?", key).fetchone()
            if old:
                previous = json.loads(old["body"])
                span = _merge_span(previous, span)
                if span == previous:
                    continue
            conn.execute(
                "INSERT OR REPLACE INTO spans(trace_id,span_id,body) VALUES(?,?,?)", (*key, _json(span))
            )
            affected.add(key[0])
        for trace_id in affected:
            _refresh(conn, trace_id, source=source)

    # Do not hand a partially-consumed decoder to another request's thread.
    writer.submit(teams.database_path(DEFAULT_DB), connect, write, limit if simple else 1)
    return {}


# Upstream Node adapters emit a second, token-free view of the same subagent
# spans. OpenCode emits independent billable child turns instead.
MIRROR = """(is_subagent=1 AND turn_index IS NOT NULL AND total_tokens=0
             AND harness IN ('claude-code','codex','oh-my-pi','pi','antigravity','copilot','deepagents')
             AND parent_trace_id IS NOT NULL)"""
COUNTED = f"NOT {MIRROR}"
SUMMARY = f"""trace_id, name, session_id, user_id, harness, turn_index, is_subagent,
             {MIRROR} AS is_mirror,
             start_time, duration_ms, status, span_count, input_tokens, output_tokens,
             total_tokens, parent_trace_id, source, source_verified, updated_at, data_class"""


def _stale_after():
    try:
        seconds = int(os.getenv("RUNFLAG_STALE_SECONDS", "300"))
    except ValueError:
        return 300
    return seconds if 0 < seconds <= 2**31 - 1 else 300


def _observed(*, unfinished=False):
    # Stale means the server has not seen progress; it is not a final verdict.
    # Project this at query time so a quiet team needs no background cleanup,
    # and a subsequent span or late completion can immediately restore the turn.
    return f"""(
        SELECT t.trace_id, t.name, t.session_id, t.user_id, t.harness, t.turn_index,
               t.is_subagent, t.parent_trace_id, t.start_ns, t.start_time, t.duration_ms,
               t.span_count, t.error_spans, t.input_tokens, t.output_tokens, t.total_tokens, t.input, t.output,
               COALESCE(r.source,'unknown') AS source,
               COALESCE(r.source_verified,0) AS source_verified, r.updated_at,
               CASE WHEN t.status='running'
                     AND COALESCE(julianday(r.updated_at),0)<=julianday('now')-{_stale_after()}/86400.0
                    THEN 'stale' ELSE t.status END AS status, NULL AS data_class
        FROM turn_view t LEFT JOIN turn_receipts r USING(trace_id)
        
        {"WHERE t.status='running'" if unfinished else ""}
    )"""


DIMENSIONS = ("session_id", "user_id", "harness", "source")
ORIGIN_FIELDS = (*DIMENSIONS, "source_verified")
SESSION_GROUP = ",".join(ORIGIN_FIELDS)


def _page(filters):
    try:
        limit = int(filters.get("limit", 100))
        offset = int(filters.get("offset", 0))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("limit and offset must be integers") from exc
    if not 1 <= limit <= 1000 or not 0 <= offset < 2**63:
        raise ValueError("limit must be 1..1000 and offset must be nonnegative")
    return limit, offset


def _where(filters, fields, searchable, *, dated=False):
    clauses, args = [], []
    if dated and "days" in filters:
        days = _days(filters["days"])
        if days:
            now = time.time_ns()
            clauses.append("start_ns BETWEEN ? AND ?")
            args.extend([now - days * DAY_NS, now])
    for field in fields:
        if filters.get(field) not in (None, ""):
            clauses.append(f"{field}=?")
            value = filters[field]
            if field == "source_verified":
                if value not in (0, 1, "0", "1"):
                    raise ValueError("source_verified must be 0 or 1")
                value = int(value)
            if field == "data_class" and value not in ("C", "S", "O"):
                raise ValueError("data_class must be C, S or O")
            args.append(value)
    if searchable and filters.get("q"):
        clauses.append("(" + " OR ".join(f"instr(lower({col}),lower(?))>0" for col in searchable) + ")")
        args.extend([filters["q"]] * len(searchable))
    return " AND ".join(clauses) or "1", args


def _rows(conn, sql, args):
    return [dict(row) for row in conn.execute(sql, args)]


def _trace_snapshot(conn, filters):
    # A native hook ID may become an alias while a bookmarked turn is open.
    # Resolve it and read its rows under the same SQLite snapshot.
    conn.execute("BEGIN")
    for field in ("trace_id", "parent_trace_id"):
        if filters.get(field):
            filters[field] = live_merge.resolve(conn, filters[field])


def turns(**filters):
    with closing(connect()) as conn:
        _trace_snapshot(conn, filters)
        where, args = _where(
            filters,
            ("trace_id", *ORIGIN_FIELDS, "status", "parent_trace_id", "data_class"),
            ("name", "trace_id", *DIMENSIONS),
            dated=True,
        )
        return _rows(
            conn,
            f"""SELECT {SUMMARY} FROM {_observed()} WHERE {where}
                      ORDER BY start_ns DESC,trace_id LIMIT ? OFFSET ?""",
            (*args, *_page(filters)),
        )


def active(status="running", **filters):
    if status not in ("running", "stale", "all"):
        raise ValueError("status must be running, stale or all")
    if status != "all":
        filters["status"] = status
    where, args = _where(filters, (*ORIGIN_FIELDS, "status"), ("name", "trace_id", *DIMENSIONS))
    with closing(connect()) as conn:
        return _rows(
            conn,
            f"""SELECT t.*, a.last_event, a.last_event_time, a.last_span
                     FROM (SELECT {SUMMARY} FROM {_observed(unfinished=True)} WHERE {where}) t
                     LEFT JOIN live_activity a USING(trace_id)
                     ORDER BY t.updated_at DESC, t.trace_id LIMIT ? OFFSET ?""",
            (*args, *_page(filters)),
        )


def activity(**filters):
    """Summarize all devices in the current workspace, independent of list pagination."""
    where, args = _where(filters, ORIGIN_FIELDS, DIMENSIONS)
    with closing(connect()) as conn:
        sources = _rows(
            conn,
            f"""SELECT source, user_id, MAX(updated_at) AS last_seen,
                       SUM(status='running') AS active_count, SUM(status='stale') AS stale_count,
                       MIN(source_verified) AS source_verified
                FROM {_observed()} WHERE {where}
                GROUP BY source,user_id ORDER BY active_count DESC, last_seen DESC, source, user_id""",
            args,
        )
    busy = [row for row in sources if row["active_count"]]
    return {
        "active_count": sum(row["active_count"] for row in busy),
        "stale_count": sum(row["stale_count"] for row in sources),
        "active_users": len({row["user_id"] for row in busy} - {"unknown"}),
        "active_sources": len({row["source"] for row in busy} - {"unknown"}),
        "stale_after_seconds": _stale_after(),
        "sources": sources,
    }


FAMILY_LIMIT = 256


def _family(conn, turn):
    """Walk both ways from a focused trace, including siblings, under the same snapshot."""
    # A restored session may exist on another device. Never follow a supplied
    # parent ID into another origin. Explicit delegation can switch agent names,
    # but inferred parents must match the harness as well (see turn_view).
    origin = """CROSS JOIN turn_receipts r ON r.trace_id=t.trace_id
        WHERE t.session_id=:session_id AND t.user_id=:user_id
        AND r.source=:source AND r.source_verified=:source_verified"""
    # UNION, rather than UNION ALL, deduplicates each visited trace even when
    # agents report a cycle. Separate indexed branches avoid scanning every
    # turn for a computed parent ID. Only matching traces need full summaries.
    rows = _rows(
        conn,
        f"""WITH RECURSIVE opencode AS MATERIALIZED (
            SELECT t.trace_id,t.parent_trace_id,t.turn_index
            FROM turn_view t {origin}
            AND t.is_subagent=1 AND t.explicit_parent IS NULL AND t.harness='opencode'
        ), linked(id,up,agent,idx,sub) AS (
            SELECT :trace_id,:parent_trace_id,:harness,:turn_index,:is_subagent
            UNION
            SELECT t.trace_id,t.parent_trace_id,t.harness,t.turn_index,t.is_subagent
            FROM linked f CROSS JOIN turn_view t ON t.trace_id=f.up
            {origin}
            UNION
            SELECT t.trace_id,t.explicit_parent,t.harness,t.turn_index,t.is_subagent
            FROM linked f CROSS JOIN turn_data t ON t.explicit_parent=f.id
            {origin} AND t.is_subagent=1
            UNION
            SELECT t.trace_id,f.id,t.harness,t.turn_index,t.is_subagent
            FROM linked f CROSS JOIN turn_view t ON t.harness=f.agent
            {origin} AND t.is_subagent=1 AND t.explicit_parent IS NULL
            AND f.agent!='opencode' AND f.sub=0 AND f.idx=t.turn_index
            AND t.parent_trace_id=f.id
            UNION
            SELECT t.trace_id,f.id,'opencode',t.turn_index,1
            FROM linked f CROSS JOIN opencode t ON t.parent_trace_id=f.id
            WHERE f.agent='opencode'
            LIMIT :max_nodes
        )
        SELECT {SUMMARY},start_ns,error_spans FROM linked CROSS JOIN {_observed()} ON trace_id=id""",
        {**turn, "max_nodes": FAMILY_LIMIT + 1},
    )
    # Older installations keyed receipts by label. Once a second credential
    # shares that label we cannot reliably attribute related traces.
    if (
        len(rows) > 1
        and turn["source_verified"]
        and conn.execute("SELECT ambiguous_source(?)", (turn["source"],)).fetchone()[0]
    ):
        rows = [item for item in rows if item["trace_id"] == turn["trace_id"]]
    truncated = len(rows) > FAMILY_LIMIT
    rows = rows[:FAMILY_LIMIT]
    nodes = {item["trace_id"]: item for item in rows}
    # Each node has at most one parent. Any cycle in this connected component
    # must be on the ancestor path. Cut it consistently from every focus.
    path = {}
    current = turn["trace_id"]
    while current in nodes and current not in path:
        path[current] = len(path)
        current = nodes[current]["parent_trace_id"]
    cycle = current in path
    if cycle:
        first = min(list(path)[path[current] :])
        nodes[first]["parent_trace_id"] = None
    for item in rows:
        if item["parent_trace_id"] not in nodes:
            item["parent_trace_id"] = None
            item["is_mirror"] = 0
    rows.sort(key=lambda item: (item["start_ns"], item["trace_id"]))
    return rows, truncated, cycle


def detail(trace_id):
    with closing(connect()) as conn:
        conn.execute("BEGIN")  # read summary, children and scores from one snapshot
        trace_id = live_merge.resolve(conn, trace_id)
        row = conn.execute(
            f"SELECT {SUMMARY},start_ns,error_spans,input,output FROM {_observed()} WHERE trace_id=?", (trace_id,)
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        batch = conn.execute("SELECT * FROM batch_entries WHERE trace_id=?", (trace_id,)).fetchone()
        if batch:
            result["batch"] = dict(batch)
        for field in ("input", "output"):
            result[field] = json.loads(result[field])
        result["spans"] = sorted(_get_spans(conn, trace_id), key=lambda s: (s["start_ns"], s["span_id"]))
        if result["status"] == "stale":
            for span in result["spans"]:
                if span["status"] == "running":
                    span["status"] = "stale"
                    span["duration_ms"] = None
        family, truncated, cycle = _family(conn, row)
        result["family"] = family
        result["family_truncated"] = truncated
        result["family_cycle"] = cycle
        result["children"] = [item for item in family if item["parent_trace_id"] == trace_id]
        focus = next(item for item in family if item["trace_id"] == trace_id)
        result["parent_trace_id"] = focus["parent_trace_id"]
        result["is_mirror"] = focus["is_mirror"]
        result["evaluations"] = _rows(
            conn,
            """SELECT *,target_id AS trace_id,
                                      ? AS session_id, ? AS user_id FROM scores
                                      WHERE scope='turn' AND target_id=? ORDER BY created_at DESC,id DESC""",
            (row["session_id"], row["user_id"], trace_id),
        )
        feedback.decorate(conn, result["evaluations"])
        return result


DAY_NS = 86_400_000_000_000


def _days(value):
    days = int(value)
    if days not in (0, 1, 7, 30):
        raise ValueError("기간은 전체(0), 1일, 7일, 30일 중 선택하세요.")
    return days


def analytics(days=7, **filters):
    days = _days(days)
    end = time.time_ns()
    buckets = {1: 24, 7: 28, 30: 30, 0: 30}[days]
    with closing(connect()) as conn:
        conn.execute("BEGIN")
        if days:
            start = end - days * DAY_NS
        else:
            first, last = conn.execute("SELECT MIN(start_ns), MAX(start_ns) FROM turn_data").fetchone()
            end = last if last is not None else end
            start = max(0, min(first if first is not None else end, end - 60_000_000_000))
        width = (end - start) // buckets + 1
        # Keep all dimensions in a single consistent snapshot as new spans arrive.
        # Use the original running flag for denominators. A silent agent has
        # not finished, so its placeholder duration and outcome must not count.
        where, args = _where(filters, ORIGIN_FIELDS, ())
        conn.execute(
            f"""CREATE TEMP TABLE cohort AS SELECT trace_id,{SESSION_GROUP},start_ns,status,
                        duration_ms,input_tokens,output_tokens,total_tokens FROM (
                        SELECT t.*,COALESCE(r.source,'unknown') AS source,
                               COALESCE(r.source_verified,0) AS source_verified
                        FROM turn_view t LEFT JOIN turn_receipts r USING(trace_id))
                        WHERE start_ns BETWEEN ? AND ? AND {COUNTED} AND {where}""",
            (start, end, *args),
        )
        totals = conn.execute(
            """SELECT (start_ns-?)/? AS bucket, COUNT(*) AS turn_count,
                                 SUM(status='error') AS error_count, SUM(total_tokens) AS total_tokens
                                 FROM cohort GROUP BY bucket""",
            (start, width),
        )
        timeline = [
            {"start_time": _iso(start + i * width), "turn_count": 0, "error_count": 0, "total_tokens": 0}
            for i in range(buckets)
        ]
        for row in totals:
            values = dict(row)
            index = values.pop("bucket")
            timeline[index].update(values)
        harnesses = _rows(
            conn,
            f"""WITH ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY harness ORDER BY status='running', duration_ms) AS idx,
                   SUM(status!='running') OVER (PARTITION BY harness) AS finished FROM cohort
            ) SELECT harness, COUNT(*) AS turn_count, SUM(status='error') AS error_count,
               COUNT(DISTINCT json_array({SESSION_GROUP})) AS session_count, SUM(input_tokens) AS input_tokens,
               SUM(output_tokens) AS output_tokens, SUM(total_tokens) AS total_tokens,
               AVG(CASE WHEN status!='running' THEN duration_ms END) AS avg_duration_ms,
               MAX(CASE WHEN idx=(finished*95+99)/100 THEN duration_ms END) AS p95_duration_ms,
               AVG(CASE WHEN status!='running' THEN status='ok' END) AS success_rate
            FROM ranked GROUP BY harness ORDER BY turn_count DESC,harness""",
            (),
        )
        calls = _rows(
            conn,
            """SELECT m.kind,m.name,COUNT(*) AS call_count,SUM(m.failed) AS error_count,
                AVG(m.duration_ms) AS avg_duration_ms, SUM(m.input_tokens) AS input_tokens,
                SUM(m.output_tokens) AS output_tokens,SUM(m.input_tokens+m.output_tokens) AS total_tokens
                FROM cohort c JOIN call_metrics m ON m.trace_id=c.trace_id
                GROUP BY m.kind,m.name ORDER BY call_count DESC,m.name""",
            (),
        )
    return {
        "days": days,
        "start_time": _iso(start),
        "end_time": _iso(end),
        "timeline": timeline,
        "harnesses": harnesses,
        "tools": [r for r in calls if r["kind"] == "tool"],
        "models": [r for r in calls if r["kind"] == "model"],
    }


def _groups(group, filters):
    where, args = _where(filters, (*ORIGIN_FIELDS, "status", "data_class"), (group,), dated=True)
    group_by = SESSION_GROUP if group == "session_id" else group
    extra = (
        "user_id,1 AS user_count,harness,source,source_verified"
        if group == "session_id"
        else f"COUNT(DISTINCT json_array({SESSION_GROUP})) AS session_count"
    )
    with closing(connect()) as conn:
        return _rows(
            conn,
            f"""SELECT {group}, {extra}, COUNT(*) AS turn_count,
            SUM(span_count) AS span_count, SUM(status='error') AS error_count,
            SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
            SUM(total_tokens) AS total_tokens, MAX(start_time) AS last_seen,
            CASE MAX(CASE data_class WHEN 'C' THEN 3 WHEN 'S' THEN 2 WHEN 'O' THEN 1 END)
              WHEN 3 THEN 'C' WHEN 2 THEN 'S' WHEN 1 THEN 'O' END AS data_class
            FROM {_observed()} WHERE {COUNTED} AND {where} GROUP BY {group_by}
            ORDER BY last_seen DESC,{group_by} LIMIT ? OFFSET ?""",
            (*args, *_page(filters)),
        )


def sessions(**filters):
    if filters.get("q"):
        query = session_search.validate(filters)
        where, args = _where(filters, (*ORIGIN_FIELDS, "status", "data_class"), (), dated=True)
        with closing(connect()) as conn:
            return session_search.search(
                conn, query, filters.get("search_in", "all"),
                _observed(), SESSION_GROUP, f"{COUNTED} AND {where}", args, _page(filters),
            )
    return _groups("session_id", filters)


def users(**filters):
    return _groups("user_id", filters)


TARGET_FIELDS = {"turn": "trace_id", "session": "session_id", "user": "user_id"}


def _session_origin_count(target):
    # Always check all workspace roots, even for a filtered report or a saved
    # sample. A child, time window or user filter must not redefine the owner.
    return f"""(SELECT COUNT(*) + COALESCE(MAX(ambiguous),0) FROM (
        SELECT DISTINCT origin.user_id,origin.harness,receipt.source,receipt.source_verified,
            CASE WHEN receipt.source_verified THEN ambiguous_source(receipt.source) ELSE 0 END AS ambiguous
        FROM turn_data origin LEFT JOIN turn_receipts receipt USING(trace_id)
        WHERE origin.session_id={target} AND origin.is_subagent=0 LIMIT 2
    ))"""


def safe_session_sql(target):
    """SQL predicate for a trusted, qualified outer column or SQL expression."""
    return f"(lower(trim({target})) NOT IN ('','unknown') AND {_session_origin_count(target)}=1)"


def session_issue(db, target):
    """Validate in the same SQLite transaction as the corresponding read or write."""
    count = db.execute(f"SELECT {_session_origin_count('?')}", (target,)).fetchone()[0]
    if target.strip(" ").lower() in ("", "unknown") or not count:
        return "세션의 상위 턴을 찾을 수 없습니다. 개별 턴을 평가하세요."
    if count > 1:
        return "여러 사용자·하네스·수집원이 같은 세션 ID를 사용합니다. 개별 턴을 평가하세요."
    return ""


def evaluate(body):
    _object(body, "evaluation")
    targets = [(scope, field) for scope, field in TARGET_FIELDS.items() if body.get(field)]
    if len(targets) != 1:
        raise ValueError("give exactly one trace_id, session_id or user_id")
    scope, field = targets[0]
    target = body[field]
    if not isinstance(target, str):
        raise InvalidField("evaluation target must be text")
    name = body.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 150:
        raise ValueError("name must be 1..150 characters")
    score = body.get("score")
    if isinstance(score, bool) or not isinstance(score, (float, int)) or not 0 <= score <= 1:
        raise ValueError("score must be a number between zero and one")
    comment = body.get("comment", "")
    if not isinstance(comment, str) or len(comment) > 8000:
        raise ValueError("comment must be text up to 8000 characters")
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if scope == "turn":
            target = live_merge.resolve(conn, target)
        if not conn.execute(f"SELECT 1 FROM turn_data WHERE {field}=? LIMIT 1", (target,)).fetchone():
            raise ValueError("evaluation target does not exist")
        if scope == "session" and (issue := session_issue(conn, target)):
            from . import teams

            raise teams.Problem(409, issue)
        cursor = conn.execute(
            """INSERT INTO scores(scope,target_id,name,score,comment,mode,created_at)
                          VALUES(?,?,?,?,?,'posthoc',?)""",
            (scope, target, name.strip(), score, comment, datetime.now(UTC).isoformat()),
        )
        item = dict(conn.execute(
            f"SELECT *,target_id AS {field} FROM scores WHERE id=?", (cursor.lastrowid,)
        ).fetchone())
        feedback.save(conn, body, item)
        return feedback.decorate(conn, [item])[0]


def evaluations(**filters):
    # Group-level scores are calculated in the same snapshot as turn scores.
    # A late span or retry therefore cannot leave a stale score on another row.
    rollups = []
    for scope, field in (("session", "session_id"), ("user", "user_id")):
        eligible = "t.is_subagent=0" if scope == "session" else COUNTED
        rollups.append(f"""SELECT '{scope}:' || {field} AS id, '{scope}' AS scope, {field} AS target_id,
            '평균 턴 성공률' AS name, AVG(s.score) AS score, COUNT(*) || '개 턴의 스팬 성공률 평균' AS comment,
            'realtime' AS mode, MAX(s.created_at) AS created_at FROM turn_view AS t
            JOIN scores AS s ON s.scope='turn' AND s.mode='realtime' AND s.target_id=t.trace_id
            WHERE {eligible} GROUP BY {field}""")
    with closing(connect()) as conn:
        _trace_snapshot(conn, filters)
        where, args = _where(
            filters, ("scope", "mode", "trace_id", "session_id", "user_id"), ("name", "comment", "target_id")
        )
        rows = _rows(
            conn,
            f"""WITH all_scores AS (SELECT * FROM scores UNION ALL
            {" UNION ALL ".join(rollups)}),
            with_context AS (SELECT s.*,
                CASE WHEN s.scope='turn' THEN s.target_id END AS trace_id,
                CASE WHEN s.scope='session' THEN s.target_id ELSE t.session_id END AS session_id,
                CASE WHEN s.scope='user' THEN s.target_id ELSE t.user_id END AS user_id
                FROM all_scores s LEFT JOIN turn_data t ON s.scope='turn' AND t.trace_id=s.target_id)
            SELECT * FROM with_context AS c WHERE {where}
              AND (c.scope!='session' OR {safe_session_sql("c.target_id")})
            ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""",
            (*args, *_page(filters)),
        )
        return feedback.decorate(conn, rows)


def logs(**filters):
    """Page recorded spans, including their events, independently of trace size."""
    with closing(connect()) as conn:
        _trace_snapshot(conn, filters)
        where, args = _where(
            filters,
            ("trace_id", "span_id", *DIMENSIONS, "status"),
            ("trace_id", "span_id", "name", "body"),
        )
        rows = conn.execute(
            f"""WITH records AS (
            SELECT s.trace_id,s.span_id,s.body,t.session_id,t.user_id,t.harness,t.source,t.updated_at,
                json_extract(body,'$.start_ns') AS timestamp,
                CASE WHEN t.status='stale' AND json_extract(body,'$.status')='running'
                     THEN 'stale' ELSE json_extract(body,'$.status') END AS status,
                json_extract(body,'$.name') AS name
            FROM spans s JOIN {_observed()} t ON t.trace_id=s.trace_id
        ) SELECT body,session_id,user_id,harness,source,updated_at,status FROM records WHERE {where}
        ORDER BY timestamp DESC,trace_id,span_id LIMIT ? OFFSET ?""",
            (*args, *_page(filters)),
        )
        output = []
        for row in rows:
            info = dict(row)
            record = json.loads(info.pop("body")) | info
            if record["status"] == "stale":
                record["duration_ms"] = None
            output.append(record)
        return output
