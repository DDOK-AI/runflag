import React from "react";
import "./sessionSearch.css";
import { LiveOverview } from "./Live.jsx";

import {
  Asterisk,
  Bot,
  Boxes as Stacks,
  Code2,
  Command,
  Orbit,
  Pi,
  Terminal,
  Boxes,
  ChevronRight,
  CircleUserRound,
  GitBranch,
  ListTree,
  ListChecks,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  date,
  Elapsed,
  Empty,
  frameworks,
  human,
  link,
  number,
  pageSize,
  Pager,
  Status,
} from "./shared.jsx";

const Batches = React.lazy(() => import("./Batches.jsx"));
const SessionInsights = React.lazy(() =>
  import("./Insights.jsx").then((m) => ({ default: m.SessionInsights })),
);
const levels = [
  ["turns", "턴", ListTree],
  ["sessions", "세션", Boxes],
  ["batches", "배치", ListChecks],
  ["users", "사용자", CircleUserRound],
];
export const harnessNames = {
  "claude-code": "Claude Code",
  codex: "Codex",
  opencode: "OpenCode",
  "oh-my-pi": "OMP",
  pi: "Pi",
  antigravity: "Antigravity",
  copilot: "Copilot",
  ...frameworks,
  python: "Python",
  typescript: "TypeScript",
};
export const titles = Object.fromEntries(levels.map(([key, label]) => [key, label]));
function LevelTabs({ view, filters }) {
  const context = Object.fromEntries(
    Object.entries(filters).filter(([k]) =>
      ["user_id", "session_id", "harness", "days", "source", "source_verified", "data_class"].includes(k),
    ),
  );
  return (
    <nav className="level-tabs" aria-label="집계 수준">
      {levels.map(([key, title, Icon]) => (
        <a
          href={key === "batches" ? link(key) : link(key, {
            ...context,
            session_id: key === "turns" ? context.session_id : null,
            user_id: key === "users" ? null : context.user_id,
          })}
          aria-current={view === key ? "page" : undefined}
          key={key}
        >
          <Icon size={16} />
          {title}
        </a>
      ))}
    </nav>
  );
}

function Harness({ name }) {
  const icons = {
    "claude-code": Asterisk,
    codex: Command,
    antigravity: Orbit,
    pi: Pi,
    "oh-my-pi": Stacks,
    python: Terminal,
    typescript: Code2,
    opencode: Terminal,
    langchain: Stacks,
    langgraph: GitBranch,
    deepagents: Bot,
    llamaindex: Search,
    opentelemetry: ListTree,
  };
  const Icon = Object.hasOwn(icons, name) ? icons[name] : Bot;
  return (
    <span className="harness" data-harness={name}>
      <Icon size={15} />
      {Object.hasOwn(harnessNames, name) ? harnessNames[name] : name || "미확인"}
    </span>
  );
}

function FilterBar({ view, filters }) {
  const session = view === "sessions";
  const searchField = React.useRef(null);
  const apply = (data) => {
    const pending = session ? { q: searchField.current.value.trim() } : {};
    location.hash = link(view, { ...filters, ...pending, ...data, offset: 0 });
  };
  return (
    <form
      className="filter-bar"
      key={view + JSON.stringify(filters)}
      onSubmit={(event) => {
        event.preventDefault();
        apply({ q: new FormData(event.currentTarget).get("q").trim() });
      }}
    >
      <div className="search">
        <Search size={16} />
        <input
          ref={searchField}
          name="q"
          aria-label={titles[view] + " 검색"}
          defaultValue={filters.q || ""}
          maxLength={session ? 128 : undefined}
          placeholder={session
            ? (filters.search_in === "id" ? "세션 ID 검색" : filters.search_in === "content" ? "대화 내용 검색" : "대화 내용, 턴 이름 또는 세션 ID")
            : view === "turns" ? "턴 이름 또는 ID 검색" : titles[view] + " 검색"}
        />
        <button className="btn" type="submit">
          검색
        </button>
      </div>
      {session && <>
        <select aria-label="세션 검색 범위" value={filters.search_in || "all"}
          onChange={e => apply({search_in: e.target.value})}>
          <option value="all">대화·턴 이름·ID</option>
          <option value="content">대화만</option>
          <option value="id">세션 ID만</option>
        </select>
        <select aria-label="세션 검색 기간" value={filters.days || "0"}
          onChange={e => apply({days: e.target.value === "0" ? null : e.target.value})}>
          <option value="0">전체 기간</option>
          <option value="1">최근 24시간</option>
          <option value="7">최근 7일</option>
          <option value="30">최근 30일</option>
        </select>
      </>}
      <select
        aria-label="하네스"
        value={filters.harness || ""}
        onChange={(e) => apply({ harness: e.target.value })}
      >
        <option value="">모든 실행 환경</option>
        {filters.harness && !Object.hasOwn(harnessNames, filters.harness) &&
          <option value={filters.harness}>{filters.harness}</option>}
        {Object.entries(harnessNames).map(([key, label]) => (
          <option key={key} value={key}>
            {label}
          </option>
        ))}
      </select>
      {view === "turns" && (
        <label className="select-wrap">
          <SlidersHorizontal size={15} />
          <select
            aria-label="실행 상태"
            value={filters.status || ""}
            onChange={(e) => apply({ status: e.target.value })}
          >
            <option value="">모든 상태</option>
            {["ok", "error", "running", "stale"].map((s) => (
              <option key={s} value={s}>
                {human[s]}
              </option>
            ))}
          </select>
        </label>
      )}
      {!session && filters.days != null && (
        <a
          className="btn"
          aria-label="기간 필터 해제"
          href={link(view, { ...filters, days: null, offset: 0 })}
        >
          {{ 1: "최근 24시간", 7: "최근 7일", 30: "최근 30일", 0: "전체 기간" }[filters.days]}{" "}
          <X size={14} />
        </a>
      )}
      {filters.source && (
        <a
          className="btn"
          aria-label="수집원 필터 해제"
          href={link(view, { ...filters, source: null, source_verified: null, offset: 0 })}
        >
          <span className="short-source">{filters.source}</span>
          <X size={14} />
        </a>
      )}
      {(filters.q || filters.status || filters.harness || filters.source || filters.data_class ||
        (session && (filters.days || filters.search_in))) && (
        <a
          className="link"
          href={link(view, { session_id: filters.session_id, user_id: filters.user_id })}
        >
          필터 초기화
        </a>
      )}
    </form>
  );
}

