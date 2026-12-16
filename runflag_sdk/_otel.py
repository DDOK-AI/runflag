"""OpenTelemetry SDK bridge retaining native trace IDs, parent IDs, timestamps and events."""

from __future__ import annotations

import threading
import weakref

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
except ImportError as exc:
    raise ImportError(
        "Install 'runflag[opentelemetry]' or opentelemetry-sdk>=1.30"
    ) from exc

from . import ExportError, _attributes
from ._batch import _batch_fields
from ._tracking import Registrations, Tracker

_SAFE = {
    "http.request.method",
    "http.response.status_code",
    "http.method",
    "http.status_code",
    "http.route",
    "openinference.span.kind",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.tool.name",
    "gen_ai.agent.name",
    "gen_ai.provider.name",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "llm.token_count.prompt",
    "llm.token_count.completion",
    "llm.model_name",
    "tool.name",
    "langgraph_node",
    "langgraph_step",
    "exception.type",
}
_KINDS = {
    "AGENT": "agent",
    "LLM": "generation",
    "RETRIEVER": "retriever",
    "EMBEDDING": "embedding",
    "TOOL": "tool",
    "CHAIN": "chain",
    "RERANKER": "reranker",
}
_SCOPES = {
    "googleadk": ("gcp.vertex.agent", "google.adk"),
    "semantickernel": ("semantic_kernel",),
    "crewai": ("openinference.instrumentation.crewai", "crewai"),
    "pydanticai": ("pydantic-ai", "pydantic_ai"),
}
_OPERATIONS = {
    "invoke_agent": "agent",
    "invoke_workflow": "workflow",
    "invoke_runner": "chain",
    "execute_tool": "tool",
    "chat": "generation",
    "generate_content": "generation",
    "text_completion": "generation",
    "embeddings": "embedding",
    "retrieval": "retriever",
}
_processors = weakref.WeakKeyDictionary()
_lock = threading.Lock()
_isolated_provider = None


def _attrs(values, capture):
    return {
        k: v
        for k, v in (values or {}).items()
        if (capture or k in _SAFE)
        and not k.startswith(("langfuse.", "coding_agent.", "runflag."))
    }


class _Processor(SpanProcessor):
    def __init__(self):
        self.active = Registrations("runflag_otel")
        self.owners = weakref.WeakValueDictionary()
        self.lock = threading.Lock()

    def on_start(self, span, parent_context=None):
        tracker = self.active.get()
        if tracker and not tracker._closed and tracker._accepts(span):
            with self.lock:
                self.owners[span.context.span_id] = tracker
            tracker._export(span, False)

    def on_end(self, span):
        with self.lock:
            tracker = self.owners.pop(span.context.span_id, None)
        if tracker:
            tracker._export(span, True)


