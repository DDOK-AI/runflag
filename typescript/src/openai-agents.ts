import { addTraceProcessor, type Span as AgentsSpan, type Trace, type TracingProcessor } from "@openai/agents";
import type { Kind } from "./index.js";
import { batchAttributes } from "./batch.js";
import { object, text, TraceRuns, type TraceOptions } from "./tracing.js";

export type OpenAIAgentsOptions = Omit<TraceOptions, "parent">;

// Same mapping as the Python adapter. Turn and task spans only group work.
const kinds: Record<string, Kind> = {
  agent: "agent", generation: "generation", response: "generation",
  function: "tool", handoff: "agent", mcp_tools: "tool",
};

function count(n: unknown) {
  return typeof n === "number" && Number.isSafeInteger(n) && n >= 0 ? n : undefined;
}

/**
 * A native OpenAI Agents tracing processor. Add it with `addTraceProcessor()` to keep
 * the default OpenAI exporter, or `setTraceProcessors([...])` to replace it.
 */
export class RunFlagTracingProcessor implements TracingProcessor {
  readonly #runs: TraceRuns;
  // The SDK opens a root task span per run. It becomes the RunFlag trace root.
  readonly #alias = new Map<string, string>();
  #closed = false;

  constructor(options: OpenAIAgentsOptions) {
    if ("parent" in options && options.parent) throw new TypeError("A processor starts its own traces");
    this.#runs = new TraceRuns(options, "openaiagents");
  }

  #id(id: string | null | undefined) { return id ? this.#alias.get(id) ?? id : undefined; }

  async onTraceStart(trace: Trace) {
    if (this.#closed) return;
    const metadata = object(trace.metadata);
    this.#runs.start(trace.traceId, undefined, text(trace.name) ?? "Agent workflow", "agent", undefined,
      { ...batchAttributes(metadata), "openai.agents.group_id": text(trace.groupId) },
      { sessionId: text(metadata.session_id, trace.groupId), userId: text(metadata.user_id) });
  }

  async onTraceEnd(trace: Trace) {
    for (const [span, root] of this.#alias) if (root === trace.traceId) this.#alias.delete(span);
    this.#runs.finish(trace.traceId);
  }

  async onSpanStart(span: AgentsSpan<any>) {
    if (!this.#runs.get(span.traceId)) return;
    const data = object(span.spanData);
    const type = String(data.type);
    if (type === "task" && !span.parentId) {
      this.#alias.set(span.spanId, span.traceId);
      return;
    }
    const kind = kinds[type] ?? "chain";
    const name = type === "turn" && Number.isSafeInteger(data.turn) ? "Turn " + data.turn :
      type === "handoff" ? (text(data.to_agent) ? "Handoff: " + data.to_agent : "Handoff") :
      text(data.name, data.model) ?? type;
    this.#runs.start(span.spanId, this.#id(span.parentId) ?? span.traceId, name, kind,
      data.input ?? data._input, { "openai.agents.span_type": type });
  }

  async onSpanEnd(span: AgentsSpan<any>) {
    if (this.#alias.has(span.spanId)) return;
    const run = this.#runs.get(span.spanId);
    if (!run) return;
    const data = object(span.spanData);
    const response = object(data._response);
    const final: Record<string, unknown> = {};
    if (data.type === "generation" || data.type === "response") {
      // Turn and task spans repeat the same tokens in aggregate.
      const usage = object(data.usage ?? response.usage);
      const input = count(usage.input_tokens ?? usage.prompt_tokens);
      const output = count(usage.output_tokens ?? usage.completion_tokens);
      if (input !== undefined || output !== undefined) run.usage(input ?? 0, output ?? 0);
      const model = text(response.model, data.model);
      if (model) final["gen_ai.request.model"] = final["gen_ai.response.model"] = model;
    }
    if (data.type === "handoff") {
      final["openai.agents.from_agent"] = text(data.from_agent);
      final["openai.agents.to_agent"] = text(data.to_agent);
    }
    if (span.error) {
      this.#runs.fail(span.spanId, new Error(text(span.error.message) ?? "OpenAI Agents span failed"));
      return;
    }
    this.#runs.finish(span.spanId, data.output ?? response.output_text ?? response.output, final);
  }

  /** Wait for queued deliveries and surface export errors. */
  async forceFlush() { await this.#runs.flush(); }
  async shutdown() {
    this.#closed = true;
    this.#alias.clear();
    await this.#runs.close();
  }
  /** Alias of forceFlush(), matching the other adapters. */
  flush() { return this.#runs.flush(); }
}

export type GlobalOptions = OpenAIAgentsOptions;

let installed = false;
let active: GlobalTracker | undefined;

class GlobalTracker extends RunFlagTracingProcessor {
  readonly options: GlobalOptions;
  #closing?: Promise<void>;
  constructor(options: GlobalOptions) {
    super(options);
    this.options = { ...options };
  }
  matches(o: GlobalOptions) {
    const c = this.options;
    return c.client === o.client && c.sessionId === o.sessionId && c.userId === o.userId &&
      c.harness === o.harness && c.captureContent === o.captureContent;
  }
  /** Stop tracing new runs and wait for queued deliveries. Call once at shutdown. */
  close() {
    if (active === this) active = undefined;
    return this.#closing ??= super.shutdown();
  }
}

// One processor stays installed for the process. It forwards to the active tracker
// and keeps each trace with the tracker that saw it start.
class Router implements TracingProcessor {
  readonly owners = new Map<string, GlobalTracker>();
  async onTraceStart(trace: Trace) {
    if (!active) return;
    this.owners.set(trace.traceId, active);
    await active.onTraceStart(trace);
  }
  async onTraceEnd(trace: Trace) {
    const owner = this.owners.get(trace.traceId);
    this.owners.delete(trace.traceId);
    await owner?.onTraceEnd(trace);
  }
  async onSpanStart(span: AgentsSpan<any>) { await this.owners.get(span.traceId)?.onSpanStart(span); }
  async onSpanEnd(span: AgentsSpan<any>) { await this.owners.get(span.traceId)?.onSpanEnd(span); }
  async forceFlush() { await active?.forceFlush(); }
  async shutdown() { await active?.close(); }
}
const router = new Router();

/**
 * Register once at startup. Every `run()` in this process is traced. Other trace
 * processors, including the default OpenAI exporter, stay in place.
 * Pass `traceMetadata: { session_id, user_id }` or `groupId` on a Runner to set identity per run.
 */
export function registerGlobal(options: GlobalOptions) {
  if ("parent" in options && (options as { parent?: unknown }).parent) {
    throw new TypeError("Use RunFlagTracingProcessor with an explicit parent span");
  }
  if (active && !active.matches(options)) {
    throw new Error("Global tracing is already configured. Close the previous registration first.");
  }
  active ??= new GlobalTracker(options);
  if (!installed) {
    addTraceProcessor(router);
    installed = true;
  }
  return active;
}
