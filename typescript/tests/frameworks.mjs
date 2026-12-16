import { test, before, after, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { AsyncResource } from "node:async_hooks";
import { Client } from "runflag";
import { RunFlagSpanProcessor } from "runflag/otel";
import { TracerProvider } from "@opentelemetry/sdk-trace";
import { OpenTelemetry } from "@ai-sdk/otel";
import { generateText, registerTelemetry } from "ai";
import { MockLanguageModelV4 } from "ai/test";
import { CallbackHandler, register, registerGlobal } from "runflag/langchain";
import { register as registerLlama } from "runflag/llamaindex";
import { RunnableLambda } from "@langchain/core/runnables";
import { FakeChatModel, FakeStreamingChatModel } from "@langchain/core/utils/testing";
import { AIMessage } from "@langchain/core/messages";
import { tool } from "@langchain/core/tools";
import { StateGraph, Annotation, START, END } from "@langchain/langgraph";
import { createDeepAgent } from "deepagents";
import { BaseRetriever } from "@llamaindex/core/retriever";
import { BaseQueryEngine } from "@llamaindex/core/query-engine";
import { MockLLM } from "@llamaindex/core/llms/mock";
import { wrapLLMEvent } from "@llamaindex/core/decorator";
import { z } from "zod";

process.env.LANGSMITH_TRACING = "false";
process.env.LANGCHAIN_TRACING_V2 = "false";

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
before(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  options.client = new Client({ endpoint: "http://127.0.0.1:" + server.address().port,
    apiKey: "test-only", caFile: "", retries: 0 });
});
after(() => server.close());
beforeEach(() => { records.length = 0; });
const attr = (span, name) => Object.values(span.attributes.find(a => a.key === name)?.value ?? {})[0];
const kind = span => attr(span, "langfuse.observation.type");
function done(framework, roots) {
  const final = records.filter(s => s.endTimeUnixNano);
  assert.ok(final.length > 0);
  const byId = new Map(final.map(s => [s.spanId, s]));
  assert.equal(byId.size, new Set(records.map(s => s.spanId)).size, "no unfinished spans");
  assert.equal(final.filter(s => !s.parentSpanId).length, roots);
  assert.equal(new Set(final.map(s => s.traceId)).size, roots);
  for (const span of final) {
    assert.equal(attr(span, "langfuse.trace.metadata.agent"), framework);
    if (span.parentSpanId) assert.equal(byId.get(span.parentSpanId)?.traceId, span.traceId);
  }
  return final;
}

test("LangChain sends starts during execution, keeps parallel model/tool calls and private errors isolated", async () => {
  const tracker = new CallbackHandler(options);
  const lookup = tool(({ name }) => name, {
    name: "lookup", description: "Lookup", schema: z.object({ name: z.string() }),
  });
  const chain = RunnableLambda.from(async (name, config) => {
    await tracker.flush();
    assert.ok(records.some(s => !s.endTimeUnixNano));
    const result = await lookup.invoke({ name }, config);
    return new FakeChatModel({}).invoke(result, config);
  });
  await Promise.all(["redacted-a", "redacted-b"].map(v => chain.invoke(v, { callbacks: [tracker] })));
  const broken = RunnableLambda.from(() => { throw new Error("redacted-error"); });
  await assert.rejects(broken.invoke("test", { callbacks: [tracker] }), /redacted-error/);
  await tracker.flush();
  const final = done("langchain", 3);
  assert.equal(final.filter(s => kind(s) === "tool").length, 2);
  assert.equal(final.filter(s => kind(s) === "generation").length, 2);
  assert.equal(final.filter(s => s.status.code === 2).length, 1);
  assert.ok(records.some(s => s.events?.[0].name === "llm.stream"));
  assert.ok(!JSON.stringify(records).includes("redacted-"));
});

