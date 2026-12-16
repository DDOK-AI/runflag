// Local stand-in for an OpenAI-compatible model API. It never reaches the network.
// Script: call a transfer/handoff tool first if offered, then the first other tool,
// then answer. Supports Chat Completions, Responses and Gemini, streaming and not.
import { createServer } from "node:http";
import { once } from "node:events";

const usage = { prompt: 11, completion: 7 };

const isTransfer = name => /^transfer_to|^agent-/i.test(name);

function plan(tools, history, transferArgs = {}) {
  // history: [{ name }] of tool calls already answered, oldest first.
  const names = tools.map(t => t.name).filter(Boolean);
  const transfer = names.find(isTransfer);
  if (transfer && !history.some(h => isTransfer(h.name))) return { tool: transfer, args: transferArgs };
  const other = names.find(n => !isTransfer(n));
  if (other && !history.some(h => h.name === other)) return { tool: other, args: { city: "Seoul" } };
  return { text: "Sunny in Seoul." };
}

function chatHistory(messages) {
  const names = new Map();
  const out = [];
  for (const m of messages ?? []) {
    for (const call of m.tool_calls ?? []) names.set(call.id, call.function?.name);
    if (m.role === "tool") out.push({ name: names.get(m.tool_call_id) ?? "", output: m.content });
  }
  return out;
}

function responsesHistory(input) {
  const names = new Map();
  const out = [];
  for (const item of Array.isArray(input) ? input : []) {
    if (item.type === "function_call") names.set(item.call_id, item.name);
    if (item.type === "function_call_output") out.push({ name: names.get(item.call_id) ?? "", output: item.output });
  }
  return out;
}

let seq = 0;
const id = prefix => prefix + "_" + (++seq).toString(36);

function sse(response, events) {
  response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
  for (const [event, data] of events) {
    if (event) response.write("event: " + event + "\n");
    response.write("data: " + (typeof data === "string" ? data : JSON.stringify(data)) + "\n\n");
  }
  response.end();
}

function chat(body, response, options) {
  const tools = (body.tools ?? []).map(t => ({ name: t.function?.name }));
  const step = plan(tools, chatHistory(body.messages), options.transferArgs);
  const model = body.model ?? "mock-model";
  const call = step.tool && { id: id("call"), type: "function", function: { name: step.tool, arguments: JSON.stringify(step.args) } };
  const finish = call ? "tool_calls" : "stop";
  const u = { prompt_tokens: usage.prompt, completion_tokens: usage.completion, total_tokens: usage.prompt + usage.completion };
  const base = { id: id("chatcmpl"), created: Math.floor(Date.now() / 1000), model };
  if (!body.stream) {
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify({ ...base, object: "chat.completion", usage: u, choices: [{
      index: 0, finish_reason: finish,
      message: { role: "assistant", content: call ? null : step.text, ...(call ? { tool_calls: [call] } : {}) },
    }] }));
    return;
  }
  const chunk = (delta, finish_reason = null, extra = {}) =>
    [null, { ...base, object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason }], ...extra }];
  sse(response, [
    chunk({ role: "assistant", content: "" }),
    call ? chunk({ tool_calls: [{ index: 0, ...call }] }) : chunk({ content: step.text }),
    chunk({}, finish),
    [null, { ...base, object: "chat.completion.chunk", choices: [], usage: u }],
    [null, "[DONE]"],
  ]);
}

