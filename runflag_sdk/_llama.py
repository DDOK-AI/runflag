"""LlamaIndex dispatcher integration for process and context registrations."""

from __future__ import annotations

try:
    from llama_index_instrumentation import get_dispatcher
    from llama_index_instrumentation.event_handlers import BaseEventHandler
    from llama_index_instrumentation.span_handlers import NullSpanHandler
except ImportError as exc:
    raise ImportError("Install 'runflag[llamaindex]' or llama-index-instrumentation>=0.4") from exc

from ._tracking import Registrations, Tracker, usage

_active = Registrations("runflag_llamaindex")


def classify(label):
    method = label.rsplit(".", 1)[-1].removeprefix("a")
    if method in ("chat", "complete", "stream_chat", "stream_complete"):
        return "generation"
    if "embedding" in method:
        return "embedding"
    if "retrieve" in method:
        return "retriever"
    if method == "call" or method == "__call__" or "Tool." in label:
        return "tool"
    return "chain"


class _Spans(NullSpanHandler):
    """Keep in-flight state on the scoped Tracker, never on the global dispatcher."""

    def span_enter(self, id_, bound_args, parent_id=None, **kwargs):
        tracker = _active.get()
        if tracker is not None and not tracker._closed:
            label = id_.rsplit("-", 5)[0]
            tracker._start(id_, parent_id, label, classify(label), bound_args.arguments)

    def span_exit(self, id_, result=None, **kwargs):
        if tracker := _active.get():
            tracker._finish(id_, result, **usage(result, getattr(result, "raw", None)))

    def span_drop(self, id_, err=None, **kwargs):
        if tracker := _active.get():
            tracker._finish(id_, error=err or RuntimeError("Dropped span"))


class _Events(BaseEventHandler):
    def handle(self, event, **kwargs):
        tracker = _active.get()
        key = getattr(event, "span_id", None)
        if not tracker or not key:
            return
        name = type(event).__name__
        tracker._event(key, name, once="Progress" in name or "Stream" in name)
        if name in ("LLMChatEndEvent", "LLMCompletionEndEvent"):
            result = getattr(event, "response", None)
            with tracker._lock:
                span = tracker._runs.get(key)
            if span:
                with span._lock:
                    for k, v in usage(result, getattr(result, "raw", None)).items():
                        span._fields["gen_ai.usage." + k] = v


# One dispatcher pair for all registrations. The handlers never store credentials or a client.
get_dispatcher().add_span_handler(_Spans())
get_dispatcher().add_event_handler(_Events())


def attach(**options):
    return _active.attach(Tracker, **options)
