import React, { useRef, useState } from "react";
import { BarChart3 } from "lucide-react";
import { duration, Empty, link, number } from "./shared.jsx";
import { harnessNames } from "./Explorer.jsx";

export const ranges = { 1: "최근 24시간", 7: "최근 7일", 30: "최근 30일", 0: "전체 기간" };
const metrics = { turn_count: "실행 턴", error_count: "오류 턴", total_tokens: "토큰" };
const axisDate = (time, days) =>
  new Intl.DateTimeFormat(
    "ko-KR",
    days === 1
      ? { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }
      : { year: "2-digit", month: "numeric", day: "numeric" },
  ).format(new Date(time));
const bucketDate = (time) =>
  new Intl.DateTimeFormat("ko-KR", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(time));
const percent = (n) =>
  n == null ? "—" : (100 * n).toLocaleString("ko-KR", { maximumFractionDigits: 1 }) + "%";

function Trend({ points, days }) {
  const [metric, setMetric] = useState("turn_count");
  const [picked, setPicked] = useState(null);
  const chart = useRef(null);
  const index = picked == null ? points.length - 1 : Math.min(picked, points.length - 1);
  const peak = Math.max(1, ...points.map((point) => point[metric]));
  const selected = points[index];
  const total = points.reduce((sum, point) => sum + point[metric], 0);

  function selectWithKeyboard(event, current) {
    const indices = {
      ArrowLeft: Math.max(0, current - 1),
      ArrowRight: Math.min(points.length - 1, current + 1),
      Home: 0,
      End: points.length - 1,
    };
    if (!(event.key in indices)) return;
    event.preventDefault();
    const next = indices[event.key];
    setPicked(next);
    chart.current.children[next]?.focus();
  }

  return (
    <section className="board">
      <div className="section-head">
        <h2>실행 추이</h2>
        <select aria-label="추이 지표" value={metric} onChange={(e) => setMetric(e.target.value)}>
          {Object.entries(metrics).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <div className="trend">
        <div className="trend-value">
          <span>{metrics[metric]}</span>
          <strong>{number(total)}</strong>
          <small>기간 합계</small>
        </div>
        {!!points.length && (
          <div className="trend-scroll">
            <div
              className="trend-plot"
              style={{ minWidth: Math.min(points.length, 120) * 6 + "px" }}
            >
              <div className="trend-y">
                <span>{number(peak)}</span>
                <span>0</span>
              </div>
              <div
                className="trend-bars"
                ref={chart}
                role="group"
                aria-label="기간별 추이, 좌우 방향키로 구간 이동"
              >
                {points.map((point, i) => {
                  const value = point[metric];
                  const label =
                    bucketDate(point.start_time) +
                    " 시작 · " +
                    metrics[metric] +
                    " " +
                    number(value);
                  return (
                    <button
                      key={i}
                      aria-pressed={i === index}
                      tabIndex={i === index ? 0 : -1}
                      title={label}
                      aria-label={label}
                      className={"trend-bin" + (i === index ? " picked" : "")}
                      onClick={() => setPicked(i)}
                      onFocus={() => setPicked(i)}
                      onMouseEnter={() => setPicked(i)}
                      onKeyDown={(e) => selectWithKeyboard(e, i)}
                    >
                      <span
                        style={{ height: (value / peak) * 100 + "%", minHeight: value ? 2 : 0 }}
                      />
                    </button>
                  );
                })}
              </div>
              <div className="trend-x">
                <span>{axisDate(points[0].start_time, days)}</span>
                <span>{axisDate(points[points.length - 1].start_time, days)}</span>
              </div>
            </div>
          </div>
        )}
        {selected && (
          <div className="trend-detail" aria-live="polite">
            <time dateTime={selected.start_time}>{bucketDate(selected.start_time)} 시작</time>
            <span>
              실행 <b>{number(selected.turn_count)}턴</b>
            </span>
            <span>
              오류 <b>{number(selected.error_count)}턴</b>
            </span>
            <span>
              토큰 <b>{number(selected.total_tokens)}</b>
            </span>
          </div>
        )}
      </div>
    </section>
  );
}

function Comparison({ title, headers, children, empty }) {
  return (
    <section className="board">
      <div className="section-head">
        <h2>{title}</h2>
      </div>
      {empty ? (
        <div className="loading">이 기간에 집계된 기록이 없습니다.</div>
      ) : (
        <div className="table-scroll">
          <table className="records comparisons">
            <thead>
              <tr>
                {headers.map((name) => (
                  <th key={name} scope="col">
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>{children}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function Analytics({ data, filters }) {
  const days = Number(filters.days ?? 7);
  const harnesses = data?.harnesses || [],
    models = data?.models || [],
    tools = data?.tools || [];
  return (
    <div className="stack">
      <nav className="range-tabs" aria-label="분석 기간">
        {[1, 7, 30, 0].map((key) => (
          <a
            key={key}
            aria-current={days === key ? "page" : undefined}
            href={link("analytics", { days: key })}
          >
            {ranges[key]}
          </a>
        ))}
      </nav>
      {data == null ? (
        <div className="board loading">사용 분석을 불러오는 중…</div>
      ) : (
        <>
          <p className="range-caption">
            {bucketDate(data.start_time)} – {bucketDate(data.end_time)}
          </p>
          <Trend key={days} points={data.timeline} days={days} />
          {!harnesses.length && (
            <section className="board">
              <Empty
                icon={BarChart3}
                title="이 기간에 실행 기록이 없습니다"
                text="분석 기간을 바꾸거나 코딩 에이전트를 수집기에 연결하세요."
                href={link("connect")}
                action="수집기 연결 방법"
              />
            </section>
          )}
          {!!harnesses.length && (
            <Comparison
              title="하네스 비교"
              headers={["하네스", "세션", "턴", "오류", "성공률", "평균 소요", "P95 소요", "토큰"]}
            >
              {harnesses.map((row) => (
                <tr key={row.harness}>
                  <td>
                    <a className="link" href={link("turns", { harness: row.harness, days })}>
                      {harnessNames[row.harness] || row.harness}
                    </a>
                  </td>
                  <td>{number(row.session_count)}</td>
                  <td>{number(row.turn_count)}</td>
                  <td>{number(row.error_count)}</td>
                  <td>{percent(row.success_rate)}</td>
                  <td>{duration(row.avg_duration_ms)}</td>
                  <td>{duration(row.p95_duration_ms)}</td>
                  <td>{number(row.total_tokens)}</td>
                </tr>
              ))}
            </Comparison>
          )}
          <Comparison
            title="모델 사용량"
            empty={!models.length}
            headers={["모델", "호출", "오류", "입력 토큰", "출력 토큰", "전체 토큰"]}
          >
            {models.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td>{number(row.call_count)}</td>
                <td>{number(row.error_count)}</td>
                <td>{number(row.input_tokens)}</td>
                <td>{number(row.output_tokens)}</td>
                <td>{number(row.total_tokens)}</td>
              </tr>
            ))}
          </Comparison>
          <Comparison
            title="도구 사용량"
            empty={!tools.length}
            headers={["도구", "호출", "오류", "평균 소요"]}
          >
            {tools.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td>{number(row.call_count)}</td>
                <td>{number(row.error_count)}</td>
                <td>{duration(row.avg_duration_ms)}</td>
              </tr>
            ))}
          </Comparison>
        </>
      )}
    </div>
  );
}
