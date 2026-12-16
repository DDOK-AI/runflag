"""Search the stored conversation in an already authorized project database."""

import json
import re

from . import privacy

# Keep pointers only. No second copy of prompts, tool data, or credentials in
# a search table. Older DBs are readable immediately without a full rebuild.
SCHEMA = """
CREATE TABLE IF NOT EXISTS dialog_refs (
    trace_id TEXT PRIMARY KEY, children TEXT NOT NULL
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS drop_dialog_refs AFTER DELETE ON turn_data
BEGIN
    DELETE FROM dialog_refs WHERE trace_id=OLD.trace_id;
END;
"""


def index_children(conn, trace_id, spans):
    if len(spans) <= 1:
        return
    # The root input/output already live in turn_data. An empty array means
    # no other span has a body. A missing row indicates a pre-upgrade turn.
    ids = [
        s["span_id"] for s in reversed(spans[1:])
        if s["input"] is not None or s["output"] is not None
    ]
    conn.execute(
        "INSERT OR REPLACE INTO dialog_refs(trace_id,children) VALUES(?,?)",
        (trace_id, json.dumps(ids, separators=(",", ":"))),
    )


def validate(filters):
    query = filters["q"]
    if not isinstance(query, str) or not query.strip() or len(query) > 128 or "\x00" in query:
        raise ValueError("세션 검색어는 공백을 제외하고 1~128자로 입력하세요.")
    if filters.get("search_in", "all") not in ("all", "content", "id"):
        raise ValueError("세션 검색 범위는 all, content, id 중 선택하세요.")
    return query.strip()


def _strings(value):
    # Structured inputs may contain nested messages or tool arguments. Only
    # string values are conversational text, not JSON keys or wire metadata.
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)
    elif isinstance(value, dict):
        for key, child in value.items():
            if (key == "role" and "content" in value) or key == "message.role":
                continue
            yield from _strings(child)


def _matcher(query):
    pattern = re.compile(re.escape(query), re.IGNORECASE | re.ASCII)

    def match(field, raw):
        try:
            if field == "span":
                span = json.loads(raw)
                fields = {k: span.get(k) for k in ("input", "output")}
                span_id = span.get("span_id")
            else:
                fields = {field: json.loads(raw) if field in ("input", "output") else raw}
                span_id = None
            # Re-apply masking to older data before taking a substring. Never
            # expose original strings in a snippet, even across the cut point.
            for key, value in privacy.attributes(fields, False).items():
                for text in _strings(value):
                    found = pattern.search(text)
                    if not found:
                        continue
                    left, right = max(0, found.start() - 40), found.end() + 48
                    snippet = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
                    return json.dumps({
                        "field": key,
                        "snippet": snippet,
                        "span_id": span_id,
                    }, ensure_ascii=False)
        except (ValueError, TypeError, RecursionError, AttributeError):
            # Malformed legacy records must not break all results.
            return None
        return None

    return match


# json_each + the (trace_id, span_id) primary key limits reads to spans that
# have text. Filter the serialized body in SQLite before decoding any candidate.
# A hit in an arbitrary attribute, event or resource is never sufficient.
_CHILD = """
CASE WHEN t.span_count > 1 THEN (
    SELECT CASE WHEN d.children IS NULL THEN (
        SELECT session_hit('span',s.body) AS hit
        FROM spans s
        WHERE s.trace_id=t.trace_id AND instr(lower(s.body),lower(?)) AND hit IS NOT NULL
        ORDER BY s.span_id LIMIT 1
    ) ELSE (
        SELECT session_hit('span',s.body) AS hit
        FROM json_each(d.children) ref CROSS JOIN spans s
        ON s.trace_id=t.trace_id AND s.span_id=ref.value
        WHERE instr(lower(s.body),lower(?)) AND hit IS NOT NULL LIMIT 1
    ) END
    FROM (SELECT 1) LEFT JOIN dialog_refs d ON d.trace_id=t.trace_id
) END
"""


def search(conn, query, area, observed, group, where, args, page):
    conn.create_function("session_hit", 2, _matcher(query))
    options, parameters = [], []
    if area != "id" and privacy.mode() != "metadata":
        # JSON-encoded literal matching also handles quotes, backslashes and
        # escapes. Neither LIKE wildcards nor user-supplied SQL are involved.
        encoded = json.dumps(query, ensure_ascii=False)[1:-1]
        for key in ("input", "output"):
            options.append(
                f"CASE WHEN t.{key}!='null' AND instr(lower(t.{key}),lower(?)) "
                f"THEN session_hit('{key}', t.{key}) END"
            )
            parameters.append(encoded)
        options.append(_CHILD)
        parameters += [encoded, encoded]
    if area == "content" and not options:
        return []
    if area != "content":
        for key in ("name", "session_id") if area == "all" else ("session_id",):
            options.append(
                f"CASE WHEN instr(lower(t.{key}),lower(?)) THEN session_hit('{key}', t.{key}) END"
            )
            parameters.append(query)

    # Count all turns in each filtered session. Choose its latest matching
    # turn separately, then page session groups rather than matching spans.
    hit = "COALESCE(" + ",".join(options) + ",NULL)"
    rows = conn.execute(
        f"""WITH scoped AS MATERIALIZED (
            SELECT {group}, trace_id, start_ns, start_time, status, span_count,
                   input_tokens, output_tokens, total_tokens, {hit} AS hit
            FROM {observed} t WHERE {where}
        ), matched AS (
            SELECT {group}, trace_id, hit,
                   ROW_NUMBER() OVER (PARTITION BY {group} ORDER BY start_ns DESC,trace_id) AS idx
            FROM scoped WHERE hit IS NOT NULL
        ), page AS (
            SELECT {group}, 1 AS user_count, COUNT(*) AS turn_count, COUNT(hit) AS match_count,
                   SUM(span_count) AS span_count, SUM(status='error') AS error_count,
                   SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                   SUM(total_tokens) AS total_tokens, MAX(start_time) AS last_seen
            FROM scoped GROUP BY {group} HAVING COUNT(hit)>0
            ORDER BY last_seen DESC,{group} LIMIT ? OFFSET ?
        )
        SELECT page.*,matched.trace_id,matched.hit
        FROM page JOIN matched USING({group})
        WHERE matched.idx=1 ORDER BY last_seen DESC,{group}""",
        (*parameters, *args, *page),
    )
    results = []
    for row in rows:
        item = dict(row)
        item["match"] = json.loads(item.pop("hit")) | {"trace_id": item.pop("trace_id")}
        results.append(item)
    return results
