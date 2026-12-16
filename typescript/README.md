# RunFlag SDK for TypeScript

Node.js 20+ · ESM · OTLP/HTTP JSON · Built-in runtime modules

Install the archive with `pnpm add https://github.com/DDOK-AI/runflag/releases/download/v0.1.1/runflag-1.5.1.tgz`. Supply the HTTPS base URL in `RUNFLAG_ENDPOINT` and ingestion bearer token in `RUNFLAG_API_KEY`. For a private CA, set `RUNFLAG_CA_FILE` to its PEM file. A loopback endpoint also accepts HTTP for testing.

## LangChain, LangGraph and Deep Agents

For batch runs, use `chain.batch(rows, configs)` or `graph.batch(rows, configs)`. Deep Agents 1.17.3 exposes the batch method on its graph. Use `agent.graph.batch(rows, configs)` or pass each config to `agent.invoke(rows[i], configs[i])`.

Use the optional `runflag/langchain` entry point with `@langchain/core` 1.3.7 or newer in the 1.x line.

### Register once at startup

Call `registerGlobal` before starting the server or scheduling jobs. Choose `"langchain"`, `"langgraph"` or `"deepagents"` as the label for this worker's traces. Each root invocation gets its own trace, including concurrent calls.

```ts
import { registerGlobal } from "runflag/langchain";
import { RunnableLambda } from "@langchain/core/runnables";

const tracker = registerGlobal({ framework: "langchain", sessionId: "batch", userId: "worker" });
const review = RunnableLambda.from((text: string) => text.trim());
await review.invoke(" first ");
await review.invoke(" second ", {
  metadata: { session_id: "review-42", user_id: "analyst" },
});
await tracker.close(); // Once at shutdown, after all requests and streams finish.
```

