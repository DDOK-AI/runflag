"""Single-user workspace, accessible only on loopback."""
from dataclasses import dataclass
from contextvars import ContextVar
import os
from pathlib import Path


class Problem(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class Identity:
    workspace: str = "local"
    name: str = 'local'
    role: str = 'admin'


ROLES = ("admin",)
current = ContextVar("identity", default=Identity())


def database_path(default):
    path = Path(os.getenv("RUNFLAG_DB") or Path.home()/".runflag"/"community.sqlite3")
    workspace = current.get().workspace
    if workspace == "local":
        return path
    return path.parent / (path.name + ".projects") / (workspace + ".sqlite3")


def source_label():
    return None


def ambiguous_sources(workspace):
    return set()
