import React, { useEffect, useRef, useState } from "react";
import {
  ChartNoAxesCombined,
  Download,
  Settings2,
  Check,
  ArrowLeft,
  RefreshCw,
} from "lucide-react";
import { link, Notice, number, post, useData, useRoute } from "./shared.jsx";
import "./reports.css";

const periods = { day: "일별", week: "주별", month: "월별" };
const lengths = {
  day: [7, 14, 30, 60],
  week: [4, 8, 12, 26],
  month: [3, 6, 12, 24],
};
const fees = {
  input: "일반 입력",
  cache_read: "캐시 읽기",
  cache_write: "캐시 쓰기",
  output: "출력",
};
const dimensions = {
  models: "모델",
  users: "사용자",
  teams: "팀",
  sessions: "세션",
  traces: "턴",
};
const metrics = {
  tokens: "토큰",
  total_usd: "추정 비용",
  turn_count: "실행 턴",
  error_count: "오류 턴",
  feedback_count: "사람 평가",
  llm_count: "LLM 평가",
};
const percent = (n) =>
  n == null
    ? "—"
    : (100 * n).toLocaleString("ko-KR", { maximumFractionDigits: 1 }) + "%";
function usd(n) {
  if (n == null) return "—";
  if (n && Math.abs(n) < 0.000001) return n < 0 ? "−<$0.000001" : "<$0.000001";
  return n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: Math.abs(n) < 1 ? 6 : 4,
  });
}
const money = (row) =>
  usd(row.total_usd) +
  (row.total_usd != null && row.tokens > row.priced_tokens ? "*" : "");
const score = (row, k) =>
  !row[k + "_count"]
    ? "—"
    : row[k + "_avg"].toFixed(2) + " · " + number(row[k + "_count"]) + "건";
const range = (row) =>
  row.start === row.end ? row.start : row.start + " – " + row.end;
const field = (row, metric) =>
  metric === "total_usd" ? money(row) : number(row[metric]);
const utcDay = () => new Date().toISOString().slice(0, 10);
function localDay() {
  const today = new Date();
  return new Date(+today - today.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);
}
const matchLabel = (row) => row.name ?? "모델 미확인";
const note =
  "턴 시작일 기준 집계입니다. 주는 월요일에 시작합니다. 모델 호출일(UTC)의 팀 단가를 우선하고, 팀 단가가 없으면 2026-12-12 기준 표준 공개 단가로 추정합니다. 계약·구독 요금과 다를 수 있습니다. *는 일부 토큰만 산정한 값이며 단가가 없는 토큰은 합계에서 제외됩니다.";
const qualityNote =
  "세션 점수는 기간 안의 첫 상위 턴에 한 번 반영합니다. 사용자·수집원·하네스가 서로 다른 동일 ID의 세션 점수는 제외합니다. 귀속이 불분명한 평가비는 팀과 조직 합계에만 포함합니다.";
function receiptNotes(judges) {
  const notes = [];
  if (judges.systemone_credits != null)
    notes.push("System One " + number(judges.systemone_credits) + " 크레딧 · 달러와 별도 집계");
  if (judges.missing_credit_calls)
    notes.push("크레딧 미수신 " + number(judges.missing_credit_calls) + "건");
  if (judges.rejected_calls)
    notes.push("채점 제외 " + number(judges.rejected_calls) + "건 · 확인된 사용량은 포함");
  return notes;
}
const unassignedNote = (judges) =>
  "평가비 중 개인 미배정 " +
  number(judges.unassigned_calls) +
  "건 · " +
  usd(judges.unassigned_usd);
