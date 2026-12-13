"""
Saved conversations for the terminal (`forge`, `forge exec`).

They use the same session store as `forge serve`, so `forge resume` picks up a
terminal chat and the server lists it too when both share a sessions folder.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harness.events import SessionStore


def _title_from(text: str) -> str:
    line = " ".join(text.strip().split())
    return (line[:57] + "…") if len(line) > 60 else (line or "New session")


def _first_user_text(messages: list[dict]) -> str:
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            return m["content"]
    return ""


@dataclass
class LocalSession:
    store: SessionStore
    workspace: str = ""
    sid: str | None = None

    @classmethod
    def open(cls, sessions_dir: str, workspace: str = "", resume: str | None = None) -> "LocalSession":
        """
        resume=None starts fresh (nothing is written until the first turn ends),
        "last" continues the newest session for this workspace, anything else
        is a session id. Raises KeyError when there is nothing to resume.
        """
        store = SessionStore(Path(sessions_dir).expanduser())
        session = cls(store, workspace)
        if resume == "last":
            mine = [m for m in store.list() if m.get("workspace") in ("", workspace)]
            if not mine:
                raise KeyError("no saved session for this folder yet")
            session.sid = mine[0]["id"]
        elif resume:
            if not store.exists(resume):
                raise KeyError(f"no session {resume!r}")
            session.sid = resume
        return session

    def load(self) -> list[dict]:
        return self.store.load_messages(self.sid) if self.sid else []

    def save(self, messages: list[dict]) -> None:
        if not messages:
            return
        if self.sid is None:
            meta = self.store.create(title=_title_from(_first_user_text(messages)),
                                     workspace=self.workspace, user="terminal")
            self.sid = meta["id"]
        self.store.save_messages(self.sid, messages)
        self.store.update_meta(self.sid, status="idle")

    def recent(self, limit: int = 10) -> list[dict]:
        return self.store.list()[:limit]
