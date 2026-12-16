import { AsyncLocalStorage } from "node:async_hooks";
import { randomUUID } from "node:crypto";
import { Settings, type CallbackManager, type EventCaller, type LlamaIndexEventMaps } from "@llamaindex/core/global";
import { type Kind, type Span } from "./index.js";
import { object, text, TraceRuns, type TraceOptions } from "./tracing.js";

export interface LlamaIndexOptions extends TraceOptions {
  framework?: "llamaindex";
  manager?: CallbackManager;
  /** Ignore calls outside this tracker's trace() scope on a shared callback manager. */
  scoped?: boolean;
}

const scope = new AsyncLocalStorage<{ runs: TraceRuns; id: string }>();
type EventName = keyof LlamaIndexEventMaps;

/** Subscribe to LlamaIndex events without replacing existing callback handlers. */
export function register(options: LlamaIndexOptions) {
  const manager = options.manager ?? Settings.callbackManager;
  const runs = new TraceRuns(options, "llamaindex");
  const remove: (() => void)[] = [];
  const callers = new WeakMap<EventCaller, Set<string>>();
  let closed = false;

  function on<K extends EventName>(name: K, fn: (detail: LlamaIndexEventMaps[K], reason: EventCaller | null) => void) {
    const listen: Parameters<typeof manager.on<K>>[1] = ({ detail, reason }) => {
      const context = scope.getStore();
      if (closed || (context ? context.runs !== runs : options.scoped)) return;
      fn(detail, reason);
    };
    manager.on(name, listen);
    remove.push(() => manager.off(name, listen));
  }

  function parent(reason: EventCaller | null) {
    for (let p = reason; p; p = p.parent) {
      const ids = callers.get(p);
      if (!ids) continue;
      const live = [...ids].filter(id => runs.get(id));
      if (live.length === 1) return live[0];
    }
    return scope.getStore()?.id;
  }

  function begin(id: string, reason: EventCaller | null, label: string, kind: Kind, input?: unknown) {
    runs.start(id, parent(reason), label, kind, input);
    if (reason && (kind === "agent" || kind === "chain")) {
      if (!callers.has(reason)) callers.set(reason, new Set());
      callers.get(reason)!.add(id);
    }
  }

  function finish(id: string, reason: EventCaller | null, result?: unknown) {
    if (reason) callers.get(reason)?.delete(id);
    runs.finish(id, result);
  }

  on("query-start", ({ id, query }, reason) => begin(id, reason, "Query", "chain", query));
  on("query-end", ({ id, response }, reason) => finish(id, reason, response));
  on("retrieve-start", ({ id, query }, reason) => begin(id, reason, "Retrieve", "retriever", query));
  on("retrieve-end", ({ id, nodes }, reason) => finish(id, reason, nodes));
  on("synthesize-start", ({ id, query }, reason) => begin(id, reason, "Synthesize", "chain", query));
  on("synthesize-end", ({ id, response }, reason) => finish(id, reason, response));
  on("llm-start", ({ id, messages }, reason) => {
    const model = text(object(object(reason?.caller).metadata).model);
    begin(id, reason, model ?? "LLM", "generation", messages);
  });
  on("llm-end", ({ id, response }, reason) => finish(id, reason, response));
  on("llm-stream", ({ id, chunk }) => runs.event(id, "llm.stream", chunk.delta, true));
  on("llm-tool-call", ({ toolCall }, reason) => begin(toolCall.id, reason, toolCall.name, "tool", toolCall.input));
  on("llm-tool-result", ({ toolCall, toolResult }, reason) => {
    if (toolResult.isError) runs.fail(toolCall.id, new Error(String(toolResult.output)));
    else finish(toolCall.id, reason, toolResult.output);
  });
  on("agent-start", ({ startStep }, reason) => {
    // A multi-step agent emits an end event only for its final step.
    if (startStep.prevStep) finish(startStep.prevStep.id, reason);
    begin(startStep.id, reason, "Agent step", "agent");
  });
  on("agent-end", ({ endStep }, reason) => finish(endStep.id, reason));

  return {
    async trace<T>(name: string, work: (span: Span) => T | Promise<T>): Promise<T> {
      if (closed) throw new Error("Tracker is unregistered");
      const id = randomUUID();
      const outer = scope.getStore();
      const span = runs.start(id, outer?.runs === runs ? outer.id : undefined, name, "agent")!;
      return scope.run({ runs, id }, async () => {
        try {
          const result = await work(span);
          await Promise.resolve();
          runs.cancelChildren(id);
          runs.finish(id, result);
          return result;
        } catch (error) {
          await Promise.resolve();
          runs.fail(id, error);
          throw error;
        }
      });
    },
    flush: () => runs.flush(),
    unregister() {
      if (closed) return;
      closed = true;
      for (const off of remove) off();
      runs.cancelChildren();
    },
  };
}
