import React, { useEffect, useRef, useState } from "react";
import { ClipboardCheck, X } from "lucide-react";
import {
  date,
  Empty,
  human,
  judgeProvider,
  link,
  Notice,
  pageSize,
  Pager,
  post,
  useData,
} from "./shared.jsx";

export function Dialog({ title, close, children }) {
  const ref = useRef(null);
  useEffect(() => {
    const d = ref.current;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className="dialog"
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <div className="section-head">
        <h2>{title}</h2>
        <button
          type="button"
          className="iconlink"
          onClick={close}
          aria-label="닫기"
        >
          <X />
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function EvalDialog({ target, close, saved }) {
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [field, id] = Object.entries(target)[0];
  const [quick, setQuick] = useState("");
  const nameRef = useRef(null);
  async function submit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await post("/api/evaluations", {
        ...target,
        name: form.get("name").trim(),
        score: Number(form.get("score")),
        comment: form.get("comment").trim(),
        correction: form.get("correction").trim(),
        tags: form
          .get("tags")
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        save_example: form.has("example"),
      });
      saved();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog title="사후 평가 기록" close={close}>
      <form onSubmit={submit} className="form-stack review-form">
        <p className="target-line">
          {{ trace_id: "턴", session_id: "세션", user_id: "사용자" }[field]}{" "}
          <code>{id}</code>
        </p>
        <div className="quality-line">
          {[
            [1, "적합"],
            [0.5, "부분 충족"],
            [0, "재작업"],
          ].map(([value, label]) => (
            <button
              key={value}
              type="button"
              className="btn"
              aria-pressed={quick === String(value)}
              onClick={() => {
                setQuick(String(value));
                if (!nameRef.current.value)
                  nameRef.current.value = "과제 완성도";
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="review-pair">
          <label>
            평가 항목
            <input
              ref={nameRef}
              autoFocus
              required
              name="name"
              maxLength="100"
              placeholder="예: 답변 정확성"
            />
          </label>
          <label>
            점수 <small>0–1</small>
            <input
              required
              type="number"
              name="score"
              step="any"
              min="0"
              max="1"
              placeholder="0.0"
              value={quick}
              onChange={(e) => setQuick(e.target.value)}
            />
          </label>
        </div>
        <label>
          평가 근거
          <textarea name="comment" rows="2" maxLength="4000" />
        </label>
        <label>
          태그
          <input
            name="tags"
            placeholder="도구 선택, 근거 누락"
            maxLength="500"
          />
        </label>
        <label>
          교정 답변 또는 기대 행동
          <textarea
            name="correction"
            rows="2"
            maxLength="8000"
            placeholder="다음 실행에서 기대하는 응답을 기록하세요."
          />
        </label>
        {field !== "user_id" && (
          <label className="tick">
            <input type="checkbox" name="example" />
            현재 입출력 원문도 팀의 평가 예시로 보관
          </label>
        )}
        <Notice error={error} />
        <div className="form-actions">
          <button className="btn" type="button" onClick={close}>
            취소
          </button>
          <button className="btn primary" disabled={busy}>
            {busy ? "저장 중…" : "평가 저장"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function evalTarget(e) {
  const key =
    e.scope || (e.trace_id ? "turn" : e.session_id ? "session" : "user");
  const id = e.target_id || e.trace_id || e.session_id || e.user_id || "";
  const href =
    key === "user"
      ? link("sessions", { user_id: id })
      : key === "session"
        ? link("turns", { session_id: id })
        : link("turn/" + encodeURIComponent(id));
  return (
    <a className="link eval-target" href={href}>
      {human[key] || key} · {id}
    </a>
  );
}
export function EvalRows({ rows }) {
  return (
    <div className="table-scroll">
      <table className="records">
        <thead>
          <tr>
            {[
              "평가 항목",
              "대상",
              "유형",
              "점수",
              "평가 근거",
              "평가 시각",
            ].map((label) => (
              <th key={label}>{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => (
            <tr key={e.id}>
              <td className="strong">{e.name}</td>
              <td>{evalTarget(e)}</td>
              <td>
                <span className="harness">
                  {e.mode === "llm" ? "모델 평가" : human[e.mode] || e.mode}
                </span>
                {e.reviewer && <div className="muted">{e.reviewer}</div>}
              </td>
              <td className="mono">
                {Number(e.score).toLocaleString("ko-KR", {
                  maximumFractionDigits: 4,
                })}
              </td>
              <td className="comment-cell">
                {e.comment || "—"}
                {e.tags?.length > 0 && (
                  <div className="review-tags">
                    {e.tags.map((x) => (
                      <span key={x}>{x}</span>
                    ))}
                  </div>
                )}
                {e.correction && (
                  <details>
                    <summary>교정 답변</summary>
                    {e.correction}
                  </details>
                )}
              </td>
              <td className="mono">{date(e.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Evaluations({ data, filters }) {
  return (
    <section className="board">
      <div className="section-head">
        <h2>평가 기록</h2>
        <span className="muted">최근 평가순</span>
      </div>
      {filters.scope && (
        <div className="scope-bar">
          {human[filters.scope]}{" "}
          <strong>
            {filters.session_id || filters.user_id || filters.trace_id}
          </strong>
          <a className="link" href={link("evaluations")}>
            전체 평가 보기
          </a>
        </div>
      )}
      <nav className="pills" aria-label="평가 유형">
        {[
          ["", "전체"],
          ["realtime", "실시간"],
          ["llm", "모델 평가"],
          ["posthoc", "사후"],
        ].map(([k, v]) => (
          <a
            key={k}
            href={link("evaluations", { ...filters, mode: k, offset: 0 })}
            aria-current={(filters.mode || "") === k ? "page" : undefined}
          >
            {v}
          </a>
        ))}
      </nav>
      {data == null ? (
        <div className="loading">평가를 불러오는 중…</div>
      ) : data.length ? (
        <EvalRows rows={data.slice(0, pageSize)} />
      ) : (
        <Empty
          icon={ClipboardCheck}
          title="아직 평가 기록이 없습니다"
          text="턴을 수집하면 실시간 평가가 기록됩니다. 턴, 세션, 사용자 화면에서 사후 평가를 추가할 수 있습니다."
          href={link("turns")}
          action="실행 기록 보기"
        />
      )}
      {data && (
        <Pager path="evaluations" count={data.length} filters={filters} />
      )}
    </section>
  );
}
