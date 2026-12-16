"""Stream agent turns, tool calls and model usage to a remote OTLP/HTTP collector."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import secrets
import ssl
import threading
import time
from typing import Any, final
from urllib.parse import urlsplit

__all__ = ["Client", "ExportError", "Span", "register", "register_global", "track_provider_batch"]


def track_provider_batch(
    provider: str,
    provider_batch_id: str,
    *,
    client: Client | None = None,
    batch_id: str | None = None,
    label: str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    capture_content: bool = False,
) -> dict:
    """Ask the collector to follow an OpenAI or Anthropic Batch API job until it ends.

    The collector polls the provider with its own server-side key and files each
    request's result under ``batch_id`` (default: the provider's batch ID).
    Returns the registration, for example ``{"id": 3, "batch_id": ..., "status": "submitted"}``.
    """
    from ._provider_batch import track

    return track(
        client or Client(),
        provider,
        provider_batch_id,
        batch_id=batch_id,
        label=label,
        session_id=session_id,
        user_id=user_id,
        capture_content=capture_content,
    )


def __getattr__(name):
    if name == "CallbackHandler":
        from ._langchain import CallbackHandler

        return CallbackHandler
    raise AttributeError(name)


def register(
    framework: str = "langchain",
    *,
    client: Client | None = None,
    session_id: str,
    user_id: str,
    harness: str | None = None,
    capture_content: bool = False,
    tracer_provider: Any = None,
):
    """Activate the adapter in this context. Use with/async with or call close()."""
    return _register(framework, client, session_id, user_id, harness, capture_content, tracer_provider, False)


def register_global(
    framework: str = "langchain",
    *,
    client: Client | None = None,
    session_id: str,
    user_id: str,
    harness: str | None = None,
    capture_content: bool = False,
    tracer_provider: Any = None,
):
    """Install a process default for this adapter. Call close() once at application shutdown.

    Identical calls return the same tracker. A conflicting default raises RuntimeError.
    A context-specific register() or explicit LangChain handler takes precedence.
    """
    return _register(framework, client, session_id, user_id, harness, capture_content, tracer_provider, True)


def _register(framework, client, session_id, user_id, harness, capture_content, tracer_provider, global_scope):
    framework = framework.lower().replace("-", "").replace("_", "").replace(" ", "")
    if framework == "otel":
        framework = "opentelemetry"
    options = {
        "global_scope": global_scope,
        "framework": framework,
        "client": client,
        "session_id": session_id,
        "user_id": user_id,
        "harness": harness or framework,
        "capture_content": capture_content,
    }
    if framework in ("opentelemetry", "autogen", "pydanticai", "googleadk", "crewai", "semantickernel"):
        from ._otel import attach

        return attach(tracer_provider, adapter=framework, **options)
    if tracer_provider is not None:
        raise ValueError("tracer_provider requires an OpenTelemetry-based adapter")
    if framework == "openaiagents":
        from ._openai_agents import attach

        return attach(**options)
    if framework == "llamaindex":
        from ._llama import attach

        return attach(**options)
    if framework in ("langchain", "langgraph", "deepagents"):
        from ._langchain import attach

        return attach(**options)
    raise ValueError(
        "Use langchain, langgraph, deepagents, llamaindex, openaiagents, autogen, pydanticai, "
        "googleadk, crewai, semantickernel or opentelemetry"
    )


class ExportError(RuntimeError):
    """The collector could not acknowledge the update."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _attribute(value: Any) -> dict:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": value if isinstance(value, str) else _json(value)}


def _attributes(values: dict) -> list[dict]:
    return [{"key": key, "value": _attribute(value)} for key, value in values.items()]


def _event(name: str, fields: dict) -> dict:
    return {"name": name, "timeUnixNano": str(time.time_ns()), "attributes": _attributes(fields)}


