"""Community SDK entry point. The server is loaded only by the CLI."""
from runflag_sdk import Client, ExportError, Span, register as _scoped, register_global

__all__ = ["Client", "ExportError", "Span", "register", "register_global"]


def register(framework: str = "langchain", *, scope: str = "context",
             client: Client | None = None, session_id: str, user_id: str,
             harness: str | None = None, capture_content: bool = False,
             tracer_provider=None):
    """Use context scope for a single task, or process scope at worker startup."""
    if scope not in ("context", "process"):
        raise ValueError("scope must be 'context' or 'process'")
    attach = register_global if scope == "process" else _scoped
    return attach(framework, client=client, session_id=session_id, user_id=user_id,
                  harness=harness, capture_content=capture_content, tracer_provider=tracer_provider)
