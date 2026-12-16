"""Test fixtures: every test session runs against a fresh SQLite database and object store in a temp dir.

The model gateway only has the deterministic rules provider available in tests (no API keys are configured), so
all interpretation/extraction/answering runs through the labelled rules engine.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="meridian_test_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["OBJECT_STORAGE_DIR"] = (_TMP / "objects").as_posix()
os.environ["RUN_WORKER_IN_API"] = "false"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["OPENAI_COMPAT_BASE_URL"] = ""
os.environ["HOSTED_LLM_API_KEY"] = ""  # tests never call a real hosted model, even if backend/.env has a key
os.environ["JWT_SECRET"] = "test-secret-not-for-production-0123456789abcdef"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.persistence.database import Base, db_session, get_engine  # noqa: E402

get_settings.cache_clear()
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
TODAY = date.today()


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    from app.seed import seed_all
    Base.metadata.create_all(get_engine())
    with db_session() as db:
        seed_all(db, today=TODAY)
    yield


@pytest.fixture
def principal():
    """principal('usr_ops') -> a fresh Principal bound to its own session (caller passes db)."""
    from app.identity.principal import load_principal

    def _p(db, user_id: str):
        return load_principal(db, user_id)
    return _p


class Flow:
    """Drives a task the way the API does: each step in its own transaction, runs drained synchronously."""

    def __init__(self, user: str):
        self.user = user
        self.task_id: str | None = None
        self.conv_id: str | None = None

    def _p(self, db):
        from app.identity.principal import load_principal
        return load_principal(db, self.user)

    def upload(self, path: Path) -> str:
        from app.files.service import store_upload
        with db_session() as db:
            return store_upload(db, self._p(db), path.name, path.read_bytes()).id

    def say(self, text: str, attachments: list[str] | None = None) -> "Flow":
        from app.tasks.service import handle_message
        with db_session() as db:
            t = handle_message(db, self._p(db), self.conv_id, text, attachments or [])
            self.task_id, self.conv_id = t.id, t.conversation_id
        return self.drain()

    def run_plan(self) -> "Flow":
        from app.persistence.models import Task
        from app.tasks.service import run_plan
        with db_session() as db:
            run_plan(db, self._p(db), db.get(Task, self.task_id))
        return self.drain()

    def drain(self) -> "Flow":
        from app.contracts.execution import TERMINAL, ExecState
        from app.persistence.models import Task, WorkflowRun
        from app.runtime.engine import drain
        for _ in range(10):
            with db_session() as db:
                t = db.get(Task, self.task_id)
                run = db.get(WorkflowRun, t.current_run_id) if t.current_run_id else None
                if run is None or ExecState(run.state) in TERMINAL or not run.wake_requested:
                    return self
                rid = run.id
            drain(rid)
        return self

    def approve(self, approve: bool = True, user: str | None = None) -> "Flow":
        from app.identity.principal import load_principal
        from app.persistence.models import ApprovalRequest, Task
        from app.runtime.engine import decide_approval
        with db_session() as db:
            t = db.get(Task, self.task_id)
            a = db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == t.current_run_id,
                                                         ApprovalRequest.status == "pending")).one()
            decide_approval(db, load_principal(db, user or self.user), t.current_run_id, a.id, approve, "test")
        return self.drain()

    @property
    def task(self):
        from app.persistence.models import Task
        with db_session() as db:
            t = db.get(Task, self.task_id)
            db.expunge(t)
            return t

    def messages(self) -> list:
        from app.persistence.models import ConversationMessage
        with db_session() as db:
            rows = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == self.conv_id)
                              .order_by(ConversationMessage.created_at)).all()
            return [(m.role, m.kind, m.content, m.data) for m in rows]

    def last(self, role: str = "assistant") -> tuple:
        return [m for m in self.messages() if m[0] == role][-1]

    def nodes(self) -> dict:
        from app.persistence.models import NodeRun, WorkflowVersion
        with db_session() as db:
            t = self.task
            graph = db.get(WorkflowVersion, t.current_workflow_row).graph
            caps = {n["node_id"]: n.get("capability_id") for n in graph["nodes"]}
            return {nr.node_id: {"state": nr.state, "capability": caps.get(nr.node_id), "output": nr.output,
                                 "verification": nr.verification, "error": nr.error}
                    for nr in db.scalars(select(NodeRun).where(NodeRun.run_id == t.current_run_id))}

    def output_of(self, capability_id: str) -> dict:
        for n in self.nodes().values():
            if n["capability"] == capability_id:
                return n["output"]
        raise KeyError(capability_id)


@pytest.fixture
def flow():
    return Flow
