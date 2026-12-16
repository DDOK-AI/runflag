// OpenAI Agents SDK, Google ADK and Mastra against their real runtimes.
// Models are served by a local mock (tests/mock-model.mjs). No provider credentials or network.
import { test, before, after, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { z } from "zod";
import { Client } from "runflag";
import { startMockModel } from "./mock-model.mjs";

process.env.MASTRA_TELEMETRY_DISABLED = "1";
process.env.OPENAI_AGENTS_DISABLE_TRACING = "0";
delete process.env.OTEL_EXPORTER_OTLP_ENDPOINT;
delete process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT;

const records = [];
const server = createServer(async (request, response) => {
  assert.equal(request.url, "/v1/traces");
  assert.equal(request.headers.authorization, "Bearer test-only");
  let body = "";
  for await (const chunk of request) body += chunk;
  records.push(...JSON.parse(body).resourceSpans[0].scopeSpans[0].spans);
  response.end("{}");
});
const options = { sessionId: "demo", userId: "tester" };
let mock;
before(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  options.client = new Client({ endpoint: "http://127.0.0.1:" + server.address().port,
    apiKey: "test-only", caFile: "", retries: 0 });
  mock = await startMockModel({ transferArgs: { agent_name: "weather", prompt: "Weather in Seoul?" } });
});
after(() => { server.close(); mock.close(); });
beforeEach(() => { records.length = 0; mock.requests.length = 0; });

const attr = (span, name) => Object.values(span.attributes.find(a => a.key === name)?.value ?? {})[0];
const kind = span => attr(span, "langfuse.observation.type");
const tokens = span => [Number(attr(span, "gen_ai.usage.input_tokens")), Number(attr(span, "gen_ai.usage.output_tokens"))];

/** Final spans, after checking each started span finished and the tree is consistent. */
function done(framework, roots) {
  const final = records.filter(s => s.endTimeUnixNano);
  const byId = new Map(final.map(s => [s.spanId, s]));
  assert.equal(byId.size, new Set(records.map(s => s.spanId)).size, "no unfinished spans");
  assert.equal(final.filter(s => !s.parentSpanId).length, roots);
  assert.equal(new Set(final.map(s => s.traceId)).size, roots);
  for (const span of final) {
    assert.equal(attr(span, "coding_agent.framework"), framework);
    if (span.parentSpanId) assert.equal(byId.get(span.parentSpanId)?.traceId, span.traceId, "parent in trace");
  }
  return final;
}
const parentOf = (spans, span) => spans.find(s => s.spanId === span.parentSpanId);
const named = (spans, name) => spans.filter(s => s.name === name);
const one = (spans, name) => { const found = named(spans, name); assert.equal(found.length, 1, name); return found[0]; };
function billed(spans, perCall) {
  const withTokens = spans.filter(s => attr(s, "gen_ai.usage.input_tokens") !== undefined);
  assert.ok(withTokens.length > 0);
  for (const s of withTokens) {
    assert.equal(kind(s), "generation", "only model calls carry tokens: " + s.name);
    assert.deepEqual(tokens(s), perCall);
  }
  return withTokens.length;
}

