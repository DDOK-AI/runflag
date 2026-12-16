import React, { useRef } from "react";
import {
  ClipboardPlus,
  ListTree,
} from "lucide-react";
import {
  CodeValue,
  date,
  Elapsed,
  frameworks,
  link,
  number,
  Status,
} from "./shared.jsx";
import { harnessNames } from "./Explorer.jsx";
import { EvalRows } from "./Evaluations.jsx";

import { TraceFlow } from "./TraceFlow.jsx";

// 실패한 턴은 출력이 비기 쉬우므로, 오류 스팬의 메시지를 원인에 가까운 것부터 보여 줍니다.
function TurnErrors({ turn }) {
  if (turn.status !== "error") return null;
  const seen = new Map();
  for (const span of [...(turn.spans || [])].reverse())
    if (span.status === "error" && span.status_message && !seen.has(span.status_message))
      seen.set(span.status_message, span);
  const items = [...seen.values()].slice(0, 3);
  if (!items.length) return null;
  return (
    <div className="turn-errors" role="note">
      <h3>오류</h3>
      {items.map((span) => (
        <p key={span.span_id}>
          <b>{span.name}</b> {span.status_message}
        </p>
      ))}
    </div>
  );
}

export function Turn({ data, openEval, revision }) {
  const evaluationsRef = useRef(null);
  if (!data) return <section className="board loading">턴 정보를 불러오는 중…</section>;
  const t = data;
  return (
    <div className="stack">
      <div className="board detail-board trace-overview">
        <div className="detail-head">
          <div>
            <small className="eyebrow">
              <ListTree size={15} />
              {t.is_subagent ? "서브에이전트 트레이스" : "트레이스"}
            </small>
            <h2>{t.name}</h2>
            <code>{t.trace_id}</code>
          </div>
          <div className="detail-actions">
            <Status value={t.status} />
            {t.batch && <a className="btn" href={link("batches", {
              batch_id: t.batch.batch_id, harness: t.harness, source_verified: t.source_verified
            })}>배치로 이동</a>}
            <button
              className="btn"
              onClick={() => {
                evaluationsRef.current.focus();
                evaluationsRef.current.scrollIntoView({ block: "start" });
              }}
            >
              평가로 이동
            </button>
          </div>
        </div>
        <dl className="facts">
          {[
            [
              Object.hasOwn(frameworks, t.harness) ? "프레임워크" : "하네스",
              harnessNames[t.harness] || t.harness,
            ],
            [
              "세션",
              <a
                className="link"
                href={link("turns", { session_id: t.session_id, user_id: t.user_id })}
              >
                {t.session_id}
              </a>,
            ],
            [
              "사용자",
              <a className="link" href={link("sessions", { user_id: t.user_id })}>
                {t.user_id}
              </a>,
            ],
            ["시작 시각", date(t.start_time)],
            ["소요 시간", t.status === "stale" ? "—" : <Elapsed item={t} />],
            [
              "토큰 (입력 / 출력)",
              t.is_mirror
                ? "상위에 합산"
                : number(t.input_tokens) + " / " + number(t.output_tokens),
            ],
            ["수집원", t.source && t.source !== "unknown" ? t.source : "미확인"],
            ["마지막 수신", date(t.updated_at)],
          ].map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value || "—"}</dd>
            </div>
          ))}
        </dl>
      </div>
      <TraceFlow turn={t} revision={revision} />
      <section className="board">
        <div className="section-head">
          <h2>입출력</h2>
        </div>
        <div className="io-grid">
          <div>
            <h3>입력</h3>
            <CodeValue value={t.input} />
          </div>
          <div>
            <h3>출력</h3>
            <CodeValue value={t.output} />
            <TurnErrors turn={t} />
          </div>
        </div>
      </section>
      <section className="board" ref={evaluationsRef} tabIndex={-1} aria-label="이 턴의 평가">
        <div className="section-head">
          <h2>이 턴의 평가</h2>
          {openEval && (
            <button className="btn" onClick={() => openEval({ trace_id: t.trace_id })}>
              <ClipboardPlus size={16} />
              사후 평가
            </button>
          )}
        </div>
        {t.evaluations?.length ? (
          <EvalRows rows={t.evaluations} />
        ) : (
          <div className="loading">평가 기록이 없습니다.</div>
        )}
      </section>
    </div>
  );
}
