"""
Sessions as events (phase 2).

Everything that happens in a session (a message, a streamed chunk, a tool
call, a sub-agent starting, a turn ending) is an Event with a sequence number.
Events are appended to the session's events.jsonl and pushed to live
subscribers, so the terminal and the web app read the same stream, and a
client that connects late replays from any point with `after=<seq>`.

Layout under sessions_dir:

    <session id>/meta.json        title, created, updated, status, workspace
    <session id>/events.jsonl     one event per line
    <session id>/messages.json    model history, saved after each turn (resume)
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SESSION_ID_RE = re.compile(r"^[a-z0-9-]{6,64}$")


@dataclass
class Event:
    seq: int
    session: str
    kind: str
    data: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


class SessionStore:
    """Sessions on disk plus live fan-out to subscribers."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self._seq: dict[str, int] = {}
        self._subs: dict[str, set[asyncio.Queue]] = {}

    # -- sessions ---------------------------------------------------------

    def _dir(self, sid: str) -> Path:
        if not SESSION_ID_RE.match(sid):
            raise KeyError(sid)
        return self.root / sid

    def exists(self, sid: str) -> bool:
        try:
            return (self._dir(sid) / "meta.json").is_file()
        except KeyError:
            return False

    def create(self, title: str = "", workspace: str = "", user: str = "") -> dict:
        sid = new_session_id()
        d = self._dir(sid)
        d.mkdir(parents=True)
        now = time.time()
        meta = {"id": sid, "title": title or "New session", "created": now, "updated": now,
                "status": "idle", "workspace": workspace, "user": user}
        self._write_meta(sid, meta)
        (d / "events.jsonl").touch()
        self._seq[sid] = 0
        return meta

    def meta(self, sid: str) -> dict:
        if not self.exists(sid):
            raise KeyError(sid)
        return json.loads((self._dir(sid) / "meta.json").read_text(encoding="utf-8"))

    def update_meta(self, sid: str, **changes) -> dict:
        meta = self.meta(sid)
        meta.update(changes)
        meta["updated"] = time.time()
        self._write_meta(sid, meta)
        return meta

    def _write_meta(self, sid: str, meta: dict) -> None:
        path = self._dir(sid) / "meta.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        tmp.replace(path)

    def list(self) -> list[dict]:
        out = []
        for d in self.root.iterdir():
            if (d / "meta.json").is_file() and SESSION_ID_RE.match(d.name):
                try:
                    out.append(json.loads((d / "meta.json").read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
        return sorted(out, key=lambda m: m.get("updated", 0), reverse=True)

    # -- model history (for resuming after a restart) ---------------------

    def save_messages(self, sid: str, messages: list[dict]) -> None:
        path = self._dir(sid) / "messages.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def load_messages(self, sid: str) -> list[dict]:
        path = self._dir(sid) / "messages.json"
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    # -- events -----------------------------------------------------------

    def last_seq(self, sid: str) -> int:
        if sid not in self._seq:
            n = 0
            path = self._dir(sid) / "events.jsonl"
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        n = max(n, json.loads(line).get("seq", 0))
            self._seq[sid] = n
        return self._seq[sid]

    def append(self, sid: str, kind: str, **data) -> Event:
        if not self.exists(sid):
            raise KeyError(sid)
        seq = self.last_seq(sid) + 1
        self._seq[sid] = seq
        event = Event(seq=seq, session=sid, kind=kind, data=data)
        with open(self._dir(sid) / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(event.to_json() + "\n")
        for q in list(self._subs.get(sid, ())):
            q.put_nowait(event)
        return event

    def delete(self, sid: str) -> None:
        """Remove a session and everything saved for it."""
        if not self.exists(sid):
            raise KeyError(sid)
        shutil.rmtree(self._dir(sid))
        self._seq.pop(sid, None)

    def read(self, sid: str, after: int = 0, limit: int = 0) -> list[Event]:
        if not self.exists(sid):
            raise KeyError(sid)
        out = []
        for line in (self._dir(sid) / "events.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            if raw["seq"] > after:
                out.append(Event(**raw))
                if limit and len(out) >= limit:
                    break
        return out

    def subscribe(self, sid: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault(sid, set()).add(q)
        return q

    def unsubscribe(self, sid: str, q: asyncio.Queue) -> None:
        self._subs.get(sid, set()).discard(q)