test("OpenAI Agents: handoff, tool call, tokens and per-run identity via the global processor", async t => {
  const agents = await import("@openai/agents");
  const { registerGlobal, RunFlagTracingProcessor } = await import("runflag/openai-agents");
  // Drop the default OpenAI exporter so nothing leaves the machine.
  agents.setTraceProcessors([]);
  agents.setDefaultModelProvider(new agents.OpenAIProvider({ apiKey: "test", baseURL: mock.url }));
  const tracker = registerGlobal(options);
  t.after(() => tracker.close());
  assert.equal(registerGlobal({ ...options }), tracker);
  assert.throws(() => registerGlobal({ ...options, userId: "other" }), /already configured/);
  assert.ok(tracker instanceof RunFlagTracingProcessor);

  const getWeather = agents.tool({ name: "get_weather", description: "Weather", parameters: z.object({ city: z.string() }),
    execute: async ({ city }) => "redacted-sunny in " + city });
  const weather = new agents.Agent({ name: "Weather", instructions: "Answer", tools: [getWeather], model: "gpt-mock" });
  const triage = new agents.Agent({ name: "Triage", instructions: "Route", handoffs: [weather], model: "gpt-mock" });

  const first = await agents.run(triage, "redacted-question");
  assert.equal(first.finalOutput, "Sunny in Seoul.");
  const runner = new agents.Runner({ traceMetadata: { session_id: "chat-7", user_id: "alice" } });
  const streamed = await runner.run(triage, "redacted-question", { stream: true });
  for await (const _ of streamed) { /* drain */ }
  await streamed.completed;
  assert.ok(mock.requests.some(r => r.stream) && mock.requests.every(r => r.path === "/v1/responses"));
  await tracker.flush();

  const spans = done("openaiagents", 2);
  assert.equal(attr(spans[0], "langfuse.trace.metadata.agent"), "openaiagents");
  for (const root of spans.filter(s => !s.parentSpanId)) {
    assert.equal(root.name, "Agent workflow");
    assert.equal(kind(root), "agent");
    const trace = spans.filter(s => s.traceId === root.traceId);
    const [tri, wea] = [one(trace, "Triage"), one(trace, "Weather")];
    assert.equal(kind(tri), "agent");
    assert.equal(kind(wea), "agent");
    assert.equal(tri.parentSpanId, root.spanId);
    assert.equal(wea.parentSpanId, root.spanId);
    // The SDK fills in the target when the handoff ends.
    const handoff = one(trace, "Handoff");
    assert.equal(attr(handoff, "openai.agents.to_agent"), "Weather");
    assert.equal(parentOf(trace, parentOf(trace, handoff)).spanId, tri.spanId);
    const call = one(trace, "get_weather");
    assert.equal(kind(call), "tool");
    assert.equal(parentOf(trace, parentOf(trace, call)).spanId, wea.spanId);
    assert.equal(kind(parentOf(trace, call)), "chain");
    assert.equal(billed(trace, [11, 7]), 3);
    assert.equal(trace.filter(s => attr(s, "gen_ai.request.model") === "gpt-mock" && kind(s) === "generation").length, 3);
    const user = root.traceId === spans.find(s => attr(s, "langfuse.user.id") === "alice")?.traceId ? "alice" : "tester";
    for (const s of trace) {
      assert.equal(attr(s, "langfuse.user.id"), user);
      assert.equal(attr(s, "langfuse.session.id"), user === "alice" ? "chat-7" : "demo");
    }
  }
  assert.ok(!JSON.stringify(records).includes("redacted-"), "content stays private by default");

  await tracker.close();
  const count = records.length;
  await agents.run(triage, "after close");
  assert.equal(records.length, count);
});

