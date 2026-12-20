"""Agent harness: a role-scoped tool registry and traced runs.

Workflows (see workflows.py) call tools only through Run.call, so every step is permission-checked and recorded.
"""
import threading
import time
import uuid
from datetime import datetime, timezone

from .errors import Forbidden
from .store import store

_TOOLS: dict[str, dict] = {}


def tool(name: str, roles: set[str]):
    def register(fn):
        _TOOLS[name] = {"fn": fn, "roles": roles}
        return fn
    return register


def _brief(value) -> str:
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "..."


class Run:
    def __init__(self, goal: str, user: dict):
        self.goal, self.user, self.trace = goal, user, []
        self.started = time.time()
        self._lock = threading.Lock()

    def call(self, name: str, **kwargs):
        spec = _TOOLS[name]
        if self.user["role"] not in spec["roles"]:
            raise Forbidden(detail=f"role '{self.user['role']}' cannot use tool '{name}'")
        began, status = time.time(), "ok"
        try:
            return spec["fn"](**kwargs)
        except Exception as e:
            status = f"error: {_brief(e)}"
            raise
        finally:
            entry = {"tool": name, "args": {k: _brief(v) for k, v in kwargs.items()},
                     "status": status, "ms": int((time.time() - began) * 1000)}
            with self._lock:
                self.trace.append(entry)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        run_id = uuid.uuid4().hex[:10]
        store.put("runs", run_id, {
            "goal": self.goal, "user_id": self.user["id"], "trace": self.trace,
            "status": "ok" if exc is None else f"error: {_brief(exc)}",
            "duration_ms": int((time.time() - self.started) * 1000),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        return False
