import React, { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Copy,
  RadioTower,
} from "lucide-react";

export const pageSize = 30;
export const judgeProvider = key => ({
  openai: "OpenAI 호환 LLM",
  systemone: "System One · Jev / Kev",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
  litellm: "LiteLLM",
})[key] ?? key;
export const frameworks = {
  langchain: "LangChain",
  langgraph: "LangGraph",
  deepagents: "Deep Agents",
  llamaindex: "LlamaIndex",
  autogen: "AutoGen",
  pydanticai: "Pydantic AI",
  openaiagents: "OpenAI Agents SDK",
  googleadk: "Google ADK",
  semantickernel: "Semantic Kernel",
  crewai: "CrewAI",
  "vercel-ai": "Vercel AI SDK",
  mastra: "Mastra",
  opentelemetry: "OpenTelemetry",
};
export const number = (value) => new Intl.NumberFormat("ko-KR").format(value ?? 0);
export const date = (value) =>
  value
    ? new Intl.DateTimeFormat("ko-KR", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(new Date(value))
    : "—";
export function duration(value) {
  if (value == null) return "—";
  if (value < 1000) return number(Math.round(value)) + " ms";
  if (value < 60000) return (value / 1000).toFixed(1) + " s";
  return Math.floor(value / 60000) + "분 " + Math.floor((value % 60000) / 1000) + "초";
}
export function Elapsed({ item }) {
  const [now, setNow] = useState(Date.now);
  const running = item.status === "running";
  useEffect(() => {
    if (!running) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  const ms = running ? Math.max(0, now - Date.parse(item.start_time)) : item.duration_ms;
  return duration(ms);
}
export const human = {
  ok: "정상",
  error: "오류",
  running: "진행 중",
  stale: "수신 지연",
  unknown: "미확인",
  realtime: "실시간",
  posthoc: "사후",
  skill: "스킬",
  plugin: "플러그인",
  harness: "하네스",
  turn: "턴",
  session: "세션",
  user: "사용자",
  generation: "모델",
  llm: "모델",
  chain: "체인",
  retriever: "검색",
  embedding: "임베딩",
  reranker: "재정렬",
  guardrail: "가드레일",
  prompt: "프롬프트",
  evaluator: "평가",
  graph: "그래프",
  workflow: "워크플로",
  tool: "도구",
  agent: "에이전트",
  span: "스팬",
  event: "이벤트",
};
export function Status({ value }) {
  return (
    <span className={"status " + value}>
      <i />
      {human[value] || value}
    </span>
  );
}
export function link(path, filters = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "" && value != null) params.set(key, value);
  }
  return "#/" + path + (params.size ? "?" + params : "");
}
export function useRoute() {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const changed = () => setHash(location.hash);
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  const [path, query] = hash.slice(1).replace(/^\//, "").split("?");
  const [view, id] = path.split("/");
  return {
    view: view || "turns",
    id: id ? decodeURIComponent(id) : "",
    filters: Object.fromEntries(new URLSearchParams(query)),
  };
}
let workspace;
let changingWorkspace = false;
export async function selectWorkspace(id) {
  // A switch replaces the workspace cookie. Pause background reads until the
  // new page has the matching scope, including SSE-triggered refreshes.
  changingWorkspace = true;
  try {
    await post("/api/switch", { id });
  } catch (error) {
    changingWorkspace = false;
    throw error;
  }
}
export function scopeRequests(id) {
  workspace = id;
}
export async function request(path, options, binary = false) {
  const headers = new Headers(options?.headers);
  if (workspace && path !== "/api/access" && path !== "/api/login") {
    headers.set("X-RunFlag-Workspace", workspace);
  }
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    if (res.status === 401 && !["/api/access", "/api/login"].includes(path)) {
      window.dispatchEvent(new Event("session-expired"));
    }
    const body = await res.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === "string"
        ? body.detail
        : typeof body.error === "string"
          ? body.error
          : "요청에 실패했습니다 (HTTP " + res.status + ").",
    );
  }
  return binary ? res.blob() : res.json();
}
export function useData(url, revision) {
  const [state, set] = useState({});
  const trigger = useRef(null);
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    let inFlight = false,
      queued = false;
    // Coalesce bursts instead of repeatedly cancelling a large trace request.
    async function read() {
      if (changingWorkspace) return;
      if (inFlight) {
        queued = true;
        return;
      }
      inFlight = true;
      try {
        const data = await request(url, { signal: controller.signal });
        if (!controller.signal.aborted) set({ url, data, time: new Date() });
      } catch (err) {
        if (!controller.signal.aborted)
          set((prev) => ({ ...(prev.url === url ? prev : {}), url, error: err.message }));
      } finally {
        inFlight = false;
        if (queued && !controller.signal.aborted) {
          queued = false;
          read();
        }
      }
    }
    trigger.current = read;
    return () => {
      controller.abort();
      trigger.current = null;
    };
  }, [url]);
  useEffect(() => {
    trigger.current?.();
  }, [url, revision]);
  return state.url === url ? state : {};
}
export function Pager({ path, filters, count }) {
  const offset = Math.max(0, Number(filters.offset) || 0);
  return (
    <div className="pager">
      <span>
        {count
          ? number(offset + 1) + "–" + number(offset + Math.min(count, pageSize)) + "번째"
          : "0건"}
      </span>
      <div>
        <a
          className="iconlink"
          aria-label="이전 페이지"
          aria-disabled={!offset}
          href={
            offset ? link(path, { ...filters, offset: Math.max(0, offset - pageSize) }) : undefined
          }
        >
          <ChevronLeft />
        </a>
        <a
          className="iconlink"
          aria-label="다음 페이지"
          aria-disabled={count <= pageSize}
          href={
            count > pageSize ? link(path, { ...filters, offset: offset + pageSize }) : undefined
          }
        >
          <ChevronRight />
        </a>
      </div>
    </div>
  );
}
export function Empty({ title, text, action, href, icon: Icon = RadioTower }) {
  return (
    <div className="empty">
      <span className="empty-mark">
        <Icon size={27} strokeWidth={1.5} />
      </span>
      <h3>{title}</h3>
      <p>{text}</p>
      {action && (
        <a className="btn" href={href}>
          {action}
          <ArrowRight size={15} />
        </a>
      )}
    </div>
  );
}
export function Notice({ error }) {
  return error ? (
    <p className="notice" role="alert">
      <CircleAlert size={17} />
      {error}
    </p>
  ) : null;
}
export function CopyText({ value }) {
  const [label, set] = useState("");
  return (
    <div className="copy-line">
      <code>{value}</code>
      <button
        type="button"
        className="iconlink"
        title={label || "클립보드에 복사"}
        aria-label={label || "클립보드에 복사"}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            set("복사 완료");
          } catch {
            set("텍스트를 선택해 복사하세요");
          }
        }}
      >
        {label === "복사 완료" ? <Check /> : <Copy />}
      </button>
    </div>
  );
}
export async function post(path, data) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}
export function CodeValue({ value }) {
  if (value == null || value === "") return <span className="muted">기록 없음</span>;
  return <pre>{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>;
}
