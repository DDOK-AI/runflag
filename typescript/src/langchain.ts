import { BaseCallbackHandler } from "@langchain/core/callbacks/base";
import { getContextVariable, registerConfigureHook, setContextVariable } from "@langchain/core/context";
import { type Attributes, type Kind } from "./index.js";
import { object, text, TraceRuns, type TraceOptions } from "./tracing.js";
import { batchAttributes, batchConfigs, type BatchOptions } from "./batch.js";

export interface CallbackOptions extends TraceOptions {
  framework?: "langchain" | "langgraph" | "deepagents";
}

function label(serialized: unknown, runName?: string) {
  const { id, name } = object(serialized);
  return text(runName, name, Array.isArray(id) && id.at(-1));
}

function graph(metadata?: Attributes) {
  const step = metadata?.langgraph_step;
  return {
    ...batchAttributes(metadata),
    langgraph_node: text(metadata?.langgraph_node),
    langgraph_step: Number.isSafeInteger(step) ? step : undefined,
  };
}

/** Pass this handler once at the root of invoke(), stream(), or withConfig(). */
export class CallbackHandler extends BaseCallbackHandler {
  readonly name = "RunFlag";
  readonly #runs: TraceRuns;

  constructor(options: CallbackOptions) {
    super();
    // Run callbacks in submission order. Only enqueue OTLP here, never wait on HTTP.
    this.awaitHandlers = true;
    this.#runs = new TraceRuns(options, options.framework ?? "langchain");
  }

  copy() { return this; }
  /** Pair one stable (opaque) item ID with each input, in input order. */
  batchConfigs(batchId: string, ids: readonly (string | number)[], options?: BatchOptions) {
    return batchConfigs(batchId, ids, options).map(config => ({ ...config, callbacks: [this as CallbackHandler] }));
  }
  flush() { return this.#runs.flush(); }
  getTraceId(runId: string) { return this.#runs.get(runId)?.traceId; }
  protected stop() { return this.#runs.close(); }

  // An explicit handler always keeps the identity supplied by its caller.
  protected identity(_metadata?: Attributes): { sessionId?: string; userId?: string } | undefined {
    return undefined;
  }

  // Runtime CallbackManager dispatch order (parentRunId precedes tags).
  handleChainStart(chain: unknown, input: unknown, id: string, parent?: string, _tags?: string[],
    metadata?: Attributes, runType?: string, runName?: string) {
    const kind: Kind = !parent || runType === "agent" ? "agent" : "chain";
    this.#runs.start(id, parent, label(chain, runName) ?? text(metadata?.langgraph_node) ?? kind,
      kind, input, { ...graph(metadata), "langchain.run_type": runType }, this.identity(metadata));
  }

  handleLLMStart(model: unknown, prompts: unknown, id: string, parent?: string, extra?: Attributes,
    _tags?: string[], metadata?: Attributes, runName?: string) {
    const params = object(extra?.invocation_params);
    const name = text(metadata?.ls_model_name, params.model, params.model_name, label(model, runName)) ?? "LLM";
    this.#runs.start(id, parent, name, "generation", prompts, {
      ...graph(metadata), "gen_ai.provider.name": text(metadata?.ls_provider),
    }, this.identity(metadata));
  }

  handleChatModelStart = this.handleLLMStart;

  handleToolStart(tool: unknown, input: string, id: string, parent?: string, _tags?: string[],
    metadata?: Attributes, name?: string, callId?: string) {
    this.#runs.start(id, parent, label(tool, name) ?? "Tool", "tool", input,
      { ...graph(metadata), "gen_ai.tool.call.id": callId }, this.identity(metadata));
  }

  handleRetrieverStart(retriever: unknown, input: string, id: string, parent?: string,
    _tags?: string[], metadata?: Attributes, name?: string) {
    this.#runs.start(id, parent, label(retriever, name) ?? "Retriever", "retriever", input,
      graph(metadata), this.identity(metadata));
  }

  handleLLMNewToken(token: string, _index: unknown, id: string) {
    this.#runs.event(id, "llm.stream", token, true);
  }
  handleToolEvent(chunk: unknown, id: string) { this.#runs.event(id, "tool.stream", chunk, true); }
  handleAgentAction(action: unknown, id: string) { this.#runs.event(id, "agent.action", action); }
  handleAgentEnd(output: unknown, id: string) { this.#runs.event(id, "agent.finish", output); }
  handleCustomEvent(name: string, data: unknown, id: string) { this.#runs.event(id, name, data); }

  handleChainEnd(output: unknown, id: string) { this.#runs.finish(id, output); }
  handleLLMEnd = this.handleChainEnd;
  handleToolEnd = this.handleChainEnd;
  handleRetrieverEnd = this.handleChainEnd;

  handleChainError(error: unknown, id: string) { this.#runs.fail(id, error); }
  handleLLMError = this.handleChainError;
  handleToolError = this.handleChainError;
  handleRetrieverError = this.handleChainError;
}

/** Returns a scoped handler. No global hooks or process-wide side effects. */
export function register(options: CallbackOptions) {
  return new CallbackHandler(options);
}

export type GlobalOptions = Omit<CallbackOptions, "parent">;
const contextVar = "runflag:langchain:global:v1";
let active: GlobalHandler | undefined;

class GlobalHandler extends CallbackHandler {
  readonly #options: GlobalOptions;
  #closing?: Promise<void>;

  constructor(options: GlobalOptions) {
    super(options);
    this.#options = { ...options };
  }

  matches(options: GlobalOptions) {
    const current = this.#options;
    return current.client === options.client && current.sessionId === options.sessionId &&
      current.userId === options.userId && current.framework === options.framework &&
      current.harness === options.harness && current.captureContent === options.captureContent;
  }

  protected override identity(metadata?: Attributes) {
    return { sessionId: text(metadata?.session_id), userId: text(metadata?.user_id) };
  }

  close() {
    if (this.#closing) return this.#closing;
    if (active === this) active = undefined;
    // LangChain retains the configure hook. Null makes it inert and marks it as installed.
    if (getContextVariable(contextVar) === this) setContextVariable(contextVar, null);
    // Contexts created before close() may still hold this object. Disable it everywhere.
    return this.#closing = this.stop();
  }
}

/** Register during worker startup, before creating servers or starting async jobs. */
export function registerGlobal(options: GlobalOptions) {
  if ("parent" in options && options.parent) throw new TypeError("Use register() for an existing parent span");
  if (active && !active.matches(options)) {
    throw new Error("Global tracing is already configured. Close the previous registration first.");
  }
  const handler = active ?? new GlobalHandler(options);
  const current = getContextVariable<GlobalHandler | null>(contextVar);
  if (current === undefined) registerConfigureHook({ contextVar, inheritable: true });
  if (current !== handler) setContextVariable(contextVar, handler);
  active = handler;
  return handler;
}