class Client:
    """A remote collector. Pass a base URL and bearer key, or configure them in the environment."""

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        *,
        ca_file: str | None = None,
        resource_attributes: dict | None = None,
        timeout: float = 5,
        retries: int = 2,
    ):
        url = urlsplit(endpoint or os.getenv("RUNFLAG_ENDPOINT", ""))
        self._key = api_key or os.getenv("RUNFLAG_API_KEY")
        if not self._key:
            raise ValueError("Set RUNFLAG_API_KEY or pass api_key")
        if not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("A collector base URL is required")
        if url.scheme == "https":
            self._tls = ssl.create_default_context(cafile=ca_file or os.getenv("RUNFLAG_CA_FILE"))
        elif url.scheme == "http" and url.hostname in ("127.0.0.1", "::1", "localhost"):
            self._tls = None
        else:
            raise ValueError("Remote telemetry requires HTTPS")
        if timeout <= 0 or retries < 0:
            raise ValueError("timeout must be positive and retries nonnegative")
        self._host = url.hostname
        self._port = url.port
        self._path = url.path.rstrip("/").removesuffix("/v1/traces") + "/v1/traces"
        self._timeout = timeout
        self._retries = retries
        mapping = {
            "RUNFLAG_SKILL_NAME": "runflag.skill.name",
            "RUNFLAG_SKILL_VERSION": "runflag.skill.version",
            "RUNFLAG_GIT_REPO": "vcs.repository.name",
            "RUNFLAG_GIT_COMMIT": "vcs.ref.head.revision",
            "RUNFLAG_GIT_PROVIDER": "vcs.provider.name",
        }
        self._resource = {tag: os.environ[key] for key, tag in mapping.items() if os.getenv(key)}
        self._resource.update(resource_attributes or {})

    def _send(self, span: dict, harness: str) -> None:
        group = {
            "resource": {
                "attributes": _attributes({**self._resource, "service.name": harness, "telemetry.sdk.language": "python"})
            },
            "scopeSpans": [{"scope": {"name": "runflag", "version": "1.5.0"}, "spans": [span]}],
        }
        body = _json({"resourceSpans": [group]}).encode()
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self._key}
        for attempt in range(self._retries + 1):
            if self._tls:
                conn = http.client.HTTPSConnection(
                    self._host, self._port, timeout=self._timeout, context=self._tls
                )
            else:
                conn = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
            try:
                conn.request("POST", self._path, body, headers)
                response = conn.getresponse()
                response.read()
                if 200 <= response.status < 300:
                    return
                if response.status not in (408, 429, 500, 502, 503, 504) or attempt == self._retries:
                    raise ExportError(f"Collector returned HTTP {response.status}")
            except ssl.SSLCertVerificationError as error:
                raise ExportError("Collector TLS verification failed") from error
            except (OSError, http.client.HTTPException) as error:
                if attempt == self._retries:
                    raise ExportError("Collector unavailable") from error
            finally:
                conn.close()
            time.sleep(min(0.1 * 2**attempt, 2))

    def turn(
        self,
        name: str,
        *,
        session_id: str,
        user_id: str,
        harness: str = "python",
        input: Any = None,
        attributes: dict | None = None,
    ) -> Span:
        """Enter with 'with' or 'async with' to emit the start before the work begins."""
        return Span(self, name, session_id, user_id, harness, input=input, attributes=attributes)


