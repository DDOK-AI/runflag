"""Native OpenAI Agents processor. Leave the application's other processors in place."""

from __future__ import annotations

import threading
import weakref
from collections.abc import Mapping

try:
    from agents.tracing import TracingProcessor, add_trace_processor
except ImportError as exc:
    raise ImportError("Install openai-agents for the openai_agents adapter") from exc

from ._batch import _batch_fields
from ._tracking import Registrations, Tracker, usage

_active = Registrations("runflag_openai_agents")
_lock = threading.Lock()
_processor = None
_kinds = {
    "agent": "agent",
    "generation": "generation",
    "response": "generation",
    "function": "tool",
    "handoff": "agent",
    "mcp_tools": "tool",
}


class _Processor(TracingProcessor):
    def __init__(self):
        self.owners = weakref.WeakValueDictionary()
        self.lock = threading.Lock()

    def on_trace_start(self, trace):
        tracker = _active.get()
        if tracker and not tracker._closed:
            with self.lock:
                self.owners[trace.trace_id] = tracker
            metadata = getattr(trace, "metadata", None)
            metadata = metadata if isinstance(metadata, Mapping) else {}
            tracker._start(
                trace.trace_id,
                None,
                trace.name or "Workflow",
                "agent",
                metadata=metadata,
                **_batch_fields(metadata),
            )

    def on_trace_end(self, trace):
        with self.lock:
            tracker = self.owners.pop(trace.trace_id, None)
        if tracker:
            tracker._finish(trace.trace_id)

    def on_span_start(self, span):
        with self.lock:
            tracker = self.owners.get(span.trace_id)
        if not tracker:
            return
        data = span.span_data
        kind = _kinds.get(data.type, "chain")
        name = getattr(data, "name", None) or getattr(data, "model", None) or data.type
        tracker._start(
            span.span_id,
            span.parent_id or span.trace_id,
            name,
            kind,
            getattr(data, "input", None),
            **{"openai.agents.span_type": data.type},
        )

    def on_span_end(self, span):
        with self.lock:
            tracker = self.owners.get(span.trace_id)
        if not tracker:
            return
        data = span.span_data
        response = getattr(data, "response", None)
        tokens = {}
        if data.type in ("generation", "response"):
            # Turn and task spans can contain the same usage in aggregate.
            tokens = usage(data, response)
            model = getattr(response, "model", None) or getattr(data, "model", None)
            if model:
                with tracker._lock:
                    tracked = tracker._runs.get(span.span_id)
                if tracked:
                    with tracked._lock:
                        tracked._fields["gen_ai.request.model"] = model
        output = None
        if tracker._capture:
            output = getattr(response, "output_text", None) or getattr(
                data, "output", None
            )
        error = RuntimeError("OpenAI Agents span failed") if span.error else None
        tracker._finish(span.span_id, outputs=output, error=error, **tokens)

    def shutdown(self):
        pass

    def force_flush(self):
        pass


def attach(**options):
    global _processor
    with _lock:
        if _processor is None:
            processor = _Processor()
            add_trace_processor(processor)
            _processor = processor
        return _active.attach(Tracker, **options)
