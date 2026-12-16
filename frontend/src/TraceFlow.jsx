import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight, Bot, Boxes, ChevronDown, ChevronRight, CircleAlert, Focus,
  GitFork, Layers, ListTree, LoaderCircle, Search, Sparkles, Wrench, X
} from "lucide-react";
import { CodeValue, date, duration, human, link, number, Status, useData } from "./shared.jsx";
import { elapsed, frame, makeForest, visibleRows } from "./traceModel.mjs";
import "./traceFlow.css";

function spanInfo(span) {
  const a = span.attributes || {};
  return [
    ["노드", a.langgraph_node ?? a["langgraph.node"]],
    ["그래프 단계", a.langgraph_step ?? a["langgraph.step"]],
    ["모델", a["gen_ai.response.model"] ?? a["gen_ai.request.model"] ?? a["llm.model_name"]],
    ["입력 토큰", a["gen_ai.usage.input_tokens"] ?? a["llm.token_count.prompt"]],
    ["출력 토큰", a["gen_ai.usage.output_tokens"] ?? a["llm.token_count.completion"]],
    ["에이전트", a["gen_ai.agent.name"]],
    ["도구", a["gen_ai.tool.name"] ?? a["tool.name"]],
    ["실행 ID", a["runflag.run_id"] ?? a["coding_agent.run_id"]],
  ].filter(([, value]) => typeof value === "number" || (typeof value === "string" && value));
}

function SpanDetails({ s }) {
  return (
    <div className="span-content">
                <dl className="facts">
                  <div>
                    <dt>스팬 ID</dt>
                    <dd>{s.span_id}</dd>
                  </div>
                  <div>
                    <dt>상위 스팬 ID</dt>
                    <dd>{s.parent_span_id || "—"}</dd>
                  </div>
                  <div>
                    <dt>시작 시각</dt>
                    <dd>{date(s.start_time)}</dd>
                  </div>
                  {spanInfo(s).map(([label, value]) => (
                    <div key={label}>
                      <dt>{label}</dt>
                      <dd>{value}</dd>
                    </div>
                  ))}
                </dl>
                {(s.input != null || s.output != null) && (
                  <div className="io-grid">
                    <div>
                      <h3>스팬 입력</h3>
                      <CodeValue value={s.input} />
                    </div>
                    <div>
                      <h3>스팬 출력</h3>
                      <CodeValue value={s.output} />
                    </div>
                  </div>
                )}
                {s.status_message && (
                  <>
                    <h3>상태 메시지</h3>
                    <CodeValue value={s.status_message} />
                  </>
                )}
                {!!s.links?.length && (
                  <>
                    <h3>연결된 스팬</h3>
                    <CodeValue value={s.links} />
                  </>
                )}
                <h3>속성</h3>
                <CodeValue value={s.attributes} />
                {!!s.events?.length && (
                  <>
                    <h3>이벤트</h3>
                    <CodeValue value={s.events} />
                  </>
                )}
              </div>
  );
}

function TraceReader({ id, revision, publish }) {
  const { data, error } = useData("/api/turns/" + encodeURIComponent(id), revision);
  useEffect(() => {
    publish(id, { data, error });
  }, [id, data, error, publish]);
  return null;
}

const symbols = new Map(Object.entries({
  tool: Wrench, retriever: Search, generation: Sparkles, llm: Sparkles,
}));
function describe(kind) {
  return Object.hasOwn(human, kind) ? human[kind] : kind;
}
function Marker({ row }) {
  const Icon = row.isTrace ? GitFork : row.isAgent ? Bot :
    symbols.get(row.item.kind) || Layers;
  return <Icon size={15} className="flow-symbol" aria-hidden="true" />;
}

function barTime(value) {
  return value > 0 && value < 1 ? "<1 ms" : duration(value);
}

