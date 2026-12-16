"""Session diagnosis: what happened inside each turn of one coding-agent session.

A trace viewer shows one turn at a time. This reads every turn of a session and
reports what a reviewer would otherwise piece together by hand: how the context
grew, which tools ran and failed, where the agent repeated itself, retried after
an error, compacted its context or was stopped. Content is only hashed, never
returned, so a reader sees the same thing with or without content capture.
"""

import hashlib
import json
from collections import Counter, defaultdict
from contextlib import closing

from . import store

MAX_TURNS = 400
MAX_POINTS = 400
REPEAT_AT = 3
EVENT_SIGNALS = {
    "Context compacted": ("compact", "문맥 압축"),
    "Turn aborted": ("abort", "사용자가 중단"),
    "Turn error": ("error", "턴 오류"),
    "tool_result_missing": ("missing", "도구 결과 없음"),
}


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _digest(span):
    attrs = span["attributes"]
    value = attrs.get("coding_agent.input") or attrs.get("langfuse.observation.input") or span.get("input")
    if value in (None, "", {}, []):
        return None
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _turn(trace, spans):
    spans = sorted(spans, key=lambda s: (s["start_ns"], s["span_id"]))
    tools = [s for s in spans if s["kind"] == "tool"]
    models = [s for s in spans if s["kind"] == "generation"]
    signals = []
    calls = Counter((s["name"], _digest(s)) for s in tools if _digest(s))
    for (name, _), count in calls.items():
        if count >= REPEAT_AT:
            signals.append({"type": "repeat", "label": "같은 호출 반복", "tool": name, "count": count})
    retries = Counter()
    for index, item in enumerate(tools):
        if item["status"] == "error":
            after = next((s for s in tools[index + 1 :] if s["name"] == item["name"]), None)
            if after is not None:
                retries[item["name"]] += 1
    for name, count in retries.items():
        signals.append({"type": "retry", "label": "실패 후 재시도", "tool": name, "count": count})
    events = Counter()
    for span in spans:
        for event in span.get("events") or []:
            key = event["name"].split(" · ")[0]
            if key in EVENT_SIGNALS:
                events[key] += 1
    for key, count in events.items():
        kind, label = EVENT_SIGNALS[key]
        signals.append({"type": kind, "label": label, "count": count})
    points = []
    read = prompt = 0
    by_id = {s["span_id"]: s for s in spans}

    def nested_agent(span):
        # A model call under a subagent span works in that subagent's own context window.
        parent, hops = by_id.get(span["parent_span_id"]), 0
        while parent is not None and hops < 64:
            if parent["kind"] == "agent" and parent["parent_span_id"]:
                return True
            parent, hops = by_id.get(parent["parent_span_id"]), hops + 1
        return False

    for span in models:
        attrs = span["attributes"]
        tokens = _int(attrs.get("gen_ai.usage.input_tokens"))
        prompt += tokens
        read += _int(attrs.get("gen_ai.usage.cache_read.input_tokens"))
        if tokens and not nested_agent(span):
            points.append({"time": span["start_time"], "tokens": tokens, "trace_id": trace["trace_id"]})
    return {
        "trace_id": trace["trace_id"],
        "index": trace["turn_index"],
        "harness": trace["harness"],
        "subagent": bool(trace["is_subagent"]),
        "start_time": trace["start_time"],
        "duration_ms": trace["duration_ms"],
        "status": trace["status"],
        "models": len(models),
        "tools": len(tools),
        "tool_errors": sum(s["status"] == "error" for s in tools),
        "peak_context": max((p["tokens"] for p in points), default=0),
        "cache_ratio": round(read / prompt, 3) if prompt else None,
        "output_tokens": trace["output_tokens"] or 0,
        "signals": [s | {"trace_id": trace["trace_id"]} for s in signals],
    }, points, tools


def session(query):
    session_id = str(query.get("session_id") or "").strip()
    if not session_id:
        raise ValueError("session_id가 필요합니다.")
    with closing(store.connect()) as conn:
        rows = conn.execute(
            """SELECT trace_id,turn_index,harness,is_subagent,start_time,duration_ms,status,output_tokens
            FROM turn_data WHERE session_id=? ORDER BY start_ns LIMIT ?""",
            (session_id, MAX_TURNS + 1),
        ).fetchall()
        truncated = len(rows) > MAX_TURNS
        turns, points, tools = [], [], defaultdict(lambda: {"count": 0, "errors": 0, "total_ms": 0.0})
        for row in rows[:MAX_TURNS]:
            turn, series, calls = _turn(dict(row), store._get_spans(conn, row["trace_id"]))
            turns.append(turn)
            if not turn["subagent"]:  # a subagent has its own, separate context window
                points += series
            for call in calls:
                entry = tools[call["name"]]
                entry["count"] += 1
                entry["errors"] += call["status"] == "error"
                entry["total_ms"] += call["duration_ms"] or 0
    points.sort(key=lambda p: p["time"])
    if len(points) > MAX_POINTS:
        step = len(points) / MAX_POINTS
        points = [points[int(i * step)] for i in range(MAX_POINTS)]
    signals = [s for t in turns for s in t["signals"]]
    return {
        "session_id": session_id,
        "truncated": truncated,
        "harnesses": sorted({t["harness"] for t in turns if t["harness"]}),
        "totals": {
            "turns": sum(not t["subagent"] for t in turns),
            "subagent_turns": sum(t["subagent"] for t in turns),
            "models": sum(t["models"] for t in turns),
            "tools": sum(t["tools"] for t in turns),
            "tool_errors": sum(t["tool_errors"] for t in turns),
            "peak_context": max((t["peak_context"] for t in turns), default=0),
            "signals": len(signals),
        },
        "turns": turns,
        "context": points,
        "tools": sorted(
            ({"name": name} | value | {"total_ms": round(value["total_ms"])} for name, value in tools.items()),
            key=lambda t: (-t["count"], t["name"]),
        ),
        "signals": signals,
    }
