# RunFlag Python SDK

Python 3.12+ · OTLP/HTTP JSON · Optional framework integrations

Install the Community package with `uv pip install runflag`. Supply the HTTPS base URL in `RUNFLAG_ENDPOINT` and the ingestion bearer token in `RUNFLAG_API_KEY`. For a private CA, set `RUNFLAG_CA_FILE` to its PEM file. A loopback endpoint also accepts HTTP for testing.

## Register once at startup

Use `register(..., scope="process")` once per application worker. It covers existing and new threads, async tasks and streaming calls. Start tracing before the first request, then close the tracker at application shutdown after requests and streams have finished.

For LangChain, LangGraph and Deep Agents, install the plain wheel if your project already has `langchain-core>=1.7,<2`. For a new environment, run `uv pip install "runflag[langchain]"` and add your chosen framework. This example runs without a paid model.

```python
from runflag import register
from langchain_core.runnables import RunnableLambda

tracker = register("langchain", scope="process", session_id="jobs", user_id="worker")
chain = RunnableLambda(str.strip) | RunnableLambda(str.upper)
chain.invoke("check status")
chain.invoke("next job")

# At shutdown
tracker.close()
```

Choose one of `"langchain"`, `"langgraph"` or `"deepagents"` for the process default. They share a callback system. Repeating an identical registration returns the same tracker. A conflicting registration raises `RuntimeError`. To change the collector, credentials, capture policy or other settings, drain the work and close the old tracker first.

For a multi-user application, supply trusted identifiers on the root runnable. Nonempty string values in `metadata` override the process defaults for that run. Descendants inherit the root identity. Identifiers are exported as telemetry and do not provide authentication.

```python
result = await graph.ainvoke(
    inputs, config={"metadata": {"session_id": conversation_id, "user_id": account_id}}
)
```

A shared tracker's `last_trace_id` and `last_error` reflect the most recent activity across requests. For request-specific correlation use a scoped tracker. An explicit SDK handler takes precedence over automatic LangChain attachment. A scoped `register()` overrides the process default for new invocations within its context.

## Batch runs

Use one unique job ID across workers. Supply one opaque ID per input in the same order. The per-item configurations preserve the batch and item IDs on independent traces.

```python
from uuid import uuid4
from runflag import register

tracker = register("langgraph", scope="process", session_id="nightly", user_id="worker")
job = uuid4().hex
configs = tracker.batch_configs(job, item_ids, max_concurrency=8)
results = graph.batch(rows, config=configs, return_exceptions=True)
tracker.close()
```

For async workers use `await graph.abatch(rows, config=configs, return_exceptions=True)`. A Deep Agents graph accepts the same options. To retry a subset use the original job ID and item IDs with `batch_attempt=2, batch_size=len(rows)`. The size is the total planned item count across workers. Close the tracker once at shutdown after all attempts. Both sync and async examples use the global handler. Existing configs can provide `metadata.batch_id`, `batch_item_id`, `batch_size` and `batch_attempt` directly.

## LangChain, LangGraph and Deep Agents for a single request

```python
from runflag_sdk import CallbackHandler
from langchain_core.runnables import RunnableLambda
from langchain_core.language_models.fake_chat_models import FakeListChatModel

chain = RunnableLambda(str.strip) | FakeListChatModel(responses=["Done"])
handler = CallbackHandler(session_id="review-42", user_id="analyst")
result = chain.invoke("Check status", config={"callbacks": [handler]})
print(handler.last_trace_id)
```

Pass the callback to an individual invocation, or register once for the current execution context. For a compiled LangGraph application named `graph`, use the following pattern. The same pattern works with `register("deepagents", ...)` around an agent returned by `create_deep_agent`, or `register("langchain", ...)` around a runnable.

```python
from runflag import register

with register("langgraph", session_id="review-42", user_id="analyst") as tracker:
    graph.invoke({"messages": [{"role": "user", "content": "Check status"}]})
    print(tracker.last_trace_id)
```