test("Google ADK: transfer to a sub-agent, tool spans and tokens through ADK's OTel setup", async () => {
  process.env.GOOGLE_GEMINI_BASE_URL = mock.origin;
  process.env.GEMINI_API_KEY = "test";
  const { registerGlobal } = await import("runflag/google-adk");
  const adk = await import("@google/adk");
  const processor = registerGlobal(options);
  assert.equal(registerGlobal({ ...options }), processor);

  const getWeather = new adk.FunctionTool({ name: "get_weather", description: "Weather",
    parameters: z.object({ city: z.string() }), execute: async ({ city }) => ({ report: "redacted-sunny in " + city }) });
  const weather = new adk.LlmAgent({ name: "weather", model: "gemini-2.5-flash", description: "Weather",
    instruction: "Answer", tools: [getWeather] });
  const triage = new adk.LlmAgent({ name: "triage", model: "gemini-2.5-flash", description: "Route",
    instruction: "Route", subAgents: [weather] });
  const runner = new adk.InMemoryRunner({ agent: triage, appName: "demo" });
  const session = await runner.sessionService.createSession({ appName: "demo", userId: "tester" });
  let answer;
  for await (const event of runner.runAsync({ userId: "tester", sessionId: session.id,
    newMessage: { role: "user", parts: [{ text: "redacted-question" }] } })) {
    answer = event.content?.parts?.find(p => p.text)?.text ?? answer;
  }
  assert.equal(answer, "Sunny in Seoul.");
  assert.ok(mock.requests.every(r => r.path.startsWith("/v1beta/models/gemini-2.5-flash:")));
  await processor.forceFlush();

  const spans = done("googleadk", 1);
  const root = spans.find(s => !s.parentSpanId);
  assert.equal(root.name, "triage");
  assert.equal(kind(root), "chain");
  const agentsByName = name => spans.find(s => s.name === name && kind(s) === "agent");
  const [tri, wea] = [agentsByName("triage"), agentsByName("weather")];
  assert.equal(tri.parentSpanId, root.spanId);
  assert.equal(wea.parentSpanId, tri.spanId, "sub-agent nests under the agent that transferred");
  const transfer = one(spans, "transfer_to_agent");
  const call = one(spans, "get_weather");
  assert.equal(kind(transfer), "tool");
  assert.equal(transfer.parentSpanId, tri.spanId);
  assert.equal(kind(call), "tool");
  assert.equal(call.parentSpanId, wea.spanId);
  assert.equal(billed(spans, [11, 7]), 3);
  for (const s of spans) {
    assert.equal(attr(s, "langfuse.session.id"), session.id);
    assert.equal(attr(s, "langfuse.user.id"), "tester");
  }
  assert.ok(!JSON.stringify(records).includes("redacted-"));
});

test("Mastra: supervisor delegates to a sub-agent, tools nest and tokens bill once per model call", async () => {
  const { Mastra } = await import("@mastra/core");
  const { Agent } = await import("@mastra/core/agent");
  const { createTool } = await import("@mastra/core/tools");
  const { Observability } = await import("@mastra/observability");
  const { RunFlagExporter } = await import("runflag/mastra");
  const exporter = new RunFlagExporter(options);
  const model = { id: "openai/gpt-mock", url: mock.url, apiKey: "test" };
  const getWeather = createTool({ id: "get_weather", description: "Weather", inputSchema: z.object({ city: z.string() }),
    execute: async ({ city }) => "redacted-sunny in " + city });
  const weather = new Agent({ id: "weather", name: "weather", description: "Weather expert", instructions: "Answer",
    model, tools: { getWeather } });
  const supervisor = new Agent({ id: "supervisor", name: "supervisor", instructions: "Delegate", model, agents: { weather } });
  const observability = new Observability({ configs: { default: { serviceName: "test", exporters: [exporter] } } });
  const mastra = new Mastra({ agents: { supervisor, weather }, observability, logger: false });

  const result = await mastra.getAgent("supervisor").generate("redacted-question", {
    tracingOptions: { metadata: { session_id: "chat-9", user_id: "bob" } },
  });
  assert.equal(result.text, "Sunny in Seoul.");
  await observability.shutdown?.();
  await exporter.flush();

  const spans = done("mastra", 1);
  const root = spans.find(s => !s.parentSpanId);
  assert.equal(root.name, "supervisor");
  assert.equal(kind(root), "agent");
  const sub = one(spans, "weather");
  assert.equal(kind(sub), "agent");
  const delegate = one(spans, "agent-weather");
  assert.equal(kind(delegate), "tool");
  assert.equal(sub.parentSpanId, delegate.spanId, "sub-agent runs inside the delegation tool call");
  const call = one(spans, "getWeather");
  assert.equal(kind(call), "tool");
  let p = call;
  while (p && p.spanId !== sub.spanId) p = parentOf(spans, p);
  assert.ok(p, "tool call belongs to the sub-agent");
  assert.ok(!spans.some(s => attr(s, "mastra.span_type") === "model_chunk"));
  // Two model calls per agent; generation and step spans repeat totals without billing.
  assert.equal(billed(spans, [11, 7]), 4);
  for (const s of spans) {
    assert.equal(attr(s, "langfuse.session.id"), "chat-9");
    assert.equal(attr(s, "langfuse.user.id"), "bob");
  }
  assert.ok(!JSON.stringify(records).includes("redacted-"));
});