function TimeBar({ row, scale, now }) {
  const ms = elapsed(row, now);
  const fraction = (pos) => Math.max(0, Math.min(100, (pos - scale.start) / scale.length * 100));
  const left = fraction(row.start);
  return (
    <span className="flow-track" aria-hidden="true"
      title={"시작 +" + barTime(row.start - scale.start) + " · " + barTime(ms)}>
      <i className={"flow-bar " + row.item.status}
        style={{ left: left + "%", width: Math.max(0, fraction(row.start + (ms ?? 0)) - left) + "%" }} />
      {row.times?.slice(0, 30).map((time, i) => (
        <b key={i} style={{ left: fraction(time) + "%" }} />
      ))}
    </span>
  );
}

function TraceName({ row, turn }) {
  const t = row.item;
  const relation = row.current ? "선택한 턴" : row.id === turn.parent_trace_id
    ? "상위 턴" : t.harness === "autogen" ? "연결된 메시지" : t.is_subagent ? "서브에이전트" : "시작 턴";
  return row.current ? <strong aria-current="true">{t.name || row.id}</strong> : (
    <a href={link("turn/" + row.id)} aria-label={relation + " · " + (t.name || row.id)}
      title={relation + " · " + (t.name || row.id)}>
      <strong>{t.name || row.id}</strong><ArrowUpRight size={13} />
    </a>
  );
}

