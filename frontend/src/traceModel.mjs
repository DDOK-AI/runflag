// Trace IDs and span IDs have different scopes. Never join spans by name or by
// a span ID obtained from a different trace, even for mirrors.
export const traceKey = (id) => "trace/" + id;
export const spanKey = (id, span) => id + "/" + span;
const millis = (item) => Number.isFinite(item.start_ns)
  ? item.start_ns / 1e6 : Date.parse(item.start_time);
const agentCall = (s, parent, harness) =>
  s.kind === "agent" || s.kind === "subagent" ||
  (parent && /^subagent:\s/i.test(s.name)) ||
  (harness === "deepagents" && parent?.kind === "tool" && s.kind === "chain" &&
    (parent.attributes?.["gen_ai.tool.name"] || parent.name) === "task");

export function makeForest(turn, loaded = {}) {
  const nodes = new Map();
  const traces = new Map((turn.family || turn.children || []).map((item) => [item.trace_id, item]));
  traces.set(turn.trace_id, turn);
  let running = false;
  for (const [id, meta] of traces) {
    const current = id === turn.trace_id;
    const detail = current ? turn : loaded[id]?.data;
    const trace = traceKey(id);
    const info = detail?.trace_id === id ? detail : null;
    const spans = info?.spans || [];
    const row = {
      key: trace, id, current, isTrace: true, isAgent: true, item: meta,
      start: millis(meta), parent: meta.parent_trace_id ? traceKey(meta.parent_trace_id) : null,
      children: [], loaded: !!info,
    };
    nodes.set(trace, row);
    const index = new Map(spans.map((s) => [s.span_id, s]));
    for (const s of spans) {
      const key = spanKey(id, s.span_id);
      const parent = index.get(s.parent_span_id);
      const item = meta.status === "stale" && s.status === "running"
        ? { ...s, status: "stale", duration_ms: null } : s;
      const agent = !!agentCall(item, parent, meta.harness);
      const times = (s.events || []).map((e) => Date.parse(e.time)).filter(Number.isFinite);
      nodes.set(key, {
        key, id, parent: parent ? spanKey(id, parent.span_id) : trace,
        start: millis(item), item, isAgent: agent, children: [],
        delegated: !!parent && agent, missing: !!s.parent_span_id && !parent, times,
      });
    }
  }
  const roots = [];
  for (const row of nodes.values()) {
    if (row.item.status === "running") running = true;
    if (!Number.isFinite(row.start)) row.start = 0;
    const parent = nodes.get(row.parent);
    if (parent) parent.children.push(row);
    else roots.push(row);
  }
  const earlier = (a, b) => a.start - b.start || Number(b.isTrace || false) - Number(a.isTrace || false)
    || a.key.localeCompare(b.key);
  for (const r of nodes.values()) if (r.children.length > 1) r.children.sort(earlier);
  const rows = [], seen = new Set();
  // Iterative pre-order traversal also recovers disconnected components and loops.
  function walk(root) {
    const pending = [[root, null]];
    while (pending.length) {
      const [row, parent] = pending.pop();
      if (seen.has(row.key)) continue;
      seen.add(row.key);
      row.parentRow = parent;
      row.depth = parent ? parent.depth + 1 : 0;
      row.agentAncestor = parent?.isAgent ? parent : parent?.agentAncestor;
      row.agentDepth = row.agentAncestor ? row.agentAncestor.agentDepth + 1 : 0;
      if (row.isAgent && row.agentAncestor) row.agentAncestor.hasAgents = true;
      row.position = rows.length;
      rows.push(row);
      for (let i = row.children.length - 1; i >= 0; i--) pending.push([row.children[i], row]);
    }
  }
  roots.sort(earlier).forEach(walk);
  for (const row of nodes.values()) if (!seen.has(row.key)) walk(row);
  for (let i = rows.length - 1; i >= 0; i--) {
    const r = rows[i];
    r.errors = r.isTrace && !r.loaded ? r.item.error_spans || 0 : Number(!r.isTrace && r.item.status === "error");
    r.until = i + 1;
    for (const child of r.children) {
      if (child.parentRow !== r) continue;
      r.until = Math.max(r.until, child.until);
      r.errors += child.errors;
    }
  }
  return { rows, nodes, running, traces: traces.size };
}

export function elapsed(row, now) {
  if (row.item.status === "stale") return null;
  if (row.item.status === "running") return Math.max(0, now - row.start);
  return row.item.duration_ms;
}

export function frame(rows, now) {
  let start = Infinity, end = 0;
  for (const row of rows) {
    start = Math.min(start, row.start);
    end = Math.max(end, row.start + (elapsed(row, now) || 0));
    if (row.times) for (const time of row.times) end = Math.max(end, time);
  }
  if (!rows.length) start = 0;
  return { start, length: Math.max(1, end - start) };
}

export function visibleRows(rows, collapsed, agents, matches) {
  const shown = [];
  const path = new Set();
  if (matches) {
    for (let i = rows.length - 1; i >= 0; i--) {
      const r = rows[i];
      if (matches.has(r.key) || path.has(r.key)) {
        path.add(r.key);
        if (r.parentRow) path.add(r.parentRow.key);
      }
    }
  }
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (agents && !r.isAgent) continue;
    if (matches && !path.has(r.key) && !r.isTrace) continue;
    shown.push(r);
    if (!matches && collapsed.has(r.key)) i = r.until - rows[0].position - 1;
  }
  return shown;
}