The adapter uses [LangChain's configuration hook](https://reference.langchain.com/python/langchain-core/tracers/context/register_configure_hook) and preserves parent run IDs for parallel branches. Chain, graph node, retrieval, tool, task subagent and model callbacks publish start and end snapshots. Streaming also records a first-token event when the model emits it. Token counts come from the model response when available.

Use `async with register(...)` around `await agent.ainvoke(...)` or consume the entire `astream` iterator inside the block. A standalone `tracker = register(...)` activates immediately. Call `tracker.close()` in the same context after the last operation. To propagate a scoped override into an unmanaged thread, copy the context or call `register()` inside that thread.

## LlamaIndex

Install `llama-index-core>=0.14,<0.15` and `llama-index-instrumentation>=0.4,<1` or select the `[llamaindex]` wheel extra. The [LlamaIndex instrumentation dispatcher](https://developers.llamaindex.ai/python/llamaagents/workflows/observability/) reports nested spans and events. Use `register("llamaindex", scope="process", session_id="jobs", user_id="worker")` at startup or the following scoped registration for one request.

```python
from runflag import register
from llama_index.core.llms import MockLLM

with register("llamaindex", session_id="review-42", user_id="analyst"):
    MockLLM().complete("Check status")
```

## OpenAI Agents SDK

Install `openai-agents`. Register the [native tracing processor](https://openai.github.io/openai-agents-python/tracing/) once before starting workers. The processor receives workflow, agent, tool, handoff and generation events. Trace metadata accepts opaque `batch_id`, `batch_item_id`, `batch_size` and `batch_attempt` values. The worker retains its own configured user and session defaults unless trusted trace metadata overrides them.

```python
from agents import RunConfig, Runner
from runflag import register

tracker = register("openai_agents", scope="process", session_id="weekly", user_id="worker")
config = RunConfig(trace_metadata={"batch_id": "week-12", "batch_item_id": "42", "batch_size": 50})
result = await Runner.run(agent, prompt, run_config=config)
# Once at worker shutdown, after all runs finish
tracker.close()
```

Registration adds a processor. It preserves other exporters, including the framework's default remote exporter. Configure the application's export policy before registration. Disabling all framework tracing suppresses RunFlag events too. Model usage comes from generation or response spans when provided by the runtime. Aggregate usage on task and turn spans does not count a second time.

## More Python agent frameworks

Use the OpenTelemetry SDK provider that receives your framework's spans. Each named adapter filters the provider to the corresponding instrumentation scopes. Set up the provider and instrumentation before launching tasks, then call `tracker.close()` at shutdown.

| Framework | Startup configuration |
|---|---|
| [Pydantic AI](https://ai.pydantic.dev/api/models/instrumented/) | Register `"pydantic_ai"`. Set `agent.instrument = InstrumentationSettings(tracer_provider=tracker.tracer_provider, include_content=False)` from `pydantic_ai.models.instrumented`. |
| Google ADK | Register `"google_adk"` with the application's configured global provider before running the agent. |
| Semantic Kernel | Register `"semantic_kernel"` with the application's configured global provider before invoking kernel functions. |
| CrewAI | Register `"crewai"`. Install `openinference-instrumentation-crewai` and call `CrewAIInstrumentor().instrument(tracer_provider=tracker.tracer_provider)` from `openinference.instrumentation.crewai` once. |

For example, if the application owns a fresh process and has no existing global provider, initialize it once before importing the ADK runtime.

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from runflag import register

provider = TracerProvider()
trace.set_tracer_provider(provider)
tracker = register("google_adk", scope="process", tracer_provider=provider, session_id="jobs", user_id="worker")
```

Use the generic `opentelemetry` adapter when multiple frameworks or separate model instrumentors share a provider. The named adapters only receive spans the framework emits. A separate model instrumentor may be necessary for token usage. To associate a sampled root span with an existing batch, set `runflag.batch.id`, `runflag.batch.item_id`, `runflag.batch.size` and `runflag.batch.attempt` attributes. Use stable opaque IDs and positive integer sizes and attempts.

## Native OpenTelemetry and OpenInference

Install `opentelemetry-sdk>=1.30,<2` or select the `[opentelemetry]` wheel extra. Pass the [SDK tracer provider](https://opentelemetry-python.readthedocs.io/en/latest/sdk/trace.html) already used by the application or its instrumentors. If omitted, the adapter uses an existing SDK global provider or exposes an isolated provider via `tracker.tracer_provider`. It never replaces the process global provider.

```python
from runflag import register
from opentelemetry.sdk.trace import TracerProvider

provider = TracerProvider()
with register("opentelemetry", tracer_provider=provider, session_id="review-42", user_id="analyst"):
    tracer = provider.get_tracer("my-agent")
    with tracer.start_as_current_span("review") as root:
        with tracer.start_as_current_span("lookup", attributes={"openinference.span.kind": "TOOL"}):
            pass
```

The processor sends live starts and exports events with final snapshots, retaining sampled span IDs and timestamps. It maps OpenInference operation types, model and tool names, and token counts into the dashboard. End spans inside the registration.

For all threads using the same provider, use `register("opentelemetry", scope="process", tracer_provider=provider, session_id="jobs", user_id="worker")`. Each provider supports one process default across the OpenTelemetry adapters. Generic OpenTelemetry and AutoGen include **all sampled spans** from that provider. Choose a dedicated provider for isolated telemetry.

For AutoGen Core, register before creating the runtime and call `tracker.close()` after `await runtime.stop_when_idle()`. For AgentChat, configure the application's global OpenTelemetry SDK provider before registration and before creating agents.

```python
from runflag import register
from autogen_core import SingleThreadedAgentRuntime

tracker = register("autogen", scope="process", session_id="jobs", user_id="worker")
runtime = SingleThreadedAgentRuntime(tracer_provider=tracker.tracer_provider)
```

## Data and delivery

The adapters accept optional `client=Client(...)`, `harness="my-agent"` and `capture_content=True`. Content capture is off by default. Names, IDs, graph steps, usage and event names are sent, so keep sensitive values out of names. Enabling capture also sends inputs, outputs and exception details, or raw span attributes with OpenTelemetry. Transport requests are synchronous and retries can add latency. For framework adapters, an exhausted transport error is available on `tracker.last_error` while agent execution continues. No local spool is created.

## Manual tracing

Manual spans use only the Python standard library.

```python
from runflag import Client

client = Client()
with client.turn("Review", session_id="review-42", user_id="analyst", harness="python") as turn:
    turn.log("Review started")
    with turn.subagent("Verifier") as verifier:
        with verifier.tool("search") as tool:
            tool.log("Evidence located", matches=3)
        with verifier.model("review-model") as model:
            model.finish("Confirmed", input_tokens=25, output_tokens=4)
    turn.finish({"decision": "approve"})
```

Each context sends its start before returning control. An exception records the failure and propagates. A normal exit closes the span automatically. Call `finish` at the end when reporting a result or token counts. Use `async with`, `await turn.alog(...)` and `await turn.afinish(...)` in async code. Read `turn.trace_id` and `turn.span_id` for correlation.

The client accepts explicit `endpoint`, `api_key`, `ca_file`, `timeout` (seconds, default 5) and `retries` (default 2). Each event waits for acknowledgement and retries transient errors using the same trace, span and sequence. Exhausted retries or rejected requests raise `ExportError`. Inputs, outputs, event fields and exception messages are sent to the server. Use JSON-compatible values and omit sensitive content.

## Reproduce framework tests

From the repository root, use isolated environments. Tests use local models and an in-memory or loopback transport.

```powershell
uv run --no-project --python 3.13 --with ./sdk/python --with pytest --with langchain-core==1.9.4 --with langgraph==1.3.3 --with deepagents==0.7.49 --with llama-index-core==0.14.26 --with llama-index-instrumentation==0.6.0 --with opentelemetry-sdk==1.46.1 python -m pytest -q sdk/python/tests/test_frameworks.py
uv run --no-project --python 3.12 --with ./sdk/python --with pytest --with autogen-core==0.7.5 --with autogen-agentchat==0.7.5 --with opentelemetry-sdk==1.46.1 python -m pytest -q sdk/python/tests/test_autogen.py
uv run --no-project --python 3.12 --with ./sdk/python --with pytest --with pydantic-ai-slim==2.81.0 --with openai-agents==0.27.0 --with opentelemetry-sdk==1.46.1 python -m pytest -q sdk/python/tests/test_other_frameworks.py -k "provider_filter or pydantic or openai_agents"
uv run --no-project --python 3.12 --with ./sdk/python --with pytest --with google-adk==2.16.1 --with semantic-kernel==1.48.0 python -m pytest -q sdk/python/tests/test_other_frameworks.py -k "test_framework and (google_adk or semantic_kernel)"
uv run --no-project --python 3.12 --with ./sdk/python --with pytest --with crewai==1.15.52 --with openinference-instrumentation-crewai==1.1.33 python -m pytest -q sdk/python/tests/test_other_frameworks.py -k "test_framework and crewai"
```

## FastAPI and remote agents

Install with Python 3.12+ in the application environment, separate from a private dashboard installation.

```sh
python -m pip install "runflag[http]>=0.1.3" fastapi httpx uvicorn
```

Set RUNFLAG_ENDPOINT and RUNFLAG_API_KEY for the same workspace on each service. Use a distinct harness per service. Register once before the worker handles requests. Skip any instrumentation already installed, and pass the existing SDK provider to register if applicable.

```python
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from runflag import register

app = FastAPI()
tracker = register("otel", scope="process", session_id="backend",
                   user_id="service", harness="api")
provider = tracker.tracer_provider
FastAPIInstrumentor.instrument_app(app, tracer_provider=provider,
                                   exclude_spans=["receive", "send"])
HTTPXClientInstrumentor().instrument(tracer_provider=provider)
tracer = provider.get_tracer("api")

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/agent")
def agent():
    with tracer.start_as_current_span("retrieve"):
        return {"ok": True}
```

HTTPX injects W3C traceparent into outbound calls. FastAPI extracts the context so an instrumented call to POST /agent creates a child server span and a nested retrieve span. Only propagate context to trusted targets. For queues, inject into message metadata and pass extract(metadata) as the context of the consumer span. Separate trace IDs cannot be joined by a session ID. Close tracker.close() after draining requests at worker shutdown.