test("global LangChain hook follows parallel requests, honors explicit handlers and detaches", async t => {
  const chain = RunnableLambda.from(async (value, config) => {
    await new Promise(resolve => setImmediate(resolve));
    return new FakeChatModel({}).invoke(value, {
      ...config, metadata: { session_id: "redacted-child", user_id: "redacted-child" },
    });
  });
  const tracker = registerGlobal(options);
  t.after(() => tracker.close());
  assert.equal(registerGlobal({ ...options }), tracker);
  assert.throws(() => registerGlobal({ ...options, captureContent: true }), /already configured/);
  const worker = new AsyncResource("request-worker");
  await Promise.all(["alice", "bob"].map(user => chain.invoke("redacted-input", {
    metadata: { user_id: user, session_id: "session-" + user, secret: "redacted-metadata" },
  })));
  await chain.invoke("redacted-input");
  const explicit = register({ ...options, userId: "explicit", sessionId: "session-explicit" });
  await chain.invoke("redacted-input", { callbacks: [explicit], metadata: { user_id: "redacted-id" } });
  await explicit.flush();
  await tracker.close();
  await tracker.close();
  const spans = done("langchain", 4);
  assert.equal(spans.length, 8);
  const roots = spans.filter(s => !s.parentSpanId);
  assert.deepEqual(roots.map(s => attr(s, "langfuse.user.id")).sort(), ["alice", "bob", "explicit", "tester"]);
  for (const root of roots) {
    const user = attr(root, "langfuse.user.id");
    const children = spans.filter(s => s.parentSpanId === root.spanId);
    assert.equal(children.length, 1);
    for (const span of [root, ...children]) {
      assert.equal(attr(span, "langfuse.user.id"), user);
      assert.equal(attr(span, "langfuse.session.id"), user === "tester" ? "demo" : "session-" + user);
    }
  }
  assert(!JSON.stringify(records).includes("redacted-"));
  const count = records.length;
  await chain.invoke("after close");
  await worker.runInAsyncScope(() => chain.invoke("request created before close"));
  await tracker.flush();
  assert.equal(records.length, count);
  const next = registerGlobal({ ...options, userId: "next" });
  t.after(() => next.close());
  await tracker.close();
  await chain.invoke("after reconfiguration");
  await next.close();
  assert.equal(done("langchain", 5).filter(s => attr(s, "langfuse.user.id") === "next").length, 2);
});

test("global batch preserves each root, failed item and retry with bounded concurrency", async t => {
  const tracker = registerGlobal(options);
  t.after(() => tracker.close());
  const ids = Array.from({ length: 40 }, (_, i) => i);
  const configs = tracker.batchConfigs("daily", ids, { maxConcurrency: 5 });
  assert.throws(() => tracker.batchConfigs("daily", ["1", 1]), /distinct/);
  assert.throws(() => tracker.batchConfigs("daily", ids, { batchSize: 2 }), /Invalid/);
  let active = 0, peak = 0;
  const chain = RunnableLambda.from(async (id, config) => {
    peak = Math.max(peak, ++active);
    await new Promise(resolve => setImmediate(resolve));
    --active;
    if (id === 4 && config.metadata.batch_attempt === 1) throw new Error("redacted-bad-input");
    return id;
  });
  // Use LangChain's global registration independently of the helper's explicit callbacks.
  const result = await chain.batch(ids, configs.map(({ callbacks, ...rest }) => rest), { returnExceptions: true });
  assert.equal(result.filter(x => x instanceof Error).length, 1);
  assert.equal(peak, 5);
  assert.deepEqual(await chain.batch([4], tracker.batchConfigs("daily", [4],
    { batchSize: ids.length, batchAttempt: 2 })), [4]);
  await tracker.close();
  const roots = done("langchain", 41);
  assert.equal(roots.length, 41);
  assert(roots.every(s => attr(s, "runflag.batch.id") === "daily" && attr(s, "runflag.batch.size") === "40"));
  assert.equal(new Set(roots.map(s => attr(s, "runflag.batch.item_id"))).size, 40);
  assert.deepEqual(roots.filter(s => attr(s, "runflag.batch.item_id") === "4")
    .map(s => [attr(s, "runflag.batch.attempt"), s.status.code]).sort(), [["1", 2], ["2", 1]]);
  assert(!JSON.stringify(records).includes("redacted-"));
});

test("Vercel AI SDK and OTel preserve agent, step and model ancestry, count usage once and redact by default", async t => {
  const processor = new RunFlagSpanProcessor({ ...options, framework: "vercel-ai" });
  const provider = new TracerProvider({ spanProcessors: [processor] });
  t.after(() => provider.shutdown());
  const tracer = provider.getTracer("ai");
  registerTelemetry(new OpenTelemetry({ tracer }));
  const model = new MockLanguageModelV4({ modelId: "sample-model", doGenerate: async () => ({
    content: [{ type: "text", text: "redacted-result" }], finishReason: { unified: "stop", raw: "stop" },
    usage: { inputTokens: { total: 7 }, outputTokens: { total: 3 } }, warnings: [],
  }) });
  tracer.startSpan("redacted-http").end();
  await Promise.all([1, 2].map(() => generateText({ model, prompt: "redacted-input", telemetry: { isEnabled: true } })));
  const failed = tracer.startSpan("redacted-tool", { attributes: {
    "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup", "runflag.batch.id": "nightly",
  } });
  failed.setStatus({ code: 2, message: "redacted-error" }).end();
  await provider.forceFlush();
  const spans = done("vercel-ai", 3);
  assert.equal(spans.length, 7);
  assert.equal(spans.filter(s => kind(s) === "agent").length, 2);
  assert.equal(spans.filter(s => kind(s) === "chain").length, 2);
  assert.equal(spans.filter(s => s.name === "sample-model" && s.parentSpanId).length, 2);
  assert.equal(spans.reduce((n, s) => n + Number(attr(s, "gen_ai.usage.input_tokens") || 0), 0), 14);
  assert.equal(spans.reduce((n, s) => n + Number(attr(s, "gen_ai.usage.output_tokens") || 0), 0), 6);
  assert(spans.some(s => s.status.code === 2 && attr(s, "runflag.batch.id") === "nightly"));
  assert(!JSON.stringify(records).includes("redacted-"));
});