The [LangChain configure hook](https://reference.langchain.com/javascript/langchain-core/context/registerConfigureHook) follows the startup context into new async work. Register in each Node worker. Previously scheduled jobs, separate copies of LangChain core and unrelated async contexts may need their own registration. Repeating the same registration returns the same tracker. Close it before changing settings. `close()` disables tracing and waits for queued deliveries.

For shared services, set `metadata.session_id` and `metadata.user_id` from trusted request data. The root's nonempty string values override the defaults for that trace and all descendants. Use opaque IDs of at most 256 characters. An explicit RunFlag callback on the root takes precedence and keeps its own identity.

### Batch work and retries

Pass an ordered list of opaque item IDs to `batchConfigs`. This returns per-item LangChain configs with the handler and approved batch metadata. Each attempt has its own trace. A batch ID must identify a single job across all workers. Reuse the same batch and item IDs for a retry and increment the attempt. Use the original size when splitting work into chunks. Call `await tracker.flush()` between large chunks to limit queued deliveries.

```ts
const ids = ["item-a", "item-b", "item-c"];
const configs = tracker.batchConfigs(jobId, ids, { maxConcurrency: 3 });
const results = await review.batch(inputs, configs, { returnExceptions: true });
const retry = ids.flatMap((_, i) => results[i] instanceof Error ? [i] : []);
if (retry.length) {
  const next = tracker.batchConfigs(jobId, retry.map(i => ids[i]), {
    maxConcurrency: 3, batchAttempt: 2, batchSize: ids.length,
  });
  await review.batch(retry.map(i => inputs[i]), next);
}
await tracker.flush();
```

Existing configs may supply `metadata.batch_id`, `batch_item_id`, `batch_size` and `batch_attempt` directly. Use IDs of 1–128 characters without control characters or surrounding whitespace. Integer item IDs are converted to strings. Avoid prompts and personal data in identifiers. A plain `.batch()` produces independent traces. The server needs these IDs to group attempts and the expected size to identify missing work.

### Attach an explicit callback

Supply the [LangChain callback handler](https://reference.langchain.com/javascript/langchain-core/callbacks/base/BaseCallbackHandler) to the root runnable or a compiled graph. Use one handler per session.

```ts
import { CallbackHandler } from "runflag/langchain";
import { RunnableLambda } from "@langchain/core/runnables";

const handler = new CallbackHandler({
  framework: "langchain", sessionId: "review-42", userId: "analyst",
});
const review = RunnableLambda.from((text: string) => text.trim());
try {
  await review.invoke(" review ", { callbacks: [handler] });
} finally {
  await handler.flush();
}
```

For a compiled LangGraph workflow, import the same handler via `register`. The function creates a scoped handler and leaves process-wide callbacks unchanged. Set `framework: "deepagents"` when using [createDeepAgent](https://docs.langchain.com/oss/javascript/deepagents/overview).

```ts
import { register } from "runflag/langchain";

const handler = register({ framework: "langgraph", sessionId: "s1", userId: "u1" });
try {
  await graph.invoke(input, { callbacks: [handler] });
} finally {
  await handler.flush();
}
```

Configure callbacks once at the root. The handler maps parent run IDs to parent spans, records graph nodes and step numbers, and captures retriever, model and tool calls. Stream updates are sampled at most twice a second per span. Token totals come from model response metadata. For an existing SDK turn, pass `parent: turn` in the handler constructor to join its trace.

## LlamaIndex.TS

Use the optional `runflag/llamaindex` entry point with `@llamaindex/core@0.6.23`. The [upstream TypeScript project](https://github.com/run-llama/LlamaIndexTS) is archived. This adapter targets its native `Settings.callbackManager` events. Supply `manager` to subscribe to a specific manager.

```ts
import { register } from "runflag/llamaindex";

const tracker = register({ sessionId: "review-42", userId: "analyst", scoped: true });
try {
  const response = await tracker.trace("Ask", () => engine.query({ query: "What changed?" }));
} finally {
  tracker.unregister();
  await tracker.flush();
}
```

With `scoped: true`, only calls inside this tracker's `trace()` callback are observed. Consume streams inside that callback. Each scope groups concurrent operations under a separate root and closes pending children if the engine throws. Without `scoped`, registration also captures events dispatched outside a scope. LlamaIndex does not emit matching end events for every failure. Use `trace()` for error tracking and call `unregister()` once all work has finished to release subscriptions.

## OpenAI Agents SDK

Use the optional `runflag/openai-agents` entry point with `@openai/agents` 0.23. It installs a native tracing processor once per process with `addTraceProcessor()`. Existing processors, including the default OpenAI exporter, stay in place.

```ts
import { registerGlobal } from "runflag/openai-agents";
import { Agent, Runner, tool } from "@openai/agents";

const tracker = registerGlobal({ sessionId: "batch", userId: "worker" });
const runner = new Runner({ traceMetadata: { session_id: "review-42", user_id: "analyst" } });
const result = await runner.run(triageAgent, "Where is my order?");
await tracker.close(); // Once at shutdown.
```

Each run becomes one trace. Its root is the workflow (`Agent workflow` unless you set `workflowName`). Agents, including those reached through a handoff, appear as agent spans under it. Turns appear as `Turn N` chain spans, function and MCP tools as tool spans, and each model call as a generation with its tokens. A handoff is an agent span named `Handoff` with `openai.agents.from_agent` and `openai.agents.to_agent`. Turn and workflow totals are not billed again. Identity comes from `traceMetadata.session_id` and `user_id`, then `groupId` for the session, then the registered defaults. Batch metadata keys work as with LangChain. Repeating the same registration returns the same tracker, and a conflicting one throws until the previous tracker is closed. To replace the OpenAI exporter instead, call `setTraceProcessors([new RunFlagTracingProcessor(options)])`. Calling `setTraceProcessors()` after `registerGlobal()` removes the global processor.

## Google ADK

Use the optional `runflag/google-adk` entry point with `@google/adk` 2.6. ADK already emits OpenTelemetry GenAI spans under the `gcp.vertex.agent` scope. `registerGlobal()` passes a filtered `RunFlagSpanProcessor` to ADK's own `maybeSetOtelProviders()`, which registers a global tracer provider.

```ts
import { registerGlobal } from "runflag/google-adk";
import { InMemoryRunner } from "@google/adk";

const processor = registerGlobal({ sessionId: "batch", userId: "worker" });
const runner = new InMemoryRunner({ agent: rootAgent, appName: "support" });
for await (const event of runner.runAsync({ userId, sessionId, newMessage })) { /* ... */ }
await processor.shutdown(); // Once at shutdown.
```

If the app already registered a tracer provider, `registerGlobal()` throws. Add `createProcessor({ sessionId, userId })` to that provider's `spanProcessors` instead. The workflow is the root chain span, agents and sub-agents reached with `transfer_to_agent` nest under the agent that transferred, and tools and `generate_content` calls nest under their agent. The ADK session ID becomes the session. ADK does not put the user ID on spans, so the registered `userId` is used.

## Mastra

Use the optional `runflag/mastra` entry point with `@mastra/core` 1.89 and `@mastra/observability`. `RunFlagExporter` implements Mastra's `ObservabilityExporter` interface. Add it to the `exporters` of an observability config.

```ts
import { Mastra } from "@mastra/core";
import { Observability } from "@mastra/observability";
import { RunFlagExporter } from "runflag/mastra";

const exporter = new RunFlagExporter({ sessionId: "batch", userId: "worker" });
const mastra = new Mastra({
  agents: { supervisor, weather },
  observability: new Observability({ configs: { default: { serviceName: "support", exporters: [exporter] } } }),
});
await mastra.getAgent("supervisor").generate("Where is my order?", {
  tracingOptions: { metadata: { session_id: "review-42", user_id: "analyst" } },
});
```

Agent runs are agent spans. A sub-agent called through the supervisor's `agent-<name>` tool nests under that tool call. Workflow, step and processor spans are chain spans. Each `model_inference` span is a generation that carries the tokens of one model call. Generation and step spans repeat those totals and are not billed again. Older Mastra versions without inference spans bill on the generation span. Streaming chunk spans are dropped. Identity comes from `metadata.session_id` and `user_id`, then Mastra memory's `threadId` and `resourceId`, then the defaults. Before exit, call `exporter.flush()` or shut down the observability instance.

## Frameworks without a TypeScript version

AutoGen, CrewAI, Pydantic AI and Semantic Kernel have no official TypeScript release. Same-named npm packages are unrelated community projects or placeholders, so no adapter is provided. Claude Agent SDK for TypeScript is distributed under Anthropic's commercial terms rather than an MIT, Apache or BSD license, so it is not a dependency here. Collect Claude Code runs with the harness hooks instead.

## Vercel AI SDK and OpenTelemetry

Attach `RunFlagSpanProcessor` to the provider that owns the AI spans. The processor uses the host's OpenTelemetry runtime. This example uses the [AI SDK telemetry integration](https://ai-sdk.dev/docs/ai-sdk-core/telemetry) with `ai@7.1.5`, `@ai-sdk/otel@1.0.196`, `@opentelemetry/api@1.9.0` and `@opentelemetry/sdk-trace@2.12.0`. These packages are optional. Register the integration once per worker.

```ts
import { generateText, registerTelemetry } from "ai";
import { OpenTelemetry } from "@ai-sdk/otel";
import { TracerProvider } from "@opentelemetry/sdk-trace";
import { RunFlagSpanProcessor } from "runflag/otel";

const processor = new RunFlagSpanProcessor({
  framework: "vercel-ai", userId: "worker", sessionId: "launch",
});
const provider = new TracerProvider({ spanProcessors: [processor] });
registerTelemetry(new OpenTelemetry({ tracer: provider.getTracer("ai") }));
await generateText({ model, prompt, telemetry: { isEnabled: true } });
await provider.shutdown(); // At worker shutdown, after all requests complete.
```

The processor forwards live starts and finishes for recognized GenAI and OpenInference operations. The operation is read from `gen_ai.operation.name` or `openinference.span.kind` when the span starts. Without either, a GenAI span name such as `execute_tool lookup` or `invoke_agent planner` is used. Other spans are skipped and their children attach to the nearest forwarded ancestor. Pass `scopes` to forward only spans from specific instrumentation scopes. It links active parent spans and saves the original identifiers as `otel.trace_id` and `otel.span_id`. Generation tokens are counted once, excluding aggregate agent totals. For shared workers, supply trusted `session.id` and `user.id` on root spans. Batch attributes use `runflag.batch.id`, `runflag.batch.item_id`, `runflag.batch.size` and `runflag.batch.attempt`. Unknown spans, arbitrary metadata and event payloads are skipped. Avoid a second export of these spans to the same collector.

## Framework data and delivery

The handlers queue network work in memory. Call `flush()` or the OpenTelemetry provider's `forceFlush()` to wait for deliveries and surface export errors. The default includes operation names, IDs, graph metadata, token counts and exception types. Enabling `captureContent: true` adds prompts, outputs, available sampled stream content and error messages. Avoid sensitive identifiers and operation names even with content capture disabled.

The manual API below includes explicit inputs, outputs and error messages. The base import works without any framework packages.

## Manual spans

```ts
import { Client } from "runflag";

const client = new Client();
await client.turn("Review", { sessionId: "review-42", userId: "analyst", harness: "typescript" }, async turn => {
  await turn.log("Review started");
  await turn.subagent("Verifier", async verifier => {
    await verifier.tool("search", tool => tool.log("Evidence located", { matches: 3 }));
    await verifier.model("review-model", model => {
      model.usage(25, 4);
      return "Confirmed";
    });
  });
  return { decision: "approve" };
});
```

Each callback starts after the collector acknowledges its start. Await child operations and logs before returning. The callback result is recorded and returned. Exceptions record failure and propagate. Read `turn.traceId` and `turn.spanId` for correlation.

The constructor accepts `{ endpoint, apiKey, caFile, timeoutMs, retries }`. Requests time out after 5,000 ms by default. Transient errors retry twice with the same trace, span and sequence. Exhausted retries or rejected requests raise `ExportError`. Inputs, results, event fields and exception messages are sent to the server. Use JSON-compatible values and omit sensitive content.

## Verify from source

Run `pnpm install --frozen-lockfile` and `pnpm test` in this package directory. The tests use real framework code with local model doubles and a disposable HTTP receiver. No provider credentials are required.
