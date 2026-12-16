import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { request as httpsRequest } from "node:https";
import { setTimeout as delay } from "node:timers/promises";

export interface ClientOptions {
  resourceAttributes?: Attributes;
  endpoint?: string;
  apiKey?: string;
  caFile?: string;
  timeoutMs?: number;
  retries?: number;
}

export type Attributes = Record<string, unknown>;
export interface SpanOptions {
  input?: unknown;
  attributes?: Attributes;
}
export interface TurnOptions extends SpanOptions {
  sessionId: string;
  userId: string;
  harness?: string;
}
export type Work<T> = (span: Span) => T | Promise<T>;
export type Kind = "agent" | "tool" | "generation" | "chain" | "retriever";
type Send = (span: Attributes) => Promise<void>;

export class ExportError extends Error {}

function value(item: unknown) {
  if (typeof item === "boolean") return { boolValue: item };
  if (typeof item === "number") {
    if (!Number.isFinite(item)) throw new TypeError("Expected a finite attribute");
    return Number.isSafeInteger(item) ? { intValue: String(item) } : { doubleValue: item };
  }
  return { stringValue: typeof item === "string" ? item : JSON.stringify(item) };
}

function attributes(fields: Attributes) {
  return Object.entries(fields)
    .filter(([, field]) => field !== undefined)
    .map(([key, field]) => ({ key, value: value(field) }));
}

const origin = BigInt(Date.now()) * 1_000_000n - process.hrtime.bigint();
const now = () => String(origin + process.hrtime.bigint());

function event(name: string, fields: Attributes) {
  return { name, attributes: attributes(fields), timeUnixNano: now() };
}

/** Post the start, each event and the final update directly to the remote collector. */
export class Client {
  readonly #resource: Attributes;
  readonly #endpoint: URL;
  readonly #key: string;
  readonly #ca?: Buffer;
  readonly #timeout: number;
  readonly #retries: number;
  #inFlight = 0;
  readonly #waiting = new Set<() => void>();

