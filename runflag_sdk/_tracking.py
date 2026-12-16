"""Framework-independent lifecycle. Run IDs, not thread-local stacks, track concurrent branches."""

from __future__ import annotations

import math
import os
import threading
from collections.abc import Mapping
from contextlib import ExitStack
from contextvars import ContextVar
from itertools import islice

from . import Client, ExportError, Span


class Registrations:
    """One context override and one process default per adapter or provider."""

    def __init__(self, name):
        self.scoped = ContextVar(name, default=None)
        self._lock = threading.Lock()
        self._default = None
        self._settings = None

    def get(self):
        return self.scoped.get() or self._default

    def attach(self, factory, *, global_scope, framework, **options):
        if not global_scope:
            return factory(**options)._install(self.scoped)
        client = options.get("client")
        # Compare client identity, not a potentially user-defined __eq__. For
        # an implicit client detect changed credentials or destination too.
        source = id(client) if client is not None else tuple(
            os.getenv("RUNFLAG_" + key) for key in ("ENDPOINT", "API_KEY", "CA_FILE")
        )
        settings = (framework, {**options, "client": source})
        with self._lock:
            if self._default is not None:
                if settings != self._settings:
                    raise RuntimeError("A different global tracker is active. Call close() before changing it.")
                return self._default
            tracker = factory(**options)
            tracker._global = self
            self._settings = settings
            self._default = tracker
            return tracker

    def detach(self, tracker):
        with self._lock:
            if self._default is tracker:
                self._default = self._settings = None


def content(value, depth=0):
    """Bound opt-in content. Avoid dumping clients, configs and other arbitrary objects."""
    if depth > 8:
        return "..."
    if isinstance(value, str):
        return value[:4096]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {
            str(k)[:128]: content(v, depth + 1)
            for k, v in islice(value.items(), 32)
            if str(k).lower()
            not in ("self", "cls", "config", "callbacks", "api_key", "token", "password", "authorization")
        }
    if isinstance(value, (list, tuple)):
        return [content(v, depth + 1) for v in value[:32]]
    for field in ("content", "page_content", "text", "response"):
        data = getattr(value, field, None)
        if data is not None:
            return content(data, depth + 1)
    return type(value).__name__


def usage(*candidates, depth=0):
    if depth > 4:
        return {}
    for obj in candidates:
        if obj is None:
            continue
        if isinstance(obj, Mapping):
            get = obj.get
        else:

            def get(field, candidate=obj):
                return getattr(candidate, field, None)

        result = {}
        for target, keys in (
            ("input_tokens", ("input_tokens", "prompt_tokens")),
            ("output_tokens", ("output_tokens", "completion_tokens")),
        ):
            for key in keys:
                n = get(key)
                if type(n) is int and n >= 0:
                    result[target] = n
                    break
        if result:
            return result
        for key in ("usage_metadata", "token_usage", "usage", "response_metadata", "additional_kwargs"):
            sub = get(key)
            if sub is not None and sub is not obj:
                found = usage(sub, depth=depth + 1)
                if found:
                    return found
    return {}


class Tracker:
    """A registration can be installed for a context, or used as an explicit handler."""

    def __init__(self, *, session_id, user_id, harness, client=None, capture_content=False):
        if not all(isinstance(v, str) and v.strip() for v in (user_id, session_id, harness)):
            raise ValueError("session_id, user_id and harness must be nonempty strings")
        self._client = client if client is not None else Client()
        self._session, self._user, self._harness = session_id, user_id, harness
        self._capture = capture_content
        self._lock = threading.RLock()
        self._runs = {}
        self._registration = None
        self._global = None
        self._closed = False
        self.last_trace_id = None
        self.last_error = None

    def _install(self, variable):
        self._registration = (variable, variable.set(self))
        return self

    def __enter__(self):
        if self._closed:
            raise RuntimeError("Registration closed")
        return self

    def __exit__(self, exc_type, error, tb):
        self.close()

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, exc_type, error, tb):
        self.close()

    def close(self):
        if self._global is not None:
            self._global.detach(self)
        if self._registration:
            var, token = self._registration
            if var.get() is not self:
                raise RuntimeError("Close registrations in reverse order in their original context")
            var.reset(token)
            self._registration = None
        with self._lock:
            self._closed = True
            pending = list(self._runs)
        for key in reversed(pending):
            self._finish(key, error=RuntimeError("Registration closed before run completed"))

    def _start(self, key, parent_id, name, kind, inputs=None, *, metadata=None, **attrs):
        # Hold only this span's lock across the synchronous send. In particular
        # a slow collector must not serialize unrelated runs on other threads.
        with ExitStack() as locks:
            span = self._reserve(locks, key, parent_id, name, kind, inputs, metadata, attrs)
            if span is None:
                return
            try:
                span.__enter__()
            except ExportError as exc:
                self.last_error = exc
                # Still emit the complete span when transport recovers.
                span._sequence = 1

    def _reserve(self, locks, key, parent_id, name, kind, inputs, metadata, attrs):
        with self._lock:
            if self._closed or key in self._runs:
                return
            parent = self._runs.get(parent_id)
            if kind == "chain" and (
                not parent
                or name in ("LangGraph", "AgentExecutor")
                or parent._fields.get("gen_ai.tool.name") == "task"
            ):
                kind = "agent"
            session, user = self._session, self._user
            if parent:
                session, user = parent._session, parent._user
                # A child cannot move to a different batch via nested metadata.
                if "runflag.batch.id" in parent._fields:
                    for field in ("id", "item_id", "size", "attempt"):
                        attr = "runflag.batch." + field
                        if attr in parent._fields:
                            attrs[attr] = parent._fields[attr]
            elif self._global is not None and metadata:
                if isinstance(value := metadata.get("session_id"), str) and value.strip():
                    session = value
                if isinstance(value := metadata.get("user_id"), str) and value.strip():
                    user = value
            span = Span(
                self._client,
                name,
                session,
                user,
                self._harness,
                parent=parent,
                kind=kind,
                input=content(inputs) if self._capture else None,
                attributes={
                    "runflag.run_id": str(key),
                    "openinference.span.kind": "LLM" if kind == "generation" else kind.upper(),
                    **attrs,
                },
            )
            locks.enter_context(span._lock)
            self._runs[key] = span
            if parent is None:
                self.last_trace_id = span.trace_id
            return span

    def _event(self, key, name, *, once=False, **fields):
        with self._lock:
            span = self._runs.get(key)
        if span is None:
            return
        with span._lock:
            # Retry markers and custom events can precede the first token.
            if span._closed or (once and name in getattr(span, "_once_events", ())):
                return
            try:
                span.log(name, **fields)
                if once:
                    if not hasattr(span, "_once_events"):
                        span._once_events = set()
                    span._once_events.add(name)
            except ExportError as exc:
                self.last_error = exc

    def _finish(self, key, outputs=None, *, error=None, **tokens):
        with self._lock:
            span = self._runs.pop(key, None)
        if not span:
            return
        with span._lock:
            try:
                if error is not None:
                    reason = error if self._capture else RuntimeError(type(error).__name__)
                    span._emit(done=True, error=reason)
                else:
                    span.finish(content(outputs) if self._capture else None, **tokens)
            except ExportError as exc:
                self.last_error = exc
