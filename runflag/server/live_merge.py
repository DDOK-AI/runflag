"""Fold pre-transcript hook activity into the authoritative exported OTLP turn.

An agent's prompt hook can run before there is a turn ID. The server assigns
that request a slot, preserving the original URL when the transcript arrives.
All operations run inside the store's existing SQLite writer transaction.
"""

import json
import re


def _exists(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='native_turns'").fetchone()


def resolve(conn, trace_id):
    if _exists(conn):
        row = conn.execute("SELECT canonical FROM native_turns WHERE id=?", (trace_id,)).fetchone()
        if row and row["canonical"]:
            return row["canonical"]
    return trace_id


def _save(conn, span):
    body = json.dumps(span, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    conn.execute(
        "UPDATE spans SET body=? WHERE trace_id=? AND span_id=?", (body, span["trace_id"], span["span_id"])
    )


def prepare(conn, span, *, source=None):
    attrs = span["attributes"]
    if attrs.get("coding_agent.provisional") is not True:
        return True
    if not _exists(conn):
        conn.execute("""CREATE TABLE native_turns(
            id TEXT PRIMARY KEY, root TEXT NOT NULL, harness TEXT NOT NULL, session TEXT NOT NULL,
            user TEXT NOT NULL, started INTEGER NOT NULL, ended INTEGER, hint TEXT, canonical TEXT)""")
        conn.execute("CREATE INDEX native_active ON native_turns(session,harness,user,ended)")
    conn.execute("CREATE INDEX IF NOT EXISTS native_canonical ON native_turns(canonical)")
    phase = attrs.get("coding_agent.phase")
    session = attrs.get("session.id")
    harness = attrs.get("gen_ai.agent.name")
    user = attrs.get("user.id")
    hint = attrs.get("coding_agent.canonical_id")
    if (
        span["scope"] != "runflag.native"
        or span["parent_span_id"]
        or phase not in ("start", "step", "stop")
        or not all(isinstance(field, str) and field for field in (session, harness, user))
        or (hint is not None and (not isinstance(hint, str) or not re.fullmatch("[a-f0-9]{32}", hint)))
    ):
        raise ValueError("invalid native hook metadata")
    current = conn.execute(
        """SELECT n.* FROM native_turns n
        LEFT JOIN turn_receipts r ON r.trace_id=COALESCE(n.canonical,n.id)
        WHERE session=? AND harness=? AND user=? AND ended IS NULL
        AND (r.source_verified IS NOT 1 OR r.source=?)
        AND (hint IS NULL OR ? IS NULL OR hint=?) ORDER BY started DESC LIMIT 1""",
        (session, harness, user, source, hint, hint),
    ).fetchone()
    late = False
    if current is None and phase == "step":
        # Only a prompt opens a turn. A tool or subagent hook that fires after
        # the turn was closed (late SubagentStop, idle notification, a step
        # between a partial export and Stop) belongs to the latest turn of
        # this identity, never to a new single-span turn of its own.
        current = conn.execute(
            """SELECT n.* FROM native_turns n
            LEFT JOIN turn_receipts r ON r.trace_id=COALESCE(n.canonical,n.id)
            WHERE session=? AND harness=? AND user=? AND started<=?
            AND (r.source_verified IS NOT 1 OR r.source=?)
            AND (hint IS NULL OR ? IS NULL OR hint=?) ORDER BY started DESC LIMIT 1""",
            (session, harness, user, span["start_ns"], source, hint, hint),
        ).fetchone()
        late = current is not None
    if current is None:
        if hint and conn.execute("SELECT 1 FROM turn_data WHERE trace_id=?", (hint,)).fetchone():
            return False
        if phase == "stop":
            return False  # The final export already arrived, or this was an idle shutdown.
        if conn.execute("SELECT 1 FROM turn_data WHERE trace_id=?", (span["trace_id"],)).fetchone():
            return False
        return bool(
            conn.execute(
                """INSERT OR IGNORE INTO native_turns
            (id,root,harness,session,user,started,hint) VALUES (?,?,?,?,?,?,?)""",
                (span["trace_id"], span["span_id"], harness, session, user, span["start_ns"], hint),
            ).rowcount
        )
    if span["start_ns"] < current["started"]:
        return False  # late event belonging to a previous turn
    old = conn.execute(
        "SELECT body FROM spans WHERE trace_id=? AND span_id=?",
        (current["canonical"] or current["id"], current["root"]),
    ).fetchone()
    end = span["end_ns"] if phase == "stop" else None
    if old:
        previous = json.loads(old["body"])
        if current["canonical"]:
            # A transcript containing only part of the turn arrived between hooks.
            # Attach events directly to that root, keeping its identity and timings.
            events, status = span["events"], span["status"]
            span.update(previous)
            span["events"] = events
            if phase == "stop":
                span["attributes"]["langfuse.trace.metadata.complete"] = True
                if span["status"] == "running" or status == "error":
                    span["status"] = status
        else:
            for key in ("trace_id", "span_id", "start_ns", "start_time"):
                span[key] = previous[key]
            span["duration_ms"] = max(0, span["end_ns"] - span["start_ns"]) / 1e6
    if late:
        # The closed turn stays closed: a late hook does not make it running again.
        conn.execute("UPDATE native_turns SET hint=COALESCE(hint,?) WHERE id=?", (hint, current["id"]))
    else:
        conn.execute(
            "UPDATE native_turns SET ended=?,hint=COALESCE(hint,?) WHERE id=?", (end, hint, current["id"])
        )
    return True


def reconcile(conn, trace_id, spans, data):
    if not _exists(conn):
        return
    root = next((s for s in spans if not s["parent_span_id"]), None)
    if not root or root["scope"] != "langfuse-coding-agents":
        return
    running = data["status"] == "running"
    if conn.execute("SELECT 1 FROM native_turns WHERE canonical=?", (trace_id,)).fetchone():
        if not running:
            conn.execute(
                "UPDATE native_turns SET ended=? WHERE canonical=? AND ended IS NULL",
                (root["end_ns"], trace_id),
            )
        return
    # Match by upstream trace ID whenever the native payload contained a turn
    # key. Otherwise require a unique overlapping run in the same identity.
    session = data["session_id"]
    if data["is_subagent"] and data["harness"] == "opencode":
        session = root["attributes"].get("langfuse.trace.metadata.subagentSessionId", session)
    # A team member can run the same restored session on two devices.
    # Never fold a turn from a different named ingest key into this one.
    incoming = conn.execute(
        "SELECT source FROM turn_receipts WHERE trace_id=? AND source_verified=1", (trace_id,)
    ).fetchone()
    source = incoming["source"] if incoming else None
    candidates = """SELECT n.* FROM native_turns n
        LEFT JOIN turn_receipts r ON r.trace_id=n.id
        WHERE (r.source_verified IS NOT 1 OR r.source=?) AND """
    row = conn.execute(
        candidates
        + """hint=? AND canonical IS NULL
                       AND session=? AND harness=? AND user=?""",
        (source, trace_id, session, data["harness"], data["user_id"]),
    ).fetchone()
    if not row and not data["is_subagent"]:
        end = max(root["start_ns"], root["end_ns"])
        matches = conn.execute(
            candidates
            + """session=? AND harness=? AND user=?
            AND canonical IS NULL AND hint IS NULL AND started<=? AND COALESCE(ended,?)>=?
            AND started>=? LIMIT 2""",
            (
                source,
                session,
                data["harness"],
                data["user_id"],
                end + 2_000_000_000,
                end,
                root["start_ns"] - 2_000_000_000,
                root["start_ns"] - 30_000_000_000,
            ),
        ).fetchall()
        if len(matches) == 1:
            row = matches[0]
    if not row or row["id"] == trace_id:
        return
    old = conn.execute(
        "SELECT body FROM spans WHERE trace_id=? AND span_id=?", (row["id"], row["root"])
    ).fetchone()
    if not old:
        return
    root["events"] = sorted(json.loads(old["body"])["events"] + root["events"], key=lambda e: e["time"])
    _save(conn, root)
    conn.execute(
        "UPDATE native_turns SET canonical=?, root=?, ended=? WHERE id=?",
        (trace_id, root["span_id"], row["ended"] if running else root["end_ns"], row["id"]),
    )
    if running and root["events"]:
        event = root["events"][-1]
        conn.execute(
            "UPDATE live_activity SET last_event=?,last_event_time=? WHERE trace_id=? AND "
            "(last_event_time IS NULL OR last_event_time<?)",
            (event["name"], event["time"], trace_id, event["time"]),
        )
    conn.execute("DELETE FROM scores WHERE scope='turn' AND mode='realtime' AND target_id=?", (row["id"],))
    conn.execute("UPDATE scores SET target_id=? WHERE scope='turn' AND target_id=?", (trace_id, row["id"]))
    conn.execute("DELETE FROM spans WHERE trace_id=?", (row["id"],))
    conn.execute("DELETE FROM turn_data WHERE trace_id=?", (row["id"],))
