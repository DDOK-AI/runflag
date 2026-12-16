import React, { useCallback, useEffect, useState } from "react";
import { ArrowUpRight, ChevronRight, Radio, Waves } from "lucide-react";
import { date, duration, frameworks, link, number, Notice, request, useData } from "./shared.jsx";

function relativeTime(value, now) {
  if (!value) return "미확인";
  const seconds = Math.max(0, Math.floor((now - Date.parse(value)) / 1000));
  if (seconds < 5) return "방금";
  if (seconds < 60) return seconds + "초 전";
  if (seconds < 3600) return Math.floor(seconds / 60) + "분 전";
  if (seconds < 86400) return Math.floor(seconds / 3600) + "시간 전";
  return Math.floor(seconds / 86400) + "일 전";
}

function ActiveList({ state, revision, filters }) {
  const [now, tick] = useState(Date.now);
  const [expanded, setExpanded] = useState(false);
  const [stale, setStale] = useState(false);
  const context = Object.fromEntries(
    Object.entries(filters).filter(([name]) =>
      ["source", "source_verified", "harness", "session_id", "user_id"].includes(name),
    ),
  );
  const stats = useData("/api/activity?" + new URLSearchParams(context), revision);
  const status = stale ? "stale" : "running";
  const result = useData(
    "/api/active?" + new URLSearchParams({ ...context, status, limit: "50" }),
    revision,
  );
  const rows = result.data;
  const meta = stats.data;
  const connected = state === "connected";
  const running = !!rows?.length && connected;
  useEffect(() => {
    tick(Date.now());
    if (!running) return;
    const timer = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  const seconds = meta?.stale_after_seconds || 300;
  const threshold = seconds % 60 ? seconds + "초" : seconds / 60 + "분";
  const total = stale ? meta?.stale_count : meta?.active_count;
  return (
    <div className="agents">
      <div className="signal-header">
        <h2>
          <Radio size={17} />
          실시간 실행
        </h2>
        <div className="activity-tabs" aria-label="실행 수신 상태">
          {[false, true].map((late) => (
            <button
              key={String(late)}
              aria-pressed={late === stale}
              onClick={() => {
                setStale(late);
                setExpanded(false);
              }}
            >
              {late ? "수신 지연" : "진행 중"}{" "}
              {meta ? number(late ? meta.stale_count : meta.active_count) : "…"}
            </button>
          ))}
        </div>
      </div>
      <div className="activity-note">
        <span>
          {state !== "connected"
            ? "실시간 갱신이 중지된 상태입니다."
            : stale
              ? threshold + " 이상 새 이벤트가 없어 현재 상태를 알 수 없습니다."
              : meta &&
                "최근 " +
                  threshold +
                  " · 사용자 " +
                  number(meta.active_users) +
                  "명 · 수집원 " +
                  number(meta.active_sources) +
                  "개"}
        </span>
        {rows?.length > 3 && (
          <button className="text-btn" onClick={() => setExpanded(!expanded)}>
            {expanded ? "접기" : "더 보기"}
          </button>
        )}
      </div>
      <Notice error={stats.error || result.error} />
      {!rows ? (
        <div className="loading">실행 상태 확인 중…</div>
      ) : !rows.length ? (
        <div className="quiet">
          <div className="quiet-wave">
            <Waves size={24} />
          </div>
          <div>
            <strong>{stale ? "수신이 지연된 턴이 없습니다" : "실행 대기 중"}</strong>
            {!stale && <p>새 실행 이벤트를 수신하면 여기에 표시됩니다.</p>}
          </div>
          {!stale && (
            <a href={link("connect")} className="iconlink" aria-label="에이전트 연결하기">
              <ArrowUpRight />
            </a>
          )}
        </div>
      ) : (
        <div className="agent-stream">
          {rows.slice(0, expanded ? rows.length : 3).map((row) => {
            const event =
              typeof row.last_event === "string" ? row.last_event : row.last_event?.name;
            const span = typeof row.last_span === "string" ? row.last_span : row.last_span?.name;
            const environment = Object.hasOwn(frameworks, row.harness)
              ? frameworks[row.harness]
              : row.harness;
            const source = row.source === "unknown" || !row.source ? "출처 미확인" : row.source;
            const details = [
              environment !== row.name && environment,
              span !== row.name && span,
              event,
            ]
              .filter(Boolean)
              .join(" / ");
            const identity = [row.user_id, source].join(" · ");
            return (
              <a
                href={link("turn/" + row.trace_id)}
                key={row.trace_id}
                className={"agent-row" + (stale ? " stale" : "")}
              >
                <i className={running && !stale ? "pulsing" : ""} />
                <div>
                  <strong title={row.name}>{row.name}</strong>
                  <small title={identity}>{identity}</small>
                  {details && <small title={details}>{details}</small>}
                </div>
                <time title={"마지막 수신 " + date(row.updated_at)}>
                  {!stale && duration(Math.max(0, now - Date.parse(row.start_time)))}
                  <small>수신 {relativeTime(row.updated_at, now)}</small>
                </time>
                <ChevronRight size={15} />
              </a>
            );
          })}
          {expanded && total > rows.length && (
            <a className="link" href={link("turns", { ...context, status })}>
              전체 {number(total)}턴 보기
            </a>
          )}
        </div>
      )}
    </div>
  );
}

function DayChart({ data }) {
  const [point, select] = useState(null);
  const timeline = data?.timeline || [];
  const maximum = Math.max(1, ...timeline.map((r) => r.turn_count));
  const turnCount = timeline.reduce((sum, r) => sum + r.turn_count, 0);
  const errors = timeline.reduce((sum, r) => sum + r.error_count, 0);
  const tokens = timeline.reduce((sum, r) => sum + r.total_tokens, 0);
  const selected = timeline[point];
  return (
    <div className="day-chart">
      <div className="signal-header">
        <h2>최근 24시간</h2>
        <div className="legend">
          <span>전체 턴</span>
          <span>오류</span>
        </div>
        <a className="iconlink" href={link("analytics", { days: 1 })} aria-label="24시간 사용 분석">
          <ArrowUpRight />
        </a>
      </div>
      <div className="day-content">
        <div className="day-value">
          <strong>
            {data ? number(turnCount) : "—"}
            <small>턴</small>
          </strong>
          <span>{number(errors)}개 오류</span>
          <span>{number(tokens)} 토큰</span>
        </div>
        <div className="day-plot">
          <div className="hours" onMouseLeave={() => select(null)}>
            {timeline.map((r, i) => {
              const info =
                date(r.start_time) +
                "부터 " +
                number(r.turn_count) +
                "턴 · 오류 " +
                number(r.error_count) +
                "개";
              return (
                <button
                  key={i}
                  className={"hour" + (i === point ? " selected" : "")}
                  aria-label={info}
                  onMouseEnter={() => select(i)}
                  onFocus={() => select(i)}
                  onBlur={() => select(null)}
                  onClick={() => select(i)}
                >
                  <span style={{ height: (100 * r.turn_count) / maximum + "%" }}>
                    <i
                      style={{
                        height: (r.turn_count ? (100 * r.error_count) / r.turn_count : 0) + "%",
                      }}
                    />
                  </span>
                </button>
              );
            })}
          </div>
          <div className="day-axis">
            {selected ? (
              <span>
                {date(selected.start_time).slice(-8, -3)} 시작 · {number(selected.turn_count)}턴 ·
                오류 {number(selected.error_count)}개
              </span>
            ) : (
              <>
                <span>24시간 전</span>
                <span>12시간 전</span>
                <span>지금</span>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function LiveOverview({ revision, state, filters }) {
  const today = useData("/api/analytics?days=1", revision);
  return (
    <>
      <Notice error={today.error} />
      <section className="signal" aria-label="실시간 실행 현황">
        <ActiveList revision={revision} state={state} filters={filters} />
        <DayChart data={today.data} />
      </section>
    </>
  );
}