test("registration before listen traces async HTTP requests and stops on shutdown", async t => {
  const tracker = registerGlobal(options);
  t.after(() => tracker.close());
  const chain = RunnableLambda.from(input => input);
  const app = createServer(async (req, res) => {
    const user = req.url.slice(1);
    await new Promise(resolve => setImmediate(resolve));
    res.end(await chain.invoke(user, { metadata: { user_id: user, session_id: "id-" + user } }));
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  t.after(() => app.close());
  const request = user => fetch("http://127.0.0.1:" + app.address().port + "/" + user).then(r => r.text());
  assert.deepEqual(await Promise.all(["first", "second"].map(request)), ["first", "second"]);
  await tracker.close();
  await request("after");
  await tracker.flush();
  const spans = done("langchain", 2);
  assert.deepEqual(spans.map(s => attr(s, "langfuse.user.id")).sort(), ["first", "second"]);
});

test("global LangGraph traces a compiled graph and a streamed invocation without callbacks", async t => {
  const state = Annotation.Root({ text: Annotation() });
  const graph = new StateGraph(state)
    .addNode("respond", async ({ text }) => ({
      text: (await new FakeChatModel({}).invoke(text)).content,
    })).addEdge(START, "respond").addEdge("respond", END).compile();
  const tracker = registerGlobal({ ...options, framework: "langgraph" });
  t.after(() => tracker.close());
  await graph.invoke({ text: "input" });
  for await (const _ of await graph.stream({ text: "stream" })) { /* consume the stream */ }
  await tracker.close();
  const spans = done("langgraph", 2);
  const models = spans.filter(s => kind(s) === "generation");
  assert.equal(models.length, 2);
  assert(models.every(s => attr(s, "langgraph_node") === "respond" && s.parentSpanId));
});

test("LangGraph traces node metadata, model tokens and opt-in output", async () => {
  const tracker = register({ ...options, framework: "langgraph", captureContent: true });
  class UsageModel extends FakeChatModel {
    async _generate() {
      const message = new AIMessage({ content: "answer",
        usage_metadata: { input_tokens: 11, output_tokens: 4, total_tokens: 15 } });
      return { generations: [{ text: "answer", message }] };
    }
  }
  const state = Annotation.Root({ text: Annotation() });
  const graph = new StateGraph(state)
    .addNode("respond", async ({ text }, config) => ({
      text: (await new UsageModel({}).invoke(text, config)).content,
    })).addEdge(START, "respond").addEdge("respond", END).compile();
  await graph.invoke({ text: "test" }, { callbacks: [tracker] });
  await tracker.flush();
  const final = done("langgraph", 1);
  const model = final.find(s => kind(s) === "generation");
  assert.equal(attr(model, "langgraph_node"), "respond");
  assert.equal(attr(model, "langgraph_step"), "1");
  assert.equal(attr(model, "gen_ai.usage.input_tokens"), "11");
  assert.equal(attr(model, "gen_ai.usage.output_tokens"), "4");
  assert.ok(attr(model, "coding_agent.output").includes("answer"));
});

for (const framework of ["langgraph", "deepagents"]) {
  test(framework + " batch assigns separate item IDs, roots and model spans", async t => {
    const tracker = registerGlobal({ ...options, framework });
    t.after(() => tracker.close());
    const ids = ["alpha", "beta", "gamma", "delta"];
    const inputs = ids.map(id => ({ messages: [{ role: "user", content: "redacted-" + id }] }));
    const model = new FakeStreamingChatModel({ responses: ids.map(() => new AIMessage("ok")) });
    const state = Annotation.Root({ messages: Annotation() });
    const runnable = framework === "deepagents"
      ? createDeepAgent({ model })
      : new StateGraph(state)
        .addNode("respond", async ({ messages }) => ({ messages: [await model.invoke(messages)] }))
        .addEdge(START, "respond").addEdge("respond", END).compile();
    const configs = tracker.batchConfigs("campaign", ids, { maxConcurrency: 2 });
    const graph = framework === "deepagents" ? runnable.graph : runnable;
    const results = await graph.batch(inputs, configs, { returnExceptions: true });
    assert.equal(results.length, ids.length);
    for (const result of results) assert.equal(result.messages.at(-1).content, "ok");
    await tracker.close();
    const spans = done(framework, ids.length);
    const roots = spans.filter(s => !s.parentSpanId);
    assert.deepEqual(roots.map(s => attr(s, "runflag.batch.item_id")).sort(), [...ids].sort());
    for (const root of roots) {
      const family = spans.filter(s => s.traceId === root.traceId);
      assert.equal(family.filter(s => kind(s) === "generation").length, 1);
      assert(family.every(s => attr(s, "runflag.batch.id") === "campaign" &&
        attr(s, "runflag.batch.size") === "4" &&
        attr(s, "runflag.batch.item_id") === attr(root, "runflag.batch.item_id")));
    }
    assert(!JSON.stringify(records).includes("redacted-"));
  });
}

test("Deep Agents traces the built-in graph and chat model with no provider", async () => {
  const tracker = register({ ...options, framework: "deepagents" });
  const model = new FakeStreamingChatModel({ responses: [new AIMessage("ok")] });
  const agent = createDeepAgent({ model });
  await agent.invoke({ messages: [{ role: "user", content: "hello" }] }, { callbacks: [tracker] });
  await tracker.flush();
  assert.ok(done("deepagents", 1).some(s => kind(s) === "generation" && s.parentSpanId));
});

test("LlamaIndex native events survive concurrent scopes, retrieval errors and unregistration", async () => {
  const tracker = registerLlama({ ...options, scoped: true });
  class Retriever extends BaseRetriever {
    async _retrieve({ query }) {
      if (query === "fail") throw new Error("redacted-error");
      return [];
    }
  }
  const retriever = new Retriever();
  class Engine extends BaseQueryEngine {
    async _query(query) {
      await retriever.retrieve(query);
      const model = new MockLLM({ responseMessage: "ok" });
      return wrapLLMEvent(model.chat, {}).call(model, { messages: [{ role: "user", content: query }] });
    }
  }
  const engine = new Engine();
  const invoke = query => tracker.trace("Ask", () => engine.query({ query }));
  await Promise.all([invoke("one"), invoke("two")]);
  await assert.rejects(invoke("fail"), /redacted-error/);
  await tracker.flush();
  tracker.unregister();
  const initial = records.length;
  await retriever.retrieve("outside");
  await tracker.flush();
  assert.equal(records.length, initial);
  const final = done("llamaindex", 3);
  assert.equal(final.filter(s => kind(s) === "retriever").length, 3);
  assert.equal(final.filter(s => kind(s) === "generation").length, 2);
  assert.equal(final.filter(s => s.status.code === 2).length, 3);
  assert.ok(!JSON.stringify(records).includes("redacted-error"));
});

for (const global of [false, true]) {
test(`Deep Agents keeps delegated task in the same trace (${global ? "global" : "explicit"})`,async t=>{
  const tracker=(global ? registerGlobal : register)({...options,framework:"deepagents"});
  if (global) t.after(() => tracker.close());
  const childModel=new FakeStreamingChatModel({responses:[new AIMessage("verified answer")]});
  class Delegator extends FakeStreamingChatModel {
    bindTools() {return this;}
    async _generate() {
      const message = this.responses.shift();
      return {generations:[{text:message.content,message}]};
    }
  }
  const model=new Delegator({responses:[
    new AIMessage({content:"",tool_calls:[{id:"task-1",type:"tool_call",name:"task",args:{description:"verification needed",subagent_type:"verifier"}}]}),
    new AIMessage("complete")
  ]});
  const agent=createDeepAgent({model,subagents:[{name:"verifier",description:"Verifies",systemPrompt:"Check the example",model:childModel}]});
  const config = global ? { recursionLimit: 30 } : { callbacks: [tracker], recursionLimit: 30 };
  const response=await agent.invoke({messages:[{role:"user",content:"verify"}]},config);
  assert.equal(response.messages.at(-1).content,"complete");
  await tracker.flush();
  const spans=done("deepagents",1);
  const task=spans.find(s=>kind(s)==="tool"&&s.name==="task");
  assert(task,"task tool missing");
  assert.equal(spans.filter(s=>kind(s)==="generation").length,3);
  const child = spans.find(s => s.parentSpanId === task.spanId && s.name === "verifier");
  assert.equal(kind(child), "agent");
  const byId=new Map(spans.map(s=>[s.spanId,s]));
  assert(spans.some(s=>{if(kind(s)!=="generation")return false; while(s.parentSpanId){if(s.parentSpanId===task.spanId)return true;s=byId.get(s.parentSpanId)}return false}),"missing subagent model ancestry");
  assert(!JSON.stringify(records).includes("verified answer"));
});
}