  constructor(options: ClientOptions = {}) {
    this.#resource = {
      "runflag.skill.name": process.env.RUNFLAG_SKILL_NAME,
      "runflag.skill.version": process.env.RUNFLAG_SKILL_VERSION,
      "vcs.repository.name": process.env.RUNFLAG_GIT_REPO,
      "vcs.ref.head.revision": process.env.RUNFLAG_GIT_COMMIT,
      "vcs.provider.name": process.env.RUNFLAG_GIT_PROVIDER,
      ...options.resourceAttributes,
    };
    const url = new URL(options.endpoint ?? process.env.RUNFLAG_ENDPOINT ?? "");
    const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    if (url.protocol !== "https:" && !(loopback && url.protocol === "http:")) {
      throw new Error("Remote telemetry requires HTTPS");
    }
    if (url.username || url.password || url.search || url.hash) {
      throw new Error("A collector base URL is required");
    }
    url.pathname = url.pathname.replace(/\/+$/, "").replace(/\/v1\/traces$/, "") + "/v1/traces";
    this.#endpoint = url;
    this.#key = options.apiKey ?? process.env.RUNFLAG_API_KEY ?? "";
    if (!this.#key) throw new Error("Set RUNFLAG_API_KEY or pass apiKey");
    const caFile = options.caFile ?? process.env.RUNFLAG_CA_FILE;
    if (caFile) this.#ca = readFileSync(caFile);
    this.#timeout = options.timeoutMs ?? 5000;
    this.#retries = options.retries ?? 2;
    if (
      !Number.isSafeInteger(this.#retries) ||
      this.#retries < 0 ||
      !Number.isFinite(this.#timeout) ||
      this.#timeout <= 0
    ) {
      throw new RangeError("timeoutMs must be positive and retries a nonnegative integer");
    }
  }

  // Framework callbacks finish independently of HTTP. A large batch must not
  // open one socket per item or start request timeouts while waiting in line.
  async #post(body: string): Promise<number> {
    if (this.#inFlight >= 24) await new Promise<void>(ready => this.#waiting.add(ready));
    else ++this.#inFlight;
    try {
      return await this.#request(body);
    } finally {
      const next = this.#waiting.values().next().value;
      if (next) {
        this.#waiting.delete(next);
        next();
      } else --this.#inFlight;
    }
  }

  #request(body: string): Promise<number> {
    const request = this.#endpoint.protocol === "https:" ? httpsRequest : httpRequest;
    return new Promise((resolve, reject) => {
      const req = request(
        this.#endpoint,
        {
          method: "POST",
          ca: this.#ca,
          signal: AbortSignal.timeout(this.#timeout),
          headers: {
            "Content-Type": "application/json",
            "Content-Length": Buffer.byteLength(body),
            Authorization: "Bearer " + this.#key,
          },
        },
        (response) => {
          response.on("error", reject);
          response.on("end", () => resolve(response.statusCode ?? 0));
          response.resume();
        },
      );
      req.on("error", reject);
      req.end(body);
    });
  }

  async #send(span: Attributes, harness: string): Promise<void> {
    const body = JSON.stringify({
      resourceSpans: [
        {
          resource: {
            attributes: attributes({ ...this.#resource, "service.name": harness, "telemetry.sdk.language": "nodejs" }),
          },
          scopeSpans: [{ scope: { name: "runflag", version: "1.5.1" }, spans: [span] }],
        },
      ],
    });
    for (let attempt = 0; ; attempt++) {
      let status: number;
      try {
        status = await this.#post(body);
      } catch (cause) {
        if (attempt >= this.#retries) throw new ExportError("Collector unavailable", { cause });
        status = 0;
      }
      if (status >= 200 && status < 300) return;
      if (attempt >= this.#retries || ![0, 408, 429, 500, 502, 503, 504].includes(status)) {
        throw new ExportError("Collector returned HTTP " + status);
      }
      await delay(Math.min(100 * 2 ** attempt, 2000));
    }
  }

  startSpan(name: string, options: TurnOptions & { kind?: Kind; parent?: Span }): RecordingSpan {
    const harness = options.harness ?? "typescript";
    if (!options.sessionId?.trim() || !options.userId?.trim() || !harness.trim()) {
      throw new TypeError("sessionId, userId and harness must be nonempty strings");
    }
    const identity = {
      "langfuse.session.id": options.sessionId,
      "langfuse.user.id": options.userId,
      "langfuse.trace.metadata.agent": harness,
    };
    return open((span) => this.#send(span, harness), identity, name, options.kind ?? "agent", options, options.parent);
  }

  async turn<T>(name: string, options: TurnOptions, work: Work<T>): Promise<T> {
    return run(this.startSpan(name, options), work);
  }
}

/** Operations inside a turn. Await each log and child before leaving the callback. */
export interface Span {
  readonly traceId: string;
  readonly spanId: string;
  log(name: string, fields?: Attributes): Promise<void>;
  usage(inputTokens: number, outputTokens: number): void;
  tool<T>(name: string, work: Work<T>, options?: SpanOptions): Promise<T>;
  model<T>(name: string, work: Work<T>, options?: SpanOptions): Promise<T>;
  subagent<T>(name: string, work: Work<T>, options?: SpanOptions): Promise<T>;
}

export interface RecordingSpan extends Span {
  readonly started: Promise<void>;
  end(output?: unknown, attributes?: Attributes): Promise<void>;
  fail(error: unknown): Promise<void>;
}

function open(
  send: Send,
  identity: Attributes,
  name: string,
  kind: Kind,
  options: SpanOptions,
  parent?: Span,
): RecordingSpan {
  if (!name.trim()) throw new TypeError("Span name is required");
  const traceId = parent?.traceId ?? randomBytes(16).toString("hex");
  const spanId = randomBytes(8).toString("hex");
  const startTimeUnixNano = now();
  const fields: Attributes = {
    ...options.attributes,
    ...identity,
    "langfuse.observation.type": kind,
    "gen_ai.operation.name": {
      agent: "invoke_agent", generation: "chat", tool: "execute_tool", chain: "chain", retriever: "retrieval"
    }[kind],
    "coding_agent.live": true,
    "coding_agent.input": JSON.stringify(options.input),
  };
  if (kind === "generation") fields["gen_ai.request.model"] = name;
  if (kind === "tool") fields["gen_ai.tool.name"] = name;
  let sequence = 0;
  let closed = false;
  let queue = Promise.resolve();
  function checkOpen() {
    if (closed) throw new Error("Span has finished");
  }

  function emit(done: boolean, update: Attributes = {}) {
    checkOpen();
    const snapshot = {
      name,
      traceId,
      spanId,
      parentSpanId: parent?.spanId,
      startTimeUnixNano,
      endTimeUnixNano: done ? now() : undefined,
      attributes: attributes({
        ...fields,
        "coding_agent.sequence": ++sequence,
        "coding_agent.timing.has_end": done,
        "langfuse.trace.metadata.complete": parent ? undefined : done,
      }),
      ...update,
    };
    closed = done;
    // A failed event must not permanently strand the terminal update.
    const result = queue.then(() => send(snapshot));
    queue = result.catch(() => {});
    return result;
  }

  const span: RecordingSpan = {
    traceId,
    spanId,
    started: emit(false),
    end(output, attrs = {}) {
      Object.assign(fields, attrs);
      fields["coding_agent.output"] = JSON.stringify(output);
      return emit(true, { status: { code: 1 } });
    },
    fail(error) {
      const type = error instanceof Error ? error.name : typeof error;
      const message = error instanceof Error ? error.message : String(error);
      return emit(true, {
        status: { code: 2, message },
        events: [event("exception", { "exception.type": type, "exception.message": message })],
      });
    },
    log(label, attrs = {}) {
      return emit(false, { events: [event(label, attrs)] });
    },
    usage(inputTokens, outputTokens) {
      checkOpen();
      if (![inputTokens, outputTokens].every((n) => Number.isSafeInteger(n) && n >= 0)) {
        throw new TypeError("Token usage must be a nonnegative integer");
      }
      fields["gen_ai.usage.input_tokens"] = inputTokens;
      fields["gen_ai.usage.output_tokens"] = outputTokens;
    },
    tool(label, callback, childOptions = {}) {
      checkOpen();
      return run(open(send, identity, label, "tool", childOptions, span), callback);
    },
    model(label, callback, childOptions = {}) {
      checkOpen();
      return run(open(send, identity, label, "generation", childOptions, span), callback);
    },
    subagent(label, callback, childOptions = {}) {
      checkOpen();
      return run(open(send, identity, "Subagent: " + label, "agent", childOptions, span), callback);
    },
  };

  return span;
}

async function run<T>(span: RecordingSpan, work: Work<T>): Promise<T> {
  await span.started;
  let output: T;
  let sent: Promise<void>;
  try {
    output = await work(span);
    sent = span.end(output);
  } catch (error) {
    await span.fail(error).catch(() => {});
    throw error;
  }
  await sent;
  return output;
}

export interface ProviderBatchOptions {
  /** RunFlag batch ID for the results. Defaults to the provider's batch ID. */
  batchId?: string;
  label?: string;
  sessionId?: string;
  userId?: string;
  /** Keep response text, subject to the collector's OTLP privacy mode. Default false. */
  captureContent?: boolean;
  endpoint?: string;
  apiKey?: string;
  caFile?: string;
  timeoutMs?: number;
  retries?: number;
}

export interface ProviderBatchRegistration {
  id: number;
  batch_id: string;
  harness: string;
  status: string;
  existing: boolean;
}

/** Ask the collector to follow an OpenAI or Anthropic Batch API job and file each result as a batch task. */
export async function trackProviderBatch(
  provider: "openai" | "anthropic",
  providerBatchId: string,
  options: ProviderBatchOptions = {},
): Promise<ProviderBatchRegistration> {
  if (provider !== "openai" && provider !== "anthropic") throw new TypeError("provider must be openai or anthropic");
  if (typeof providerBatchId !== "string" || !providerBatchId.trim()) throw new TypeError("providerBatchId is required");
  const url = new URL(options.endpoint ?? process.env.RUNFLAG_ENDPOINT ?? "");
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol !== "https:" && !(loopback && url.protocol === "http:")) throw new Error("Remote telemetry requires HTTPS");
  if (url.username || url.password || url.search || url.hash) throw new Error("A collector base URL is required");
  url.pathname = url.pathname.replace(/\/+$/, "").replace(/\/v1\/traces$/, "") + "/api/provider-batches/register";
  const key = options.apiKey ?? process.env.RUNFLAG_API_KEY ?? "";
  if (!key) throw new Error("Set RUNFLAG_API_KEY or pass apiKey");
  const caFile = options.caFile ?? process.env.RUNFLAG_CA_FILE;
  const ca = caFile ? readFileSync(caFile) : undefined;
  const timeout = options.timeoutMs ?? 5000;
  const retries = options.retries ?? 2;
  const body = JSON.stringify({
    provider,
    provider_batch_id: providerBatchId,
    capture_content: options.captureContent ?? false,
    batch_id: options.batchId,
    label: options.label,
    session_id: options.sessionId,
    user_id: options.userId,
  });
  const send = () => new Promise<[number, string]>((resolve, reject) => {
    const req = (url.protocol === "https:" ? httpsRequest : httpRequest)(url, {
      method: "POST",
      ca,
      signal: AbortSignal.timeout(timeout),
      headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body), Authorization: "Bearer " + key },
    }, (response) => {
      const chunks: Buffer[] = [];
      response.on("data", (chunk: Buffer) => chunks.push(chunk));
      response.on("error", reject);
      response.on("end", () => resolve([response.statusCode ?? 0, Buffer.concat(chunks).toString("utf8")]));
    });
    req.on("error", reject);
    req.end(body);
  });
  for (let attempt = 0; ; attempt++) {
    let status = 0;
    let text = "";
    try {
      [status, text] = await send();
    } catch (cause) {
      if (attempt >= retries) throw new ExportError("Collector unavailable", { cause });
    }
    if (status >= 200 && status < 300) return JSON.parse(text) as ProviderBatchRegistration;
    if ([400, 404, 409].includes(status)) {
      let detail: unknown;
      try { detail = JSON.parse(text).detail; } catch { detail = undefined; }
      throw new Error(typeof detail === "string" ? detail : "Collector returned HTTP " + status);
    }
    if (attempt >= retries || (status && ![408, 429, 500, 502, 503, 504].includes(status))) {
      throw new ExportError(status ? "Collector returned HTTP " + status : "Collector unavailable");
    }
    await delay(Math.min(100 * 2 ** attempt, 2000));
  }
}