class _Registration(Tracker):
    def __init__(self, *, adapter, **options):
        super().__init__(**options)
        self._adapter = adapter

    def _accepts(self, span):
        prefixes = _SCOPES.get(self._adapter)
        if not prefixes:
            return True
        scope = getattr(span.instrumentation_scope, "name", "")
        return any(scope == p or scope.startswith(p + ".") for p in prefixes) or (
            self._adapter == "semantickernel" and scope.startswith("agent_runtime ")
        )

    def _framework_fields(self, payload, attrs):
        operation = attrs.get("gen_ai.operation.name")
        kind = _OPERATIONS.get(str(operation))
        if kind:
            attrs.setdefault("langfuse.observation.type", kind)
        if self._adapter == "crewai" and not self._capture:
            # Crew task labels may incorporate part of a user's prompt.
            payload["name"] = "CrewAI " + attrs.get("langfuse.observation.type", "step")
        if self._adapter in ("googleadk", "pydanticai") and operation in (
            "invoke_agent",
            "invoke_workflow",
            "invoke_runner",
        ):
            # Request spans already own these tokens. Keep totals as non-billable metadata.
            for key in list(attrs):
                if key.startswith("gen_ai.usage."):
                    attrs[
                        "gen_ai.aggregated_usage." + key.removeprefix("gen_ai.usage.")
                    ] = attrs.pop(key)

    def _autogen_fields(self, span, payload, attrs):
        # AgentChat uses GenAI conventions. Core transports a message between
        # traces via an OTel Link, and starts a child 'process' span per handler.
        scope = getattr(span.instrumentation_scope, "name", "")
        if scope == "autogen-core":
            kind = {
                "create_agent": "agent",
                "invoke_agent": "agent",
                "execute_tool": "tool",
            }.get(attrs.get("gen_ai.operation.name"))
            if kind:
                attrs["langfuse.observation.type"] = kind
            return
        if not scope.startswith("autogen "):
            return
        op = span.attributes.get("messaging.operation")
        if op not in ("create", "publish", "process", "receive"):
            return
        attrs["messaging.operation"] = op
        attrs["langfuse.observation.type"] = "agent" if op == "process" else "chain"
        if not self._capture:
            # AutoGen appends the instance key / topic source to every name.
            payload["name"] = span.name.partition(".(")[0]
        if op == "process":
            attrs["gen_ai.operation.name"] = "invoke_agent"
            if agent := span.attributes.get("recipient_agent_type"):
                attrs["gen_ai.agent.name"] = agent
        links = payload.get("links", [])
        if (
            "parentSpanId" not in payload
            and len(links) == 1
            and links[0]["traceId"] != payload["traceId"]
        ):
            attrs["coding_agent.parent_trace_id"] = links[0]["traceId"]

    def _export(self, span, done):
        attrs = _attrs(span.attributes, self._capture)
        kind = _KINDS.get(str(attrs.get("openinference.span.kind", "")).upper())
        if kind:
            attrs["langfuse.observation.type"] = kind
        for old, new in (
            ("llm.model_name", "gen_ai.request.model"),
            ("tool.name", "gen_ai.tool.name"),
            ("llm.token_count.prompt", "gen_ai.usage.input_tokens"),
            ("llm.token_count.completion", "gen_ai.usage.output_tokens"),
        ):
            if old in attrs:
                attrs.setdefault(new, attrs[old])
        attrs.update(
            {
                "langfuse.session.id": self._session,
                "langfuse.user.id": self._user,
                "langfuse.trace.metadata.agent": self._harness,
                "coding_agent.live": True,
                "coding_agent.sequence": 2 if done else 1,
                "coding_agent.timing.has_end": done,
            }
        )
        payload = {
            "traceId": f"{span.context.trace_id:032x}",
            "spanId": f"{span.context.span_id:016x}",
            "name": span.name,
            "startTimeUnixNano": str(span.start_time),
        }
        if span.parent and span.parent.is_valid:
            payload["parentSpanId"] = f"{span.parent.span_id:016x}"
        links = [
            {
                "traceId": f"{link.context.trace_id:032x}",
                "spanId": f"{link.context.span_id:016x}",
                "attributes": _attributes(_attrs(link.attributes, self._capture)),
            }
            for link in span.links
            if link.context.is_valid
        ]
        if links:
            payload["links"] = links
        if self._adapter == "autogen":
            self._autogen_fields(span, payload, attrs)
        elif self._adapter in _SCOPES:
            self._framework_fields(payload, attrs)
        if "parentSpanId" not in payload:
            values = span.attributes or {}
            if "runflag.batch.id" in values:
                attrs.update(
                    _batch_fields(
                        {
                            "batch_" + key: values.get("runflag.batch." + key)
                            for key in ("id", "item_id", "size", "attempt")
                        }
                    )
                )
            attrs["langfuse.trace.metadata.complete"] = done
            if "coding_agent.parent_trace_id" not in attrs:
                self.last_trace_id = payload["traceId"]
        if done:
            payload["endTimeUnixNano"] = str(span.end_time)
            payload["status"] = {
                "code": 2 if span.status.status_code == trace.StatusCode.ERROR else 1
            }
            if self._capture and span.status.description:
                payload["status"]["message"] = span.status.description
            payload["events"] = [
                {
                    "name": e.name,
                    "timeUnixNano": str(e.timestamp),
                    "attributes": _attributes(_attrs(e.attributes, self._capture)),
                }
                for e in span.events
            ]
        payload["attributes"] = _attributes(attrs)
        try:
            self._client._send(payload, self._harness)
        except ExportError as error:
            self.last_error = error


def attach(provider, **options):
    global _isolated_provider
    with _lock:
        if provider is None:
            provider = trace.get_tracer_provider()
            if not isinstance(provider, TracerProvider):
                # Repeated startup calls must resolve to the same provider.
                # Never mutate OpenTelemetry's write-once global provider.
                if _isolated_provider is None and options["global_scope"]:
                    _isolated_provider = TracerProvider()
                provider = _isolated_provider or TracerProvider()
        if provider not in _processors:
            processor = _Processor()
            provider.add_span_processor(processor)
            _processors[provider] = processor
        tracker = _processors[provider].active.attach(_Registration, **options)
        tracker.tracer_provider = provider
        return tracker
