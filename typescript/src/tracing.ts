import { Client, type Attributes, type Kind, type RecordingSpan, type Span } from "./index.js";

export interface TraceOptions {
  sessionId: string;
  userId: string;
  harness?: string;
  client?: Client;
  parent?: Span;
  /** Prompts, results, stream content and exception messages stay private unless explicitly enabled. */
  captureContent?: boolean;
}

export const object = (x: unknown): Attributes =>
  x && typeof x === "object" ? x as Attributes : {};

export function text(...values: unknown[]): string | undefined {
  return values.find((v): v is string => typeof v === "string" && !!v.trim())?.slice(0, 256);
}

function snapshot(data: unknown) {
  try {
    const s = JSON.stringify(data, (_, v) => typeof v === "bigint" ? String(v) : v);
    if (!s) return;
    if (s.length > 32_768) return s.slice(0, 32_768) + "…";
    return JSON.parse(s) as unknown;
  } catch {
    return "[unserializable]";
  }
}

function usage(source: Attributes) {
  const read = (...keys: string[]) => {
    for (const key of keys) {
      const value = source[key];
      if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return value;
    }
  };
  const input = read("input_tokens", "prompt_tokens", "promptTokens", "inputTokens", "promptTokenCount");
  const output = read("output_tokens", "completion_tokens", "completionTokens", "outputTokens", "candidatesTokenCount");
  if (input !== undefined || output !== undefined) return [input ?? 0, output ?? 0] as const;
}

function modelResult(span: RecordingSpan, result: unknown) {
  const r = object(result);
  const first = Array.isArray(r.generations) ? object(r.generations[0]?.[0]) : r;
  const message = object(first.message);
  const response = object(message.response_metadata);
  const info = object(r.llmOutput);
  const raw = Array.isArray(r.raw) ? object(r.raw.at(-1)?.raw) : object(r.raw);
  const options = object(message.options);
  for (const candidate of [info.tokenUsage, info.usage, message.usage_metadata, response.tokenUsage,
    response.usage, raw.usage, options.usage, info, raw]) {
    const tokens = usage(object(candidate));
    if (tokens) {
      span.usage(...tokens);
      break;
    }
  }
  return {
    "gen_ai.response.model": text(response.model_name, response.model, info.modelName, raw.model),
    "gen_ai.response.finish_reasons": text(response.finish_reason, object(first.generationInfo).finish_reason),
  };
}

type Identity = Pick<TraceOptions, "sessionId" | "userId">;

interface Run {
  identity: Identity;
  batch: Attributes;
  span: RecordingSpan;
  kind: Kind;
  name: string;
  parentId?: string;
  lastStream?: number;
}

/** Callbacks update run state synchronously. The HTTP queue never gates model/tool execution. */
export class TraceRuns {
  readonly #runs = new Map<string, Run>();
  readonly #pending = new Set<Promise<void>>();
  readonly #client: Client;
  readonly #options: TraceOptions;
  readonly #framework: string;
  #failure?: Error;
  #closed = false;

  constructor(options: TraceOptions, framework: string) {
    this.#options = { ...options };
    this.#framework = framework;
    this.#client = options.client ?? new Client();
    if (!options.sessionId?.trim() || !options.userId?.trim() || !(options.harness ?? framework).trim()) {
      throw new TypeError("sessionId, userId and harness must be nonempty strings");
    }
  }

  private track(promise: Promise<void>) {
    this.#pending.add(promise);
    promise.catch(error => { this.#failure ??= error; }).finally(() => this.#pending.delete(promise));
  }

  async flush() {
    await Promise.resolve(); // LlamaIndex delivers its callbacks in microtasks.
    while (this.#pending.size) await Promise.allSettled([...this.#pending]);
    if (this.#failure) {
      const failure = this.#failure;
      this.#failure = undefined;
      throw failure;
    }
  }

  get(id: string) { return this.#runs.get(id)?.span; }

  close() {
    this.#closed = true;
    this.cancelChildren();
    return this.flush();
  }

  start(id: string, parentId: string | undefined, name: string, kind: Kind, input?: unknown,
    extra?: Attributes, overrides?: Partial<Identity>) {
    if (this.#closed || this.#runs.has(id)) return;
    const opts = this.#options;
    // Deep Agents hands its delegate to the task tool as a chain run.
    const parent = parentId ? this.#runs.get(parentId) : undefined;
    if (this.#framework === "deepagents" && kind === "chain" && parent &&
        parent.kind === "tool" && parent.name === "task") kind = "agent";
    const identity = parent?.identity ?? {
      sessionId: overrides?.sessionId ?? opts.sessionId,
      userId: overrides?.userId ?? opts.userId,
    };
    const batch = parent?.batch ?? Object.fromEntries(
      Object.entries(extra ?? {}).filter(([key]) => key.startsWith("runflag.batch.")),
    );
    const span = this.#client.startSpan(name, {
      ...identity, harness: opts.harness ?? this.#framework, kind,
      parent: parent?.span ?? opts.parent,
      input: opts.captureContent ? snapshot(input) : undefined,
      attributes: { "coding_agent.framework": this.#framework, "coding_agent.run_id": id, ...extra, ...batch },
    });
    this.#runs.set(id, { span, name, kind, parentId, identity, batch });
    this.track(span.started);
    return span;
  }

  event(id: string, name: string, value?: unknown, streaming = false) {
    const run = this.#runs.get(id);
    if (!run) return;
    if (streaming) {
      const now = Date.now();
      if (run.lastStream !== undefined && now - run.lastStream < 500) return;
      run.lastStream = now;
    }
    this.track(run.span.log(name, this.#options.captureContent ? { value: snapshot(value) } : {}));
  }

  finish(id: string, output?: unknown, final?: Attributes) {
    const run = this.#runs.get(id);
    if (!run) return;
    this.#runs.delete(id);
    const attrs = run.kind === "generation" ? modelResult(run.span, output) : {};
    this.track(run.span.end(this.#options.captureContent ? snapshot(output) : undefined, { ...attrs, ...final }));
  }

  fail(id: string, failure: unknown) {
    const run = this.#runs.get(id);
    if (!run) return;
    this.#runs.delete(id);
    this.cancelChildren(id, failure);
    let error = failure;
    if (!this.#options.captureContent) {
      const redacted = new Error("Framework operation failed");
      if (failure instanceof Error) redacted.name = failure.name;
      error = redacted;
    }
    this.track(run.span.fail(error));
  }

  cancelChildren(parentId?: string, error: unknown = new Error("No matching end callback")) {
    for (const [id, run] of this.#runs) {
      if (parentId === undefined || run.parentId === parentId) this.fail(id, error);
    }
  }
}
