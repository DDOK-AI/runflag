"""LangChain's callback protocol is shared by LangGraph and Deep Agents."""

from __future__ import annotations

import re
from collections.abc import Iterable

try:
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.tracers.context import register_configure_hook
except ImportError as exc:
    raise ImportError("Install 'runflag[langchain]' or langchain-core>=1.7") from exc

from ._batch import _batch_fields, _identifier, _item_id, _positive
from ._tracking import Registrations, Tracker, usage


class _Handler(BaseCallbackHandler):
    """Handler family marker and no-op fallback if close() races hook lookup."""


class CallbackHandler(Tracker, _Handler):
    """Pass as config={"callbacks": [handler]} or register once before invoking the worker."""

    def __init__(
        self,
        *,
        session_id: str,
        user_id: str,
        harness: str = "langchain",
        client=None,
        capture_content: bool = False,
    ):
        super().__init__(
            session_id=session_id,
            user_id=user_id,
            harness=harness,
            client=client,
            capture_content=capture_content,
        )

    @staticmethod
    def batch_configs(
        batch_id: str,
        item_ids: Iterable[str | int],
        *,
        batch_attempt: int = 1,
        batch_size: int | None = None,
        max_concurrency: int | None = None,
    ) -> list[dict]:
        """Build ordered configs for batch/abatch with a registered tracker.

        Use opaque IDs. For a partial rerun, reuse the batch ID, original item
        IDs and total batch_size, increasing batch_attempt. Retries inside a
        Runnable remain children of the same item trace.
        """
        if not _identifier(batch_id):
            raise ValueError("batch_id must be a nonempty identifier up to 128 characters")
        if isinstance(item_ids, (str, bytes)):
            raise TypeError("item_ids must contain one ID per input")
        items = [_item_id(value) for value in item_ids]
        if None in items or len(set(items)) != len(items):
            raise ValueError("item_ids must be distinct identifiers up to 128 characters or safe integers")
        if not _positive(batch_attempt):
            raise ValueError("batch_attempt must be a positive 32-bit integer")
        if max_concurrency is not None and not _positive(max_concurrency):
            raise ValueError("max_concurrency must be a positive 32-bit integer")
        if batch_size is None and not items:
            return []
        size = len(items) if batch_size is None else batch_size
        if not _positive(size) or size < len(items):
            raise ValueError("batch_size must be a positive 32-bit integer covering all items")
        options = {} if max_concurrency is None else {"max_concurrency": max_concurrency}
        return [
            {
                **options,
                "metadata": {
                    "batch_id": batch_id,
                    "batch_item_id": item,
                    "batch_size": size,
                    "batch_attempt": batch_attempt,
                },
            }
            for item in items
        ]

    def _begin(
        self,
        kind,
        serialized,
        inputs,
        *,
        run_id,
        parent_run_id=None,
        name=None,
        metadata=None,
        invocation_params=None,
        **kwargs,
    ):
        metadata = metadata or {}
        serialized = serialized or {}
        ids = serialized.get("id") or []
        model = None
        if kind == "generation":
            params = invocation_params or {}
            model = metadata.get("ls_model_name") or params.get("model") or params.get("model_name")
        label = (
            model
            or name
            or serialized.get("name")
            or (ids[-1] if ids else None)
            or metadata.get("langgraph_node")
            or kind
        )
        attrs = {
            k: metadata[k]
            for k in ("langgraph_node", "langgraph_step", "ls_provider")
            if isinstance(metadata.get(k), (str, int))
        }
        if parent_run_id is None:
            attrs.update(_batch_fields(metadata))
        self._start(run_id, parent_run_id, str(label), kind, inputs, metadata=metadata, **attrs)
        for tag in kwargs.get("tags") or ():
            if isinstance(tag, str) and (retry := re.fullmatch(r"retry:attempt:([0-9]{1,9})", tag)):
                self._event(run_id, "retry", attempt=int(retry.group(1)))
                break

    def on_chain_start(self, serialized, inputs, **kwargs):
        self._begin("chain", serialized, inputs, **kwargs)

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        self._finish(run_id, outputs)

    def on_llm_start(self, serialized, prompts, **kwargs):
        self._begin("generation", serialized, prompts, **kwargs)

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self._begin("generation", serialized, messages, **kwargs)

    def on_llm_new_token(self, token, *, run_id, **kwargs):
        self._event(run_id, "gen_ai.first_token", once=True)

    def on_llm_end(self, response, *, run_id, **kwargs):
        generations = [gen for group in response.generations for gen in group]
        messages = [getattr(gen, "message", None) for gen in generations]
        tokens = usage(*messages, response.llm_output, *(gen.generation_info for gen in generations))
        self._finish(run_id, [gen.text for gen in generations], **tokens)

    def on_tool_start(self, serialized, input_str, *, inputs=None, **kwargs):
        self._begin("tool", serialized, input_str if inputs is None else inputs, **kwargs)

    def on_tool_end(self, output, *, run_id, **kwargs):
        if getattr(output, "status", None) == "error":
            self._finish(run_id, error=RuntimeError("Tool error"))
        else:
            self._finish(run_id, output)

    def on_retriever_start(self, serialized, query, **kwargs):
        self._begin("retriever", serialized, query, **kwargs)

    def on_retriever_end(self, documents, *, run_id, **kwargs):
        self._finish(run_id, documents)

    def on_chain_error(self, error, *, run_id, **kwargs):
        self._finish(run_id, error=error)

    on_llm_error = on_tool_error = on_retriever_error = on_chain_error

    def on_retry(self, retry_state, *, run_id, **kwargs):
        self._event(run_id, "retry", attempt=retry_state.attempt_number)

    def on_agent_action(self, action, *, run_id, **kwargs):
        self._event(run_id, "agent.action", tool=action.tool)

    def on_agent_finish(self, finish, *, run_id, **kwargs):
        self._event(run_id, "agent.finish")

    def on_custom_event(self, name, data, *, run_id, **kwargs):
        self._event(run_id, name)


# LangChain reads the hook via get() at manager creation. The resolver reads
# a real ContextVar first, then the current process default even on new threads.
# Supplying the marker also de-duplicates an explicit or inherited handler.
_active = Registrations("runflag_langchain")
register_configure_hook(_active, inheritable=True, handle_class=_Handler)


def attach(**options):
    return _active.attach(CallbackHandler, **options)