function responses(body, response, options) {
  const tools = (body.tools ?? []).map(t => ({ name: t.name ?? t.function?.name }));
  const step = plan(tools, responsesHistory(body.input), options.transferArgs);
  const item = step.tool
    ? { type: "function_call", id: id("fc"), call_id: id("call"), name: step.tool, arguments: JSON.stringify(step.args), status: "completed" }
    : { type: "message", id: id("msg"), role: "assistant", status: "completed",
        content: [{ type: "output_text", text: step.text, annotations: [] }] };
  const result = {
    id: id("resp"), object: "response", created_at: Math.floor(Date.now() / 1000), status: "completed",
    model: body.model ?? "mock-model", output: [item], parallel_tool_calls: true, tool_choice: "auto", tools: [],
    usage: { input_tokens: usage.prompt, output_tokens: usage.completion, total_tokens: usage.prompt + usage.completion,
      input_tokens_details: { cached_tokens: 0 }, output_tokens_details: { reasoning_tokens: 0 } },
  };
  if (!body.stream) {
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify(result));
    return;
  }
  let n = 0;
  const ev = (type, data) => [type, { type, sequence_number: n++, ...data }];
  const created = { ...result, status: "in_progress", output: [] };
  const events = [ev("response.created", { response: created }), ev("response.in_progress", { response: created })];
  if (item.type === "function_call") {
    events.push(ev("response.output_item.added", { output_index: 0, item: { ...item, arguments: "", status: "in_progress" } }));
    events.push(ev("response.function_call_arguments.delta", { output_index: 0, item_id: item.id, delta: item.arguments }));
    events.push(ev("response.function_call_arguments.done", { output_index: 0, item_id: item.id, arguments: item.arguments }));
  } else {
    events.push(ev("response.output_item.added", { output_index: 0, item: { ...item, content: [], status: "in_progress" } }));
    events.push(ev("response.content_part.added", { output_index: 0, item_id: item.id, content_index: 0, part: { type: "output_text", text: "", annotations: [] } }));
    events.push(ev("response.output_text.delta", { output_index: 0, item_id: item.id, content_index: 0, delta: step.text }));
    events.push(ev("response.output_text.done", { output_index: 0, item_id: item.id, content_index: 0, text: step.text }));
    events.push(ev("response.content_part.done", { output_index: 0, item_id: item.id, content_index: 0, part: item.content[0] }));
  }
  events.push(ev("response.output_item.done", { output_index: 0, item }));
  events.push(ev("response.completed", { response: result }));
  sse(response, events);
}

// Gemini generateContent / streamGenerateContent (used through GOOGLE_GEMINI_BASE_URL).
function gemini(body, response, stream, model, options) {
  const tools = (body.tools ?? []).flatMap(t => t.functionDeclarations ?? []).map(f => ({ name: f.name }));
  const history = [];
  for (const content of body.contents ?? []) {
    for (const part of content.parts ?? []) {
      if (part.functionResponse) history.push({ name: part.functionResponse.name });
      // ADK replays another agent's calls as context text.
      for (const m of String(part.text ?? "").matchAll(/transfer_to_\w+/g)) history.push({ name: m[0] });
    }
  }
  const step = plan(tools, history, options.transferArgs);
  const result = {
    candidates: [{ index: 0, finishReason: "STOP", content: { role: "model", parts: step.tool
      ? [{ functionCall: { id: id("call"), name: step.tool, args: step.args } }] : [{ text: step.text }] } }],
    usageMetadata: { promptTokenCount: usage.prompt, candidatesTokenCount: usage.completion,
      totalTokenCount: usage.prompt + usage.completion },
    modelVersion: model, responseId: id("resp"),
  };
  if (stream) return sse(response, [[null, result]]);
  response.setHeader("Content-Type", "application/json");
  response.end(JSON.stringify(result));
}

/** Start the server. `requests` records each call's path for assertions. */
export async function startMockModel(options = {}) {
  const requests = [];
  const server = createServer(async (request, response) => {
    let raw = "";
    for await (const chunk of request) raw += chunk;
    const body = raw ? JSON.parse(raw) : {};
    requests.push({ path: request.url, stream: !!body.stream || request.url.includes("stream") });
    if (request.url.endsWith("/chat/completions")) return chat(body, response, options);
    if (request.url.endsWith("/responses")) return responses(body, response, options);
    const g = /\/models\/([^/:]+):(generateContent|streamGenerateContent)/.exec(request.url);
    if (g) return gemini(body, response, g[2] === "streamGenerateContent", g[1], options);
    response.statusCode = 404;
    response.end("{}");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = "http://127.0.0.1:" + server.address().port;
  return { origin, url: origin + "/v1", requests, usage, close: () => server.close() };
}
