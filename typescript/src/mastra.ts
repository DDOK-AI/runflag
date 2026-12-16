import type { AnyExportedSpan, ObservabilityExporter, TracingEvent } from "@mastra/core/observability";
import type { Kind } from "./index.js";
import { batchAttributes } from "./batch.js";
import { object, text, TraceRuns, type TraceOptions } from "./tracing.js";

export type MastraOptions = Omit<TraceOptions, "parent">;

const kinds: Record<string, Kind> = {
  agent_run: "agent",
  model_inference: "generation",
  tool_call: "tool", mcp_tool_call: "tool", client_tool_call: "tool", provider_tool_call: "tool",
  rag_embedding: "generation", rag_vector_operation: "retriever",
};
// Streaming chunks arrive as one span each. They add volume, not structure.
const skipped = new Set(["model_chunk"]);

function count(n: unknown) {
  return typeof n === "number" && Number.isSafeInteger(n) && n >= 0 ? n : undefined;
}

/**
 * Mastra observability exporter. Pass it once in the Mastra config:
 * `new Observability({ configs: { default: { serviceName, exporters: [new RunFlagExporter(...)] } } })`.
 */
export class RunFlagExporter implements ObservabilityExporter {
  readonly name = "runflag";
  readonly #runs: TraceRuns;
  // Skipped spans pass their children up to the nearest forwarded ancestor.
  readonly #skipped = new Map<string, string | undefined>();
  readonly #parents = new Map<string, string | undefined>();
  readonly #types = new Map<string, string>();
  // Generations whose inference calls already reported tokens.
  readonly #billed = new Set<string>();
  #closed = false;

  constructor(options: MastraOptions) {
    if ("parent" in options && options.parent) throw new TypeError("The exporter starts its own traces");
    this.#runs = new TraceRuns(options, "mastra");
  }

  async exportTracingEvent(event: TracingEvent) {
    const span = event.exportedSpan;
    if (event.type === "span_started") this.#start(span);
    else if (event.type === "span_ended") this.#end(span);
  }

  #key(span: { traceId: string }, id?: string) { return id && span.traceId + "/" + id; }

  #start(span: AnyExportedSpan) {
    if (this.#closed || span.isEvent) return;
    const id = this.#key(span, span.id)!;
    let parent = this.#key(span, span.parentSpanId);
    if (parent && this.#skipped.has(parent)) parent = this.#skipped.get(parent);
    if (skipped.has(span.type)) {
      this.#skipped.set(id, parent);
      return;
    }
    const attrs = object(span.attributes);
    const metadata = object(span.metadata);
    const kind = kinds[span.type] ?? "chain";
    const name = kind === "tool" ? text(span.entityName, span.name) :
      kind === "generation" ? text(attrs.model, span.name) :
      kind === "agent" ? text(span.entityName, span.name) : text(span.name);
    const run = this.#runs.start(id, parent, name ?? span.type, kind, span.input, {
      ...batchAttributes(metadata),
      "mastra.span_type": span.type,
      "gen_ai.provider.name": text(attrs.provider),
      "gen_ai.tool.call.id": kind === "tool" ? text(attrs.toolCallId) : undefined,
    }, {
      sessionId: text(metadata.session_id, metadata.threadId, attrs.conversationId),
      userId: text(metadata.user_id, metadata.resourceId),
    });
    if (!run) return;
    this.#parents.set(id, parent);
    this.#types.set(id, span.type);
  }

  #end(span: AnyExportedSpan) {
    if (span.isEvent) return;
    const id = this.#key(span, span.id)!;
    if (this.#skipped.delete(id)) return;
    const run = this.#runs.get(id);
    const type = this.#types.get(id);
    const parent = this.#parents.get(id);
    this.#types.delete(id);
    this.#parents.delete(id);
    if (!run) return;
    const attrs = object(span.attributes);
    const usage = object(attrs.usage);
    const input = count(usage.inputTokens);
    const output = count(usage.outputTokens);
    const tokens = input !== undefined || output !== undefined;
    const final: Record<string, unknown> = {};
    if (type === "model_inference" || type === "rag_embedding") {
      if (tokens) {
        run.usage(input ?? 0, output ?? 0);
        // Step and generation spans repeat these tokens. Mark the generation as billed.
        for (let p = parent; p; p = this.#parents.get(p)) {
          if (this.#types.get(p) === "model_generation") { this.#billed.add(p); break; }
        }
      }
      final["gen_ai.request.model"] = text(attrs.model);
      final["gen_ai.response.model"] = text(attrs.responseModel, attrs.model);
      final["gen_ai.response.finish_reasons"] = text(attrs.finishReason);
    } else if (type === "model_generation") {
      // Versions without inference spans report tokens on the generation only.
      if (tokens && !this.#billed.has(id)) run.usage(input ?? 0, output ?? 0);
      this.#billed.delete(id);
      final["gen_ai.request.model"] = text(attrs.model);
    }
    const error = object(span.errorInfo);
    if (span.errorInfo) {
      this.#runs.fail(id, new Error(text(error.message) ?? "Mastra operation failed"));
      return;
    }
    this.#runs.finish(id, span.output, final);
  }

  /** Wait for queued deliveries and surface export errors. */
  async flush() { await this.#runs.flush(); }
  async shutdown() {
    this.#closed = true;
    this.#skipped.clear();
    await this.#runs.close();
  }
}

/** Create the exporter to pass to Mastra's `Observability` config. */
export function createExporter(options: MastraOptions) {
  return new RunFlagExporter(options);
}