function TurnRows({ rows }) {
  return (
    <table className="records">
      <thead>
        <tr>
          {[
            "턴 / 트레이스 ID",
            "사용자 / 수집원",
            "하네스",
            "상태",
            "소요 시간",
            "토큰",
            "시작 시각",
            "",
          ].map((h, i) => (
            <th scope="col" key={i}>
              {h}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((t) => (
          <tr key={t.trace_id}>
            <td>
              <a href={link("turn/" + encodeURIComponent(t.trace_id))} className="row-title">
                {t.name || "이름 없는 턴"}
              </a>
              <small className="mono trace-id" title={t.trace_id}>
                {t.trace_id.slice(0, 12)}…{t.trace_id.slice(-6)}
              </small>

              {!!t.is_subagent && (
                <div className="child-mark">
                  <GitBranch size={12} />
                  서브에이전트
                  {t.parent_trace_id ? (
                    <a href={link("turn/" + t.parent_trace_id)}>상위 턴 ↗</a>
                  ) : (
                    <span>상위 턴 미확인</span>
                  )}
                </div>
              )}
            </td>
            <td>
              <a
                className="record-user"
                title={t.user_id}
                href={link("sessions", { user_id: t.user_id })}
              >
                {t.user_id}
              </a>
              <small className="trace-id short-source" title={t.source}>
                {t.source && t.source !== "unknown" ? t.source : "출처 미확인"}
              </small>
            </td>
            <td>
              <Harness name={t.harness} />
            </td>
            <td>
              <Status value={t.status} />
              {t.status === "stale" && (
                <small className="trace-id">마지막 수신 {date(t.updated_at)}</small>
              )}
            </td>
            <td className="mono">{t.status === "stale" ? "—" : <Elapsed item={t} />}</td>
            <td className={t.is_mirror ? "muted" : "mono"}>
              {t.is_mirror ? "상위에 합산" : number(t.total_tokens)}
            </td>
            <td className="mono">{date(t.start_time)}</td>
            <td>
              <a
                className="iconlink"
                href={link("turn/" + t.trace_id)}
                aria-label={"턴 상세 " + t.trace_id}
              >
                <ChevronRight />
              </a>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
function SessionHit({hit, count, query}) {
  const label = {input:"입력", output:"출력", name:"턴 이름", session_id:"세션 ID"}[hit.field];
  const term = query.trim();
  const index = hit.snippet.toLowerCase().indexOf(term.toLowerCase());
  return <a className="session-hit" href={link("turn/" + hit.trace_id)}>
    <span>{number(count)}개 턴 일치 · 최근 {hit.span_id ? "하위 스팬 " : ""}{label} <ChevronRight size={13}/></span>
    {index < 0 ? hit.snippet : <>
      {hit.snippet.slice(0,index)}
      <mark>{hit.snippet.slice(index,index+term.length)}</mark>
      {hit.snippet.slice(index+term.length)}
    </>}
  </a>;
}

function GroupRows({ view, rows, filters }) {
  const session = view === "sessions";
  return (
    <table className="records">
      <thead>
        <tr>
          {[
            session ? "세션 ID" : "사용자 ID",
            session ? "사용자" : "세션",
            "턴",
            "오류",
            "스팬",
            "토큰",
            "최근 활동",
            "",
          ].map((h, i) => (
            <th key={i}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => {
          const key = session ? "session_id" : "user_id";
          const id = r[key] ?? r.id;
          const target = link(session ? "turns" : "sessions", {
            user_id: session ? r.user_id : filters.user_id,
            source: session ? r.source : filters.source,
            source_verified: session ? r.source_verified : filters.source_verified,
            days: filters.days,
            harness: session ? r.harness : filters.harness,
            data_class: filters.data_class,
            [key]: id,
          });
          return (
            <tr key={id + "-" + i}>
              <td>
                <a className="row-title mono" href={target}>
                  {id || "미확인"}
                </a>

                {session && r.match && <SessionHit hit={r.match} count={r.match_count} query={filters.q}/>}
              </td>
              <td>
                {session ? (
                  <>
                    {r.user_id || "—"}
                    <span className="trace-id short-source" title={r.source}>
                      {r.harness} · {r.source}{r.source_verified ? " (인증)" : ""}
                    </span>
                  </>
                ) : number(r.session_count)}
              </td>
              <td>{number(r.turn_count)}</td>
              <td>{number(r.error_count)}</td>
              <td>{number(r.span_count)}</td>
              <td>{number(r.total_tokens)}</td>
              <td className="mono">{date(r.last_seen)}</td>
              <td>
                <a className="iconlink" href={target} aria-label={id + " 상세"}>
                  <ChevronRight />
                </a>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
export function Explorer({ view, filters, data, openEval, revision, state }) {
  return <>
    <LiveOverview revision={revision} state={state} filters={filters} />
    <ExecutionList view={view} filters={filters} data={data} openEval={openEval} revision={revision} />
  </>;
}

function ExecutionList({view,filters,data,openEval,revision}) {
  if (view === "batches") return <>
    <div className="list-head">
      <LevelTabs view={view} filters={filters}/>
      <span className="muted">최근 배치 순</span>
    </div>
    <React.Suspense fallback={<p role="status">배치를 불러오는 중…</p>}>
      <Batches data={data} filters={filters}/>
    </React.Suspense>
  </>;
  const rows = data?.slice(0, pageSize) || [];
  const scopedKey = filters.session_id ? "session_id" : filters.user_id ? "user_id" : "";
  const filtered = ["q", "status", "harness", "user_id", "session_id", "days", "source", "data_class"].some(
    (k) => filters[k],
  );
  return (
    <>

      <div className="list-head">
        <LevelTabs view={view} filters={filters} />
        <span className="muted">최근 활동순</span>
      </div>
      {scopedKey && (
        <div className="scope-bar">
          <GitBranch size={16} />
          {scopedKey === "session_id" ? "세션" : "사용자"} <strong>{filters[scopedKey]}</strong>
          {openEval && (
            <button className="btn" onClick={() => openEval({ [scopedKey]: filters[scopedKey] })}>
              사후 평가
            </button>
          )}
          <a
            className="btn"
            href={link("evaluations", {
              scope: scopedKey === "session_id" ? "session" : "user",
              [scopedKey]: filters[scopedKey],
            })}
          >
            평가 기록
          </a>
          <a className="iconlink" href={link(view)} aria-label="범위 해제">
            <X />
          </a>
        </div>
      )}
      {scopedKey === "session_id" && (
        <React.Suspense fallback={null}>
          <SessionInsights session={filters.session_id} />
        </React.Suspense>
      )}

      <section className="board">
        <FilterBar view={view} filters={filters} />
        {view === "sessions" && <p className="session-hint">
          저장된 입출력에서 검색합니다. 수집하지 않은 대화는 찾을 수 없습니다.
          {filters.q && " 세션 ID를 누르면 전체 턴, 일치한 문장을 누르면 해당 턴이 열립니다."}
        </p>}
        {data == null ? (
          <div className="loading" role="status">
            기록을 불러오는 중…
          </div>
        ) : rows.length ? (
          <div className="table-scroll">
            {view === "turns" ? (
              <TurnRows rows={rows} />
            ) : (
              <GroupRows view={view} rows={rows} filters={filters} />
            )}
          </div>
        ) : filtered ? (
          <Empty
            icon={Search}
            title="조건에 맞는 기록이 없습니다"
            text="검색어나 조회 범위를 바꿔 다시 찾아보세요."
            action="전체 기록 보기"
            href={link(view)}
          />
        ) : (
          <Empty
            title="첫 실행 기록을 기다리고 있습니다"
            text="Python·TypeScript SDK 또는 에이전트 훅을 연결해 첫 턴을 기록하세요."
            href={link("connect")}
            action="수집기 연결 방법"
          />
        )}
        {data && <Pager path={view} filters={filters} count={data.length} />}
      </section>
    </>
  );
}
