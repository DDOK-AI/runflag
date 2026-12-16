import React from "react";
import { Stethoscope } from "lucide-react";
import { date, duration, link, Notice, number, useData } from "./shared.jsx";
import "./insights.css";

const signalOrder = ["abort", "error", "repeat", "retry", "compact", "missing"];

function short(value) {
  if (value >= 1e6) return (value / 1e6).toFixed(1) + "M";
  if (value >= 1e3) return Math.round(value / 1e3) + "K";
  return String(value);
}

// 세션 전체의 문맥(프롬프트 토큰) 크기. 압축이 있었던 턴은 세로선으로 표시한다.
function ContextChart({ points, turns }) {
  if (points.length < 2) return <p className="muted">모델 호출 토큰이 기록되지 않아 문맥 추이를 그릴 수 없습니다.</p>;
  const width = 720, height = 160, pad = 4;
  const times = points.map((p) => Date.parse(p.time));
  const first = times[0], span = Math.max(1, times[times.length - 1] - first);
  const peak = Math.max(...points.map((p) => p.tokens));
  const x = (t) => pad + ((t - first) / span) * (width - 2 * pad);
  const y = (v) => height - pad - (v / peak) * (height - 2 * pad);
  const line = points.map((p, i) => (i ? "L" : "M") + x(times[i]).toFixed(1) + " " + y(p.tokens).toFixed(1)).join(" ");
  const compacted = turns.filter((t) => t.signals.some((s) => s.type === "compact"));
  return (
    <figure className="si-chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" preserveAspectRatio="none"
        aria-label={`문맥 크기 최대 ${number(peak)} 토큰, 문맥 압축 ${compacted.length}회`}>
        <line x1={pad} x2={width - pad} y1={y(peak)} y2={y(peak)} className="si-grid" />
        <line x1={pad} x2={width - pad} y1={y(peak / 2)} y2={y(peak / 2)} className="si-grid" />
        {compacted.map((t) => {
          const at = x(Date.parse(t.start_time));
          return <line key={t.trace_id} x1={at} x2={at} y1={pad} y2={height - pad} className="si-compact" />;
        })}
        <path d={line} className="si-line" vectorEffect="non-scaling-stroke" />
      </svg>
      <figcaption>
        <span>{date(points[0].time)}</span>
        <span>최대 {short(peak)} 토큰{compacted.length ? ` · 세로선은 문맥 압축(${compacted.length}회)` : ""}</span>
        <span>{date(points[points.length - 1].time)}</span>
      </figcaption>
    </figure>
  );
}

// 턴 하나를 막대 하나로: 높이는 소요 시간, 색은 결과, 점은 이상 신호.
function TurnStrip({ turns }) {
  const roots = turns.filter((t) => !t.subagent);
  if (!roots.length) return null;
  const longest = Math.max(1, ...roots.map((t) => t.duration_ms || 0));
  return (
    <div className="si-strip" role="list" aria-label="턴별 소요 시간과 이상 신호">
      {roots.map((t) => (
        <a key={t.trace_id} role="listitem" href={link("turn/" + encodeURIComponent(t.trace_id))}
          className={"si-turn si-" + (t.status || "ok") + (t.signals.length ? " si-flag" : "")}
          title={`${date(t.start_time)} · ${duration(t.duration_ms)} · 도구 ${t.tools}회` +
            (t.tool_errors ? ` (실패 ${t.tool_errors})` : "") +
            (t.signals.length ? " · " + t.signals.map((s) => s.label).join(", ") : "")}>
          <i style={{ height: Math.max(4, ((t.duration_ms || 0) / longest) * 100) + "%" }} />
        </a>
      ))}
    </div>
  );
}

function Signals({ signals, turns }) {
  if (!signals.length) return <p className="muted">반복 호출, 실패 후 재시도, 문맥 압축, 중단이 없었습니다.</p>;
  const index = Object.fromEntries(turns.map((t, i) => [t.trace_id, i + 1]));
  const sorted = [...signals].sort(
    (a, b) => signalOrder.indexOf(a.type) - signalOrder.indexOf(b.type) || (b.count || 0) - (a.count || 0),
  );
  return (
    <ul className="si-signals">
      {sorted.slice(0, 40).map((s, i) => (
        <li key={i} className={"si-sig si-sig-" + s.type}>
          <b>{s.label}</b>
          <span>{s.tool ? `${s.tool} ${s.count}회` : `${s.count}회`}</span>
          <a href={link("turn/" + encodeURIComponent(s.trace_id))}>{index[s.trace_id] ? index[s.trace_id] + "번째 턴" : "하위 에이전트"}</a>
        </li>
      ))}
      {sorted.length > 40 && <li className="muted">외 {sorted.length - 40}건</li>}
    </ul>
  );
}

function Tools({ tools }) {
  if (!tools.length) return <p className="muted">도구 호출이 없습니다.</p>;
  return (
    <table className="records si-tools">
      <thead>
        <tr><th scope="col">도구</th><th scope="col">호출</th><th scope="col">실패</th><th scope="col">실패율</th><th scope="col">누적 시간</th></tr>
      </thead>
      <tbody>
        {tools.slice(0, 15).map((t) => (
          <tr key={t.name}>
            <td className="mono">{t.name}</td>
            <td>{number(t.count)}</td>
            <td className={t.errors ? "si-bad" : ""}>{number(t.errors)}</td>
            <td>{t.count ? ((t.errors / t.count) * 100).toFixed(1) + "%" : "—"}</td>
            <td>{duration(t.total_ms)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function SessionInsights({ session, revision }) {
  const { data, error } = useData("/api/insights?session_id=" + encodeURIComponent(session), revision);
  return (
    <section className="board si">
      <div className="section-head">
        <h2><Stethoscope size={17} /> 세션 진단</h2>
        {data && <span className="muted">
          턴 {number(data.totals.turns)}개{data.totals.subagent_turns ? ` · 하위 에이전트 ${number(data.totals.subagent_turns)}개` : ""}
          {" · "}모델 호출 {number(data.totals.models)}회 · 도구 {number(data.totals.tools)}회
          {data.totals.tool_errors ? ` (실패 ${number(data.totals.tool_errors)})` : ""}
        </span>}
      </div>
      <Notice error={error} />
      {!data && !error && <div className="loading" role="status">세션을 분석하는 중…</div>}
      {data && <div className="si-body">
        {data.truncated && <p className="muted">턴이 많아 앞쪽 400개만 분석했습니다.</p>}
        <div className="si-main">
          <h3>문맥 크기</h3>
          <ContextChart points={data.context} turns={data.turns} />
          <h3>턴 흐름 <small className="muted">막대 높이는 소요 시간, 붉은 막대는 실패, 점은 이상 신호</small></h3>
          <TurnStrip turns={data.turns} />
          <h3>도구</h3>
          <Tools tools={data.tools} />
        </div>
        <aside className="si-side">
          <h3>이상 신호 {data.signals.length ? <span className="si-count">{data.signals.length}</span> : null}</h3>
          <Signals signals={data.signals} turns={data.turns.filter((t) => !t.subagent)} />
        </aside>
      </div>}
    </section>
  );
}