const detailCols = (key, org) => [
  [dimensions[key], matchLabel],
  ...(org && !["teams", "models"].includes(key) ? [["팀", (r) => r.team]] : []),
  ...(["traces", "sessions"].includes(key) ? [["사용자", (r) => r.user_id]] : []),
  ...(key === "sessions"
    ? [
        ["하네스", (r) => r.harness],
        ["수집원", (r) => (r.source || "미확인") + (r.source_verified ? " (인증)" : "")],
      ]
    : []),
  ["추정 비용", money],
  ["단가 적용", (r) => percent(r.coverage)],
  ["공개 단가 토큰", (r) => number(r.default_tokens)],
  ["팀 단가 토큰", (r) => number(r.manual_tokens)],
  ["총 토큰", (r) => number(r.tokens)],
  ...Object.entries(fees).map(([k, label]) => [label, (r) => number(r[k])]),
  ["모델 호출", (r) => number(r.calls)],
  ...(key !== "models"
    ? [
        ["실행 턴", (r) => number(r.turn_count)],
        ["성공률", (r) => percent(r.success_rate)],
        ["사람 평가", (r) => score(r, "feedback")],
        ["LLM 평가", (r) => score(r, "llm")],
      ]
    : []),
];

// Generate a self-contained snapshot from text nodes. Never include prompts, links,
// the admin UI, or a connection to the original server in a downloaded document.
function exportReport(data, title) {
  const doc = document.implementation.createHTMLDocument("RunFlag · " + title);
  doc.documentElement.lang = "ko";
  const add = (tag, txt, parent = doc.body) => {
    const el = doc.createElement(tag);
    if (txt != null) el.textContent = txt;
    parent.append(el);
    return el;
  };
  const meta = add("meta", null, doc.head);
  meta.setAttribute("charset", "utf-8");
  doc.head.prepend(meta);
  const viewport = add("meta", null, doc.head);
  viewport.name = "viewport";
  viewport.content = "width=device-width, initial-scale=1";
  add(
    "style",
    `
    :root{color-scheme:light dark;--ink:#edf3f7;--line:#2c3b49;--bg:#0b1016;--accent:#63e5c2}
    body{margin:4vw auto;padding:0 4vw;max-width:1550px;background:var(--bg);color:var(--ink);font:14px/1.6 "IBM Plex Sans","IBM Plex Sans KR",system-ui,sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
    h2{margin-top:2.2em;font-size:17px;color:var(--accent)}p{opacity:.86}div{overflow:auto}
    table{border-collapse:collapse;width:100%;white-space:nowrap;text-align:right;font-size:12px}
    th,td{padding:8px 10px;border-bottom:1px solid var(--line)}:is(th,td):first-child{text-align:left;white-space:normal;max-width:245px}
    @media(prefers-color-scheme:light),print{:root{--ink:#122230;--line:#d8e1e7;--bg:#fff;--accent:#007860}}
    @page{size:landscape;margin:12mm}
    @media print{body{margin:0;padding:0}h2{break-after:avoid}tr{break-inside:avoid}div{overflow:visible}table{white-space:normal;font-size:9px;table-layout:fixed}th,td{padding:3px;overflow-wrap:anywhere}}
  `,
    doc.head,
  );
  const table = (heading, columns, rows) => {
    if (!rows.length) return;
    add("h2", heading);
    const el = add("table", null, add("div"));
    const top = add("tr", null, add("thead", null, el));
    columns.forEach(([col]) => add("th", col, top));
    const body = add("tbody", null, el);
    rows.forEach((row) => {
      const tr = add("tr", null, body);
      columns.forEach(([, format]) => add("td", format(row), tr));
    });
  };
  const s = data.summary;
  add("p", "RunFlag  /  " + periods[data.period] + " 비용 분석");
  add("h1", title);
  add(
    "p",
    range(data) +
      " · UTC " +
      (data.utc_offset >= 0 ? "+" : "") +
      data.utc_offset / 60 +
      "시간",
  );
  add("h2", "에이전트 추정 비용 " + money(s));
  add(
    "p",
    number(s.turn_count) +
      "턴 · " +
      number(data.session_count) +
      "세션 · " +
      number(s.tokens) +
      " 토큰 · 단가 적용 " +
      percent(s.coverage) +
      " · 캐시 읽기 절감 " +
      usd(s.savings_usd),
  );
  add(
    "p",
    "LLM 평가 비용 별도 " +
      money(data.judges) +
      " · 사용량 미수신 " +
      number(data.judges.missing_usage) +
      "건",
  );
  if (data.judges.unassigned_calls) add("p", unassignedNote(data.judges));
  for (const message of receiptNotes(data.judges)) add("p", message);
  add("p", note + " " + qualityNote);
  table(
    "기간별 추이",
    [["기간", range], ...detailCols("users", false).slice(1)],
    data.timeline,
  );
  Object.keys(dimensions).forEach((k) =>
    table(
      dimensions[k] + "별 내역 · 최대 100개",
      detailCols(k, data.scope === "organization"),
      data[k],
    ),
  );
  const blob = new Blob(["<!doctype html>\n" + doc.documentElement.outerHTML], {
    type: "text/html;charset=utf-8",
  });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download =
    "RunFlag-" + data.period + "-" + data.start + "-" + data.end + ".html";
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function CalendarChart({ data, title }) {
  const [metric, choose] = useState(
    data.summary.priced_tokens ? "total_usd" : "tokens",
  );
  const [picked, pick] = useState(-1);
  const { timeline, summary: s } = data;
  const point = timeline[picked] || timeline.at(-1);
  const peak = Math.max(...timeline.map((p) => p[metric] ?? 0));
  return (
    <section className="board">
      <div className="section-head">
        <h2>
          <ChartNoAxesCombined size={17} />
          {title}
        </h2>
        <select
          aria-label="기간별 추이 지표"
          value={metric}
          onChange={(e) => choose(e.target.value)}
        >
          {Object.entries(metrics).map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <div className="rp-plot">
        <div className="rp-value">
          <small>{range(data)}</small>
          <strong>{field(s, metric)}</strong>
          <span>{metrics[metric]} 합계</span>
          <p>
            {number(data.session_count)}세션 · {number(s.turn_count)}턴
          </p>
          <small>종료된 턴의 성공률 {percent(s.success_rate)}</small>
        </div>
        <div>
          <div
            className="rp-bars"
            role="group"
            aria-label={metrics[metric] + " 추이"}
          >
            {timeline.map((p, i) => (
              <button
                key={p.start}
                aria-label={range(p) + " " + field(p, metric)}
                aria-pressed={point === p}
                title={range(p) + " · " + field(p, metric)}
                onFocus={() => pick(i)}
                onClick={() => pick(i)}
                onPointerEnter={() => pick(i)}
                onKeyDown={(e) => {
                  if (e.key === "ArrowRight")
                    e.currentTarget.nextElementSibling?.focus();
                  if (e.key === "ArrowLeft")
                    e.currentTarget.previousElementSibling?.focus();
                }}
              >
                <span
                  style={{
                    height:
                      peak && p[metric]
                        ? Math.max(1, (100 * p[metric]) / peak) + "%"
                        : "0%",
                  }}
                />
              </button>
            ))}
          </div>
          <div className="rp-axis">
            {[
              ...new Set([
                0,
                Math.floor(timeline.length / 2),
                timeline.length - 1,
              ]),
            ].map((i) => (
              <span key={i}>
                {timeline[i].start.slice(
                  data.period === "month" ? 0 : 5,
                  data.period === "month" ? 7 : 10,
                )}
              </span>
            ))}
          </div>
        </div>
        <div className="rp-mark">
          <small>{range(point)}</small>
          <strong>
            {field(point, metric)} {metrics[metric]}
          </strong>
          <span>
            추정 비용 <b>{money(point)}</b>
          </span>
          <span>
            토큰 <b>{number(point.tokens)}</b>
          </span>
          <span>
            오류 / 실행{" "}
            <b>
              {point.error_count} / {point.turn_count}턴
            </b>
          </span>
        </div>
      </div>
      <div className="rp-checks">
        <span>
          사람 평가 <strong>{score(s, "feedback")}</strong>
        </span>
        <span>
          LLM 평가 <strong>{score(s, "llm")}</strong>
        </span>
        <span>
          평가기 비용 별도 <strong>{money(data.judges)}</strong>
        </span>
        <span>
          평가 토큰 미수신{" "}
          <strong>{number(data.judges.missing_usage)}건</strong>
        </span>
        {!!data.judges.unassigned_calls && (
          <span>{unassignedNote(data.judges)}</span>
        )}
        {receiptNotes(data.judges).map((message) => <span key={message}>{message}</span>)}
      </div>
    </section>
  );
}

function Breakdown({ data, admin }) {
  const [selected, setSelected] = useState("models");
  const org = data.scope === "organization";
  const columns = detailCols(selected, org);
  const rows = data[selected];
  const cost = data.summary.total_usd;
  function href(row) {
    if (org) return;
    if (selected === "traces")
      return link("turn/" + encodeURIComponent(row.name));
    if (selected === "sessions")
      return link("turns", {
        session_id: row.name,
        user_id: row.user_id,
        harness: row.harness,
        source: row.source,
        source_verified: row.source_verified ? "1" : "0",
      });
    if (selected === "users") return link("turns", { user_id: row.name });
    if (selected === "models" && row.name && admin)
      return link("prices", { model: row.name });
  }
  return (
    <section className="board">
      <div className="section-head">
        <h2>비용 내역</h2>
        <small>추정 비용과 토큰 순 · 상위 100개</small>
      </div>
      <div className="toggles rp-tabs">
        {Object.entries(dimensions).map(([k, label]) => (
          <button
            key={k}
            aria-pressed={selected === k}
            onClick={() => setSelected(k)}
          >
            {label}
          </button>
        ))}
      </div>
      {rows.length ? (
        <div className="table-scroll">
          <table className="records comparisons">
            <thead>
              <tr>
                {columns.map(([label]) => (
                  <th key={label}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i}>
                  {columns.map(([label, format], j) => {
                    const cell = format(row);
                    return (
                      <td key={label}>
                        {j === 0 ? (
                          <div className="rp-id" title={cell}>
                            {href(row) ? (
                              <a className="link" href={href(row)}>
                                {cell}
                              </a>
                            ) : (
                              cell
                            )}
                          </div>
                        ) : (
                          cell
                        )}
                        {j === 1 &&
                          label === "추정 비용" &&
                          !!cost &&
                          row.total_usd != null && (
                            <span className="rp-weight">
                              <i
                                style={{
                                  width: (100 * row.total_usd) / cost + "%",
                                }}
                              />
                            </span>
                          )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="rp-empty">선택한 기간에 집계된 기록이 없습니다.</p>
      )}
    </section>
  );
}

function Costs({ data, admin }) {
  const s = data.summary;
  const keys = Object.keys(fees);
  const missing = s.tokens - s.priced_tokens;
  const canConfigure = admin && data.scope !== "organization";
  return (
    <section className="board">
      <div className="section-head">
        <h2>토큰 원가 구성</h2>
        {canConfigure && (
          <a className="link" href={link("prices")}>
            <Settings2 size={14} />
            모델 단가 설정
          </a>
        )}
      </div>
      <div className="rp-costs">
        <div className="rp-value">
          <small>에이전트 추정 비용</small>
          <strong>{money(s)}</strong>
          <span>단가 적용 {percent(s.coverage)}</span>
          <p>캐시 읽기 절감액 {usd(s.savings_usd)}</p>
          <small>일반 입력 단가 대비</small>
        </div>
        <div>
          <div className="rp-distribution">
            {keys.map((k) => (
              <span
                key={k}
                className={"rp-" + k}
                title={fees[k] + " " + number(s[k])}
                style={{
                  width: (s.tokens ? (100 * s[k]) / s.tokens : 0) + "%",
                }}
              />
            ))}
          </div>
          <div className="rp-parts">
            {keys.map((k) => (
              <div key={k}>
                <span>
                  <i className={"rp-" + k} />
                  {fees[k]}
                </span>
                <b>{number(s[k])}</b>
                <small>{usd(s[k + "_usd"])}</small>
              </div>
            ))}
          </div>
        </div>
      </div>
      <div className="rp-checks">
        <span>
          공개 단가 <strong>{number(s.default_tokens)}토큰</strong>
        </span>
        <span>
          팀 단가 <strong>{number(s.manual_tokens)}토큰</strong>
        </span>
        <small>
          2026-12-12 기준 공개 요금으로 추정하며 실제 계약·구독 비용과 다를 수
          있습니다.
        </small>
      </div>
      {(missing > 0 || s.missing_usage > 0) && (
        <div className="rp-warn">
          {missing > 0 && <span>단가 미적용 {number(missing)}토큰</span>}
          {s.missing_usage > 0 && (
            <span>
              사용량이 없거나 0인 모델 호출 {number(s.missing_usage)}건
            </span>
          )}
          {missing > 0 && (
            <small>
              {canConfigure
                ? "모델별 적용 시작일과 단가를 등록하세요."
                : "팀별 단가 설정을 확인하세요."}
            </small>
          )}
        </div>
      )}
    </section>
  );
}

export function Reports({ access, revision }) {
  const admin = access.role === "admin" && !access.remote;
  const [period, setPeriod] = useState("day");
  const [count, setCount] = useState(14);
  const [end, setEnd] = useState(localDay);
  const [scope, setScope] = useState("team");
  const [user, setUser] = useState("");
  const [stamp, refresh] = useState(0);
  const latest = useRef(revision);
  latest.current = revision;
  useEffect(() => {
    const timer = setInterval(() => refresh(latest.current), 5000);
    return () => clearInterval(timer);
  }, []);
  const users = useData(scope === "person" ? "/api/users?limit=500" : null, 0);
  const who = scope === "person" ? user || users.data?.[0]?.user_id || "" : "";
  const title =
    scope === "person"
      ? who + " · " + access.workspace.name
      : scope === "team"
        ? access.workspace.name
        : "조직 전체";
  const params = new URLSearchParams({
    scope,
    period,
    count,
    end,
    utc_offset: -new Date().getTimezoneOffset(),
  });
  if (who) params.set("user_id", who);
  const { data, error } = useData(
    end && (scope !== "person" || who) ? "/api/reports?" + params : null,
    stamp,
  );
  return (
    <div className="stack rp">
      <div className="rp-toolbar">
        <div className="toggles">
          {Object.entries(periods).map(([k, label]) => (
            <button
              key={k}
              aria-pressed={period === k}
              onClick={() => {
                setPeriod(k);
                setCount(lengths[k][1]);
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <select
          aria-label="집계 기간"
          value={count}
          onChange={(e) => setCount(+e.target.value)}
        >
          {lengths[period].map((n) => (
            <option key={n} value={n}>
              {n}
              {{ day: "일", week: "주", month: "개월" }[period]}
            </option>
          ))}
        </select>
        <label>
          종료일
          <input
            type="date"
            aria-label="집계 종료일"
            min="1970-01-01"
            max="2262-04-10"
            value={end}
            onChange={(e) => setEnd(e.target.value)}
          />
        </label>
        <select
          aria-label="집계 범위"
          value={scope}
          onChange={(e) => setScope(e.target.value)}
        >
          <option value="person">개인별</option>
          <option value="team">팀별</option>
        </select>
        {scope === "person" && (
          <>
            <input
              list="rp-users"
              type="search"
              placeholder={users.data?.[0]?.user_id || "사용자 ID"}
              aria-label="집계 사용자"
              value={user}
              onChange={(e) => setUser(e.target.value)}
            />
            <datalist id="rp-users">
              {users.data?.map((u) => (
                <option key={u.user_id} value={u.user_id} />
              ))}
            </datalist>
          </>
        )}
        <button
          className="iconlink"
          aria-label="보고서 갱신"
          onClick={() => refresh(Date.now())}
        >
          <RefreshCw />
        </button>
        <button
          className="btn"
          disabled={!data}
          onClick={() => exportReport(data, title)}
          title="선택한 기간의 집계와 사용자, 세션, 턴 ID를 포함해 저장합니다"
        >
          <Download size={15} />
          HTML 저장
        </button>
      </div>
      <Notice error={error || users.error} />
      {data ? (
        <>
          <CalendarChart key={period + scope} data={data} title={title} />
          <Costs data={data} admin={admin} />
          <Breakdown data={data} admin={admin} />
          <div className="rp-foot">
            <p>
              UTC {data.utc_offset >= 0 ? "+" : ""}
              {data.utc_offset / 60}시간 · {note}
            </p>
            <p>{qualityNote} 평가기 비용은 별도 집계합니다.</p>
          </div>
        </>
      ) : (
        !error && (
          <p className="loading">
            {!end
              ? "종료일을 선택하세요."
              : scope === "person" && users.data && !who
                ? "이 팀에서 아직 사용자 기록을 받지 못했습니다."
                : "사용량과 비용을 계산하고 있습니다."}
          </p>
        )
      )}
    </div>
  );
}

function initialRate(data, model) {
  const old = data.rates.find((row) => row.model === model);
  const preset = data.defaults.find((row) => row.model === model);
  const first = data.models.find((row) => row.model === model)?.first_seen;
  return {
    input: "",
    output: "",
    cache_read: "",
    cache_write: "",
    ...preset,
    ...old,
    model,
    effective: old ? utcDay() : first || utcDay(),
  };
}

function PriceEditor({ data, updated }) {
  const { filters } = useRoute();
  const [form, set] = useState(() =>
    initialRate(
      data,
      filters.model ||
        data.models.find(
          (m) =>
            !data.defaults.some((r) => r.model === m.model) &&
            !data.rates.some((r) => r.model === m.model),
        )?.model ||
        data.models[0]?.model ||
        "",
    ),
  );
  const [busy, mark] = useState(false);
  const [error, fail] = useState("");
  const existing = data.rates.find(
    (row) =>
      row.model === form.model.trim() && row.effective === form.effective,
  );
  const field = (key) => ({
    value: form[key],
    onChange: (e) => set({ ...form, [key]: e.target.value }),
  });
  async function save(event) {
    event.preventDefault();
    mark(true);
    fail("");
    try {
      const result = await post("/api/prices", form);
      set(result);
      updated("모델 단가를 저장했습니다.");
    } catch (err) {
      fail(err.message);
    } finally {
      mark(false);
    }
  }
  function select(rate) {
    set(rate);
    fail("");
    document.getElementById("rp-model").focus();
  }
  return (
    <>
      <section className="board">
        <div className="section-head">
          <h2>모델별 요금</h2>
          <small>100만 토큰당 USD · 적용 시각 00:00 UTC</small>
        </div>
        <form className="rp-form" onSubmit={save}>
          <label>
            모델 ID
            <input
              required
              id="rp-model"
              maxLength={256}
              list="rp-models"
              placeholder="계측된 모델 이름과 일치해야 합니다"
              value={form.model}
              onChange={(e) => set(initialRate(data, e.target.value))}
            />
          </label>
          <datalist id="rp-models">
            {[
              ...new Set(
                [...data.models, ...data.defaults].map((m) => m.model),
              ),
            ].map((model) => (
              <option key={model} value={model} />
            ))}
          </datalist>
          <label>
            적용 시작일
            <input
              type="date"
              min="1970-01-01"
              max="2262-04-10"
              required
              {...field("effective")}
            />
          </label>
          {Object.entries(fees).map(([k, label]) => (
            <label key={k}>
              {label}
              <input
                type="number"
                min="0"
                max="1000000"
                step="0.000001"
                required
                {...field(k)}
              />
            </label>
          ))}
          <button disabled={busy} className="btn primary" type="submit">
            <Check size={15} />
            {existing ? "기존 단가 수정" : "단가 저장"}
          </button>
        </form>
        <div className="rp-foot">
          <p>
            동일한 모델과 시작일을 저장하면 해당 단가를 수정합니다. 변경 이력을
            남기려면 새 시작일을 지정하세요.
          </p>
          <p>
            팀 단가를 등록하면 해당 날짜부터 긴 입력을 포함한 모든 요청에 등록한
            단가를 적용합니다.
          </p>
          <p>
            캐시 전용 단가가 없으면 일반 입력과 같은 값을 사용하세요. 0은 무료로
            계산합니다.
          </p>
        </div>
        <Notice error={error} />
      </section>
      <section className="board">
        <div className="section-head">
          <h2>
            수신 모델 <small>{number(data.models.length)}개</small>
          </h2>
          <small>모델을 선택해 요금 입력</small>
        </div>
        {data.models.length ? (
          <div className="rp-picker">
            {data.models.map((m) => {
              const covered =
                data.defaults.some((r) => r.model === m.model) ||
                data.rates.some(
                  (r) => r.model === m.model && r.effective <= m.first_seen,
                );
              return (
                <button
                  key={m.model}
                  aria-pressed={form.model === m.model}
                  onClick={() => select(initialRate(data, m.model))}
                >
                  {m.model} <small>{number(m.calls)}회</small>
                  {!covered && <span>미적용 구간</span>}
                </button>
              );
            })}
          </div>
        ) : (
          <p className="rp-empty">
            모델 호출을 수신하면 이름이 여기에 표시됩니다. 모델 ID로 미리 등록할
            수도 있습니다.
          </p>
        )}
      </section>
      <section className="board">
        <div className="section-head">
          <h2>단가 이력</h2>
        </div>
        {data.rates.length ? (
          <div className="table-scroll">
            <table className="records comparisons">
              <thead>
                <tr>
                  <th>모델</th>
                  <th>시작일 UTC</th>
                  {Object.values(fees).map((label) => (
                    <th key={label}>{label}</th>
                  ))}
                  <th>관리</th>
                </tr>
              </thead>
              <tbody>
                {data.rates.map((row) => (
                  <tr key={row.model + row.effective}>
                    <td>{row.model}</td>
                    <td>{row.effective}</td>
                    {Object.keys(fees).map((k) => (
                      <td key={k}>{row[k]}</td>
                    ))}
                    <td>
                      <button
                        type="button"
                        className="link"
                        onClick={() => select(row)}
                      >
                        수정
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="rp-empty">이 팀에 등록된 단가가 없습니다.</p>
        )}
      </section>
      <section className="board">
        <div className="section-head">
          <h2>표준 공개 단가</h2>
          <small>2026-12-12 기준 · 팀 단가가 없는 기간에 자동 적용</small>
        </div>
        <div className="table-scroll">
          <table className="records comparisons">
            <thead>
              <tr>
                <th>모델 · 공식 출처</th>
                {Object.values(fees).map((label) => (
                  <th key={label}>{label}</th>
                ))}
                <th>적용 조건</th>
              </tr>
            </thead>
            <tbody>
              {data.defaults.map((row) => (
                <tr key={row.model}>
                  <td>
                    <a
                      className="link"
                      href={row.link}
                      rel="noopener noreferrer"
                      target="_blank"
                    >
                      {row.model}
                    </a>
                  </td>
                  {Object.keys(fees).map((k) => (
                    <td key={k}>{row[k]}</td>
                  ))}
                  <td className="comment-cell">{row.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

export function Prices({ access, revision, updated }) {
  const { data, error } = useData("/api/prices", revision);
  return (
    <div className="rp stack">
      <div className="rp-toolbar">
        <a className="link" href={link("reports")}>
          <ArrowLeft size={15} />
          비용 분석
        </a>
        <span>{access.workspace.name} · 이 팀에만 적용</span>
      </div>
      <Notice error={error} />
      {data && <PriceEditor data={data} updated={updated} />}
    </div>
  );
}