const step = 150;
const maxExtra = 4;
export function TraceFlow({ turn, revision }) {
  const [remote, setRemote] = useState({});
  const publish = useCallback((id, next) => {
    setRemote((prev) => Object.hasOwn(prev, id) ? { ...prev, [id]: next } : prev);
  }, []);
  const graph = useMemo(() => makeForest(turn, remote), [turn, remote]);
  const [now, tick] = useState(Date.now);
  const [opened, setOpened] = useState("");
  const [focus, setFocus] = useState("");
  const [closed, setClosed] = useState(new Set());
  const [agents, setAgents] = useState(false);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [errors, setErrors] = useState(false);
  const [limit, setLimit] = useState(step);
  const active = Object.keys(remote).filter((id) => graph.nodes.has("trace/" + id));
  useEffect(() => {
    if (!graph.running) return;
    tick(Date.now());
    const timer = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [graph.running]);
  useEffect(() => setLimit(step), [query, kind, errors, agents, focus]);

  const branch = graph.nodes.get(focus);
  const subset = useMemo(() => branch ? graph.rows.slice(branch.position, branch.until) : graph.rows,
    [branch, graph]);
  const kinds = useMemo(() =>
    [...new Set(graph.rows.filter((r) => !r.isTrace).map((r) => r.item.kind))].sort(), [graph]);
  const term = query.trim().toLowerCase();
  const hits = useMemo(() => {
    if (!term && !kind && !errors) return null;
    const matches = new Set();
    for (const r of subset) {
      if (r.isTrace) continue;
      const s = r.item;
      if (kind && kind !== s.kind || errors && s.status !== "error") continue;
      if (!term || s.name.toLowerCase().includes(term) || s.span_id.includes(term) ||
          spanInfo(s).some(([, value]) => String(value).toLowerCase().includes(term))) {
        matches.add(r.key);
      }
    }
    return matches;
  }, [subset, kind, errors, term]);
  const displayed = useMemo(() => visibleRows(subset, closed, agents, hits),
    [subset, closed, agents, hits]);
  const scale = useMemo(() => frame(subset, now), [subset, now]);
  function clear() {
    setQuery(""); setKind(""); setErrors(false);
  }
  function isolate(key) {
    setFocus(key);
    setAgents(false);
    clear();
    setClosed(new Set());
    setOpened("");
  }
  function toggle(row) {
    setClosed((prev) => {
      const next = new Set(prev);
      if (!next.delete(row.key)) next.add(row.key);
      return next;
    });
  }
  function toggleRemote(row) {
    setRemote((prev) => {
      const next = { ...prev };
      if (Object.hasOwn(prev, row.id)) delete next[row.id];
      else next[row.id] = {};
      return next;
    });
    if (closed.has(row.key)) toggle(row);
    setAgents(false);
  }

  const calls = graph.rows.filter((r) => r.delegated).length;
  const errorCount = graph.rows.reduce((n, r) => n + (!r.parentRow ? r.errors : 0), 0);
  return (
    <section className="board trace-flow" aria-label="에이전트 실행 흐름">
      {active.map((id) => <TraceReader key={id} id={id} revision={revision} publish={publish} />)}
      <header className="section-head">
        <div>
          <h2><ListTree size={18} /> 실행 흐름</h2>
          <span className="flow-summary">
            트레이스 {number(graph.traces)}{turn.family_truncated ? "+" : ""}
            {" · "}열린 스팬 중 하위 에이전트 호출 {number(calls)}
            {errorCount > 0 && <span><CircleAlert size={13} />오류 스팬 {number(errorCount)}</span>}
          </span>
        </div>
        <div className="flow-switch">
          <button aria-pressed={!agents} onClick={() => setAgents(false)}><Boxes size={14}/>전체 스팬</button>
          <button aria-pressed={agents} onClick={() => { clear(); setAgents(true); setClosed(new Set()); }}>
            <Bot size={15}/>에이전트만
          </button>
        </div>
      </header>
      {!agents && (
        <div className="filter-bar span-filter">
          <input type="search" aria-label="스팬 검색" placeholder="스팬, 노드, 모델 또는 ID 검색"
            value={query} onChange={(e) => setQuery(e.target.value)} />
          <select aria-label="스팬 유형" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">모든 유형</option>
            {kinds.map((k) => <option key={k} value={k}>{describe(k)}</option>)}
          </select>
          <label><input type="checkbox" checked={errors} onChange={(e) => setErrors(e.target.checked)} /> 오류만 보기</label>
          {hits && <>
            <span className="muted" role="status">{number(hits.size)}개 일치</span>
            <button className="link" onClick={clear}>필터 지우기</button>
          </>}
          {closed.size > 0 && !hits && <button className="link" onClick={() => setClosed(new Set())}>모두 펼치기</button>}
        </div>
      )}
      {(branch || turn.family_cycle || turn.family_truncated || (turn.is_subagent && !turn.parent_trace_id)) ? (
        <div className="flow-note">
          {branch && <button onClick={() => isolate("")}><X size={14} /> 전체로 돌아가기 · {branch.item.name}</button>}
          {!!turn.family_cycle && <span>순환된 상위 연결을 한 곳에서 끊어 표시합니다.</span>}
          {!!turn.family_truncated && <span>연결된 트레이스 중 일부만 표시합니다.</span>}
          {!!turn.is_subagent && !turn.parent_trace_id && <span>상위 턴 미확인</span>}
        </div>
      ) : null}
      {hits && !hits.size && <div className="loading">조건에 맞는 스팬이 없습니다.</div>}
      <div className="flow-rows">
        <div className="flow-grid flow-axis">
          <span>호출 순서</span><span className="flow-type">유형</span><span>상태</span>
          <span className="flow-ticks">
            {[0, .25, .5, .75, 1].map((k) => <span key={k}>{barTime(scale.length * k)}</span>)}
          </span>
          <span>소요 시간</span><span />
        </div>
        {displayed.slice(0, limit).map((row) => {
          const { item: s, key, id, isTrace } = row;
          const relative = isTrace && !row.current;
          const resource = relative && remote[id];
          const expanded = !closed.has(key);
          const hasChildren = agents ? row.hasAgents : row.until > row.position + 1;
          const depth = agents ? row.agentDepth - (branch?.agentDepth || 0) : row.depth - (branch?.depth || 0);
          const disabled = !resource && active.length >= maxExtra;
          const label = isTrace
            ? s.is_mirror ? "상위 합산" : row.current ? "현재 턴" : s.harness === "autogen" ? "메시지" : s.is_subagent ? "하위 턴" : "상위 턴"
            : row.delegated ? "에이전트 호출" : describe(s.kind);
          const type = isTrace ? "trace" : row.isAgent ? "agent" : s.kind;
          const subName = row.delegated ? s.name.replace(/^subagent:\s*/i, "") : s.name;
          return (
            <div key={key} className={"flow-item" + (isTrace ? " is-trace" : "") +
              (opened === key ? " is-open" : "") + (hits?.has(key) ? " is-match" : "")}
              data-kind={type} data-depth={depth}>
              <div className="flow-grid flow-row">
                <div className="flow-name" style={{ "--level": Math.min(8, depth) }}>
                  {depth > 0 && <i className="flow-lines" aria-hidden="true" />}
                  {hasChildren && !hits ? (
                    <button className="flow-fold" aria-expanded={expanded} onClick={() => toggle(row)}
                      aria-label={(expanded ? "가지 접기 · " : "가지 펼치기 · ") + s.name}>
                      {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    </button>
                  ) : <span className="flow-gap" />}
                  <Marker row={row} />
                  {isTrace ? <TraceName row={row} turn={turn} /> :
                    <button className="flow-detail" title={s.name}
                      aria-expanded={opened === key} onClick={() => setOpened(opened === key ? "" : key)}>
                      <strong>{subName}</strong>
                    </button>}
                  {row.missing && <span title="상위 스팬 미수신" className="flow-orphan">상위 미확인</span>}
                  {relative && <button className="flow-load"
                    aria-label={(resource ? "스팬 닫기 · " : "스팬 불러오기 · ") + s.name}
                    aria-expanded={!!resource} disabled={disabled}
                    title={disabled ? "다른 트레이스 하나를 먼저 닫으세요" : number(s.span_count) + "개 스팬"}
                    onClick={() => toggleRemote(row)}>
                    {resource && !resource.data && !resource.error ? <LoaderCircle size={13} /> : null}
                    {resource ? "닫기" : "+ " + number(s.span_count) + " 스팬"}
                  </button>}
                  {!expanded && !hits && row.errors > 0 && (
                    <span className="flow-error" aria-label={"하위 오류 " + row.errors}><CircleAlert size={13}/>{row.errors}</span>
                  )}
                </div>
                <span className="flow-type" title={label}>{label}</span>
                <Status value={s.status} />
                <TimeBar row={row} scale={scale} now={now} />
                <span className="flow-time mono">{barTime(elapsed(row, now))}</span>
                <span className="flow-zoom">
                  {hasChildren && <button aria-label={(branch === row ? "확대 해제 · " : "가지 확대 · ") + s.name}
                    title={branch === row ? "확대 해제" : "이 가지의 시간축 확대"}
                    aria-pressed={branch === row} onClick={() => isolate(branch === row ? "" : key)}>
                    <Focus size={15} />
                  </button>}
                </span>
              </div>
              {resource?.error && <div role="alert" className="flow-note">{resource.error} · 닫고 다시 불러오세요.</div>}
              {opened === key && <SpanDetails s={s} />}
            </div>
          );
        })}
        {displayed.length > limit && (
          <button className="flow-more" onClick={() => setLimit((n) => n + step)}>
            다음 {number(Math.min(step, displayed.length - limit))}개 표시 · 남은 행 {number(displayed.length - limit)}
          </button>
        )}
      </div>
      <footer className="flow-foot">
        <span>표시 범위 {duration(scale.length)} · 불러온 스팬 {number(graph.rows.length - graph.traces)}개</span>
        {graph.traces > 1 && <span>{active.length >= maxExtra
          ? "다른 트레이스를 열려면 먼저 하나를 닫으세요."
          : "다른 턴은 + 스팬으로 열 수 있습니다. 검색은 불러온 스팬에 적용됩니다."}</span>}
      </footer>
    </section>
  );
}
