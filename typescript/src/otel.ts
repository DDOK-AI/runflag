import type { Attributes, Kind } from "./index.js";
import { batchAttributes } from "./batch.js";
import { text, TraceRuns, type TraceOptions } from "./tracing.js";

// Structural interfaces keep OpenTelemetry optional and let the host own its provider.
interface ObservedSpan {
  name?: string;
  spanContext(): { traceId: string; spanId: string };
  parentSpanContext?: { spanId: string };
  parentSpanId?: string;
  instrumentationScope?: { name: string };
  instrumentationLibrary?: { name: string };
  attributes: Attributes;
  status: { code: number; message?: string };
}

export interface ProcessorOptions extends Omit<TraceOptions, "parent"> {
  framework?: string;
  /** Forward only spans from these instrumentation scopes (exact name or dotted prefix). */
  scopes?: readonly string[];
}

const operations: Record<string, Kind> = {
  invoke_agent: "agent", create_agent: "agent", AGENT: "agent",
  agent_step: "chain", invoke_workflow: "chain", CHAIN: "chain",
  execute_tool: "tool", TOOL: "tool",
  retrieval: "retriever", RETRIEVER: "retriever",
  chat: "generation", generate_content: "generation", text_completion: "generation", embeddings: "generation",
  LLM: "generation", EMBEDDING: "generation",
};
// GenAI span names are "{operation} {target}". Some frameworks (Google ADK tools)
// set the operation attribute only after the span starts.
const named = new Set(["invoke_agent", "create_agent", "invoke_workflow", "execute_tool", "generate_content"]);

function classify(span: ObservedSpan): [Kind, string | undefined] | undefined {
  const attrs = span.attributes;
  const op = attrs["gen_ai.operation.name"] ?? attrs["openinference.span.kind"];
  if (typeof op === "string") return operations[op] ? [operations[op], undefined] : undefined;
  const [head, ...rest] = (span.name ?? "").split(" ");
  if (named.has(head) && rest.length) return [operations[head], rest.join(" ")];
}

function tokens(n: unknown) {
  return typeof n === "number" && Number.isSafeInteger(n) && n >= 0 ? n : undefined;
}

/** Attach to an existing provider. Only recognized AI operations are forwarded. */
export class RunFlagSpanProcessor {
  readonly #runs: TraceRuns;
  readonly #models = new Set<string>();
  // Unrecognized spans are skipped. Their children attach to the nearest forwarded ancestor.
  readonly #skipped = new Map<string, string | undefined>();
  readonly #scopes?: readonly string[];

  constructor(options: ProcessorOptions) {
    this.#runs = new TraceRuns(options, options.framework ?? "opentelemetry");
    this.#scopes = options.scopes;
  }

  #accepts(span: ObservedSpan) {
    if (!this.#scopes) return true;
    const scope = span.instrumentationScope?.name ?? span.instrumentationLibrary?.name ?? "";
    return this.#scopes.some(p => scope === p || scope.startsWith(p + "."));
  }

  onStart(span: ObservedSpan) {
    const attrs = span.attributes;
    const { traceId, spanId } = span.spanContext();
    const parentSpan = span.parentSpanContext?.spanId ?? span.parentSpanId;
    const id = traceId + "/" + spanId;
    let parent = parentSpan && traceId + "/" + parentSpan;
    if (parent && this.#skipped.has(parent)) parent = this.#skipped.get(parent);
    const found = this.#accepts(span) ? classify(span) : undefined;
    if (!found) {
      this.#skipped.set(id, parent);
      return;
    }
    const [kind, target] = found;
    const label = kind === "generation" ? text(attrs["gen_ai.request.model"], attrs["llm.model_name"], target) :
      kind === "tool" ? text(attrs["gen_ai.tool.name"], attrs["tool.name"], target) :
      text(attrs["gen_ai.agent.name"], attrs["gen_ai.workflow.name"], target, attrs["gen_ai.operation.name"]);
    const run = this.#runs.start(id, parent, label ?? kind, kind,
      attrs["gen_ai.input.messages"] ?? attrs["gen_ai.tool.call.arguments"] ?? attrs["input.value"], {
        "otel.trace_id": traceId, "otel.span_id": spanId,
        "gen_ai.provider.name": text(attrs["gen_ai.provider.name"], attrs["llm.provider"]),
        ...batchAttributes({
          batch_id: attrs["runflag.batch.id"], batch_item_id: attrs["runflag.batch.item_id"],
          batch_size: attrs["runflag.batch.size"], batch_attempt: attrs["runflag.batch.attempt"],
        }),
      }, {
        sessionId: text(attrs["session.id"], attrs["gen_ai.conversation.id"]),
        userId: text(attrs["user.id"]),
      });
    if (run && kind === "generation") this.#models.add(id);
  }

  onEnd(span: ObservedSpan) {
    const { traceId, spanId } = span.spanContext();
    const id = traceId + "/" + spanId;
    if (this.#skipped.delete(id)) return;
    const run = this.#runs.get(id);
    const model = this.#models.delete(id);
    if (!run) return;
    const attrs = span.attributes;
    // Vercel repeats totals on the agent. Only bill generation spans.
    if (model) {
      const input = tokens(attrs["gen_ai.usage.input_tokens"] ?? attrs["llm.token_count.prompt"]);
      const output = tokens(attrs["gen_ai.usage.output_tokens"] ?? attrs["llm.token_count.completion"]);
      if (input !== undefined || output !== undefined) run.usage(input ?? 0, output ?? 0);
    }
    if (span.status.code === 2) this.#runs.fail(id, new Error(span.status.message || "AI operation failed"));
    else this.#runs.finish(id,
      attrs["gen_ai.output.messages"] ?? attrs["gen_ai.tool.call.result"] ?? attrs["output.value"],
      model ? { "gen_ai.response.model": text(attrs["gen_ai.response.model"]) } : {});
  }

  forceFlush() { return this.#runs.flush(); }
  shutdown() { this.#models.clear(); this.#skipped.clear(); return this.#runs.close(); }
}