@final
class Span:
    """Use the returned scope to attach events and nested operations to one turn."""

    def __init__(
        self, client, name, session_id, user_id, harness, *, input, attributes, parent=None, kind="agent"
    ):
        if not all(isinstance(v, str) and v.strip() for v in (name, session_id, user_id, harness)):
            raise ValueError("name, session_id, user_id and harness must be nonempty strings")
        self._client = client
        self._parent = parent
        self._session = session_id
        self._user = user_id
        self._harness = harness
        self._lock = threading.RLock()
        self._sequence = 0
        self._closed = False
        self.trace_id = parent.trace_id if parent else secrets.token_hex(16)
        self.span_id = secrets.token_hex(8)
        self._span = {"traceId": self.trace_id, "spanId": self.span_id, "name": name}
        if parent:
            self._span["parentSpanId"] = parent.span_id
        self._fields = {
            **(attributes or {}),
            "coding_agent.live": True,
            "langfuse.session.id": session_id,
            "langfuse.user.id": user_id,
            "langfuse.trace.metadata.agent": harness,
            "langfuse.observation.type": kind,
            "gen_ai.operation.name": {
                "agent": "invoke_agent",
                "tool": "execute_tool",
                "generation": "chat",
                "chain": "chain",
                "embedding": "embeddings",
                "retriever": "retrieval",
            }[kind],
        }
        if kind == "generation":
            self._fields["gen_ai.request.model"] = name
        if kind == "tool":
            self._fields["gen_ai.tool.name"] = name
        if input is not None:
            self._fields["coding_agent.input"] = _json(input)

    def _open(self):
        if not self._sequence or self._closed:
            raise RuntimeError("Span is not active")

    def _emit(self, *, event=None, done=False, error=None):
        sequence = self._sequence + 1
        fields = {**self._fields, "coding_agent.sequence": sequence, "coding_agent.timing.has_end": done}
        if not self._parent:
            fields["langfuse.trace.metadata.complete"] = done
        span = {**self._span, "attributes": _attributes(fields)}
        if done:
            span["endTimeUnixNano"] = str(time.time_ns())
            span["status"] = {"code": 1}
        if error is not None:
            span["status"] = {"code": 2, "message": str(error)}
            event = _event(
                "exception", {"exception.type": type(error).__name__, "exception.message": str(error)}
            )
        if event:
            span["events"] = [event]
        self._client._send(span, self._harness)
        self._sequence = sequence
        self._closed = done

    def __enter__(self) -> Span:
        with self._lock:
            if self._sequence:
                raise RuntimeError("A span can only be entered once")
            if self._parent:
                self._parent._open()
            self._span["startTimeUnixNano"] = str(time.time_ns())
            self._emit()
        return self

    def __exit__(self, exc_type, error, traceback):
        with self._lock:
            if self._closed:
                return
            try:
                self._emit(done=True, error=error)
            except ExportError:
                if error is None:
                    raise

    async def __aenter__(self) -> Span:
        return await asyncio.to_thread(self.__enter__)

    async def __aexit__(self, exc_type, error, traceback):
        await asyncio.to_thread(self.__exit__, exc_type, error, traceback)

    def _child(self, name, kind, input, attributes):
        self._open()
        return Span(
            self._client,
            name,
            self._session,
            self._user,
            self._harness,
            input=input,
            attributes=attributes,
            parent=self,
            kind=kind,
        )

    def model(self, name: str, *, input: Any = None, attributes: dict | None = None) -> Span:
        return self._child(name, "generation", input, attributes)

    def tool(self, name: str, *, input: Any = None, attributes: dict | None = None) -> Span:
        return self._child(name, "tool", input, attributes)

    def subagent(self, name: str, *, input: Any = None, attributes: dict | None = None) -> Span:
        return self._child("Subagent: " + name, "agent", input, attributes)

    def log(self, name: str, **fields: Any) -> None:
        with self._lock:
            self._open()
            self._emit(event=_event(name, fields))

    async def alog(self, name: str, **fields: Any) -> None:
        await asyncio.to_thread(self.log, name, **fields)

    def finish(
        self, output: Any = None, *, input_tokens: int | None = None, output_tokens: int | None = None
    ) -> None:
        with self._lock:
            self._open()
            if output is not None:
                self._fields["coding_agent.output"] = _json(output)
            for key, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens)):
                if value is not None:
                    if type(value) is not int or value < 0:
                        raise ValueError("Token usage must be a nonnegative integer")
                    self._fields["gen_ai.usage." + key] = value
            self._emit(done=True)

    async def afinish(self, output: Any = None, **usage: int) -> None:
        await asyncio.to_thread(self.finish, output, **usage)
