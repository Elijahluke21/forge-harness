"""
The engine's session manager (phase 2).

Holds the live sessions behind `forge serve`. Each session has its own agent
and history; all sessions share one model router, so their model calls queue
through the same gate. A turn runs in the background and reports everything
it does as events (see harness.events), which any number of clients follow.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime
from collections.abc import Callable
from dataclasses import dataclass, field

from harness.agent import SpawnEvent
from harness.app import Forge, build_forge, make_router
from harness.budget import HarnessAbort
from harness.client import BaseClient
from harness.config import ForgeConfig
from harness.events import SessionStore
from harness.modes import MODES
from harness import projects
from harness.router import ModelRouter
from harness.text import strip_think

PREVIEW_CHARS = 600
CHUNK_FLUSH_CHARS = 64


class SessionBusy(RuntimeError):
    pass


class BadRequest(ValueError):
    pass


def _preview(value, limit: int = PREVIEW_CHARS) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} more chars]"


class ThinkFilter:
    """
    Drops <think>…</think> from a stream of chunks, even when a tag is split
    across chunks, and reports when thinking starts and stops.
    """

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self, on_text: Callable[[str], None], on_thinking: Callable[[bool], None]):
        self.on_text = on_text
        self.on_thinking = on_thinking
        self.inside = False
        self.pending = ""

    def feed(self, chunk: str) -> None:
        buf = self.pending + chunk
        self.pending = ""
        while buf:
            tag = self.CLOSE if self.inside else self.OPEN
            idx = buf.lower().find(tag)
            if idx >= 0:
                if not self.inside and idx:
                    self.on_text(buf[:idx])
                buf = buf[idx + len(tag):]
                self.inside = not self.inside
                self.on_thinking(self.inside)
                continue
            # keep a possible partial tag for the next chunk
            keep = 0
            for n in range(len(tag) - 1, 0, -1):
                if buf.lower().endswith(tag[:n]):
                    keep = n
                    break
            emit, self.pending = (buf[:-keep], buf[-keep:]) if keep else (buf, "")
            if not self.inside and emit:
                self.on_text(emit)
            buf = ""

    def flush(self) -> None:
        if self.pending and not self.inside:
            self.on_text(self.pending)
        self.pending = ""


@dataclass
class LiveSession:
    id: str
    forge: Forge
    task: asyncio.Task | None = None
    text_buf: list[str] = field(default_factory=list)
    # approval id -> future the waiting tool call is blocked on
    pending: dict[str, asyncio.Future] = field(default_factory=dict)

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()


class SessionManager:
    def __init__(
        self,
        cfg: ForgeConfig,
        store: SessionStore | None = None,
        router: ModelRouter | None = None,
        client: BaseClient | None = None,
        plugins=None,
    ):
        """
        `client` forces one model for every session (tests). Otherwise every
        session shares `router` (built from the config when not given).
        """
        self.cfg = cfg
        self.store = store or SessionStore(cfg.sessions_dir)
        self.client = client
        self.router = None if client else (router or make_router(cfg))
        self._live: dict[str, LiveSession] = {}
        from harness.mcp import PluginManager
        self.plugins = plugins if plugins is not None else PluginManager(cfg.mcp_servers)

    async def start(self) -> None:
        """Start the plug-in servers; sessions made before this get no plug-in tools."""
        await self.plugins.start()

    # -- sessions ---------------------------------------------------------

    def create(self, title: str = "", workspace: str = "", user: str = "",
               project: str = "", mode: str = "", unattended: bool = False) -> dict:
        """
        `project` starts the session in that project's folder (and its
        FORGE.md). `unattended` sessions (scheduled jobs) have nobody to ask,
        so steps that need approval are refused instead of waiting.
        """
        if mode and mode not in MODES:
            raise BadRequest(f"mode must be one of {', '.join(MODES)}")
        if project:
            try:
                info = projects.get_project(self.cfg.projects_dir, project, self.cfg.instructions_file)
            except projects.ProjectError as exc:
                raise BadRequest(str(exc)) from None
            except KeyError:
                raise BadRequest(f"no project called {project!r}") from None
            workspace, project = info["path"], info["name"]
        meta = self.store.create(title=title, workspace=workspace, user=user)
        extra = {k: v for k, v in (("project", project), ("mode", mode)) if v}
        if unattended:
            extra["unattended"] = True
        if extra:
            meta = self.store.update_meta(meta["id"], **extra)
        self.store.append(meta["id"], "session_created", title=meta["title"], workspace=workspace,
                          project=project, mode=mode or self.cfg.approval_mode)
        return meta

    def set_mode(self, sid: str, mode: str) -> dict:
        if mode not in MODES:
            raise BadRequest(f"mode must be one of {', '.join(MODES)}")
        meta = self.store.update_meta(sid, mode=mode)
        live = self._live.get(sid)
        if live and live.forge:
            live.forge.policy.mode = mode
        self._emit(sid, "mode", mode=mode)
        return meta

    # -- approvals --------------------------------------------------------

    def _make_ask(self, sid: str, live: "LiveSession"):
        async def ask(name: str, inputs: dict, reason: str) -> bool:
            aid = secrets.token_hex(4)
            fut = asyncio.get_running_loop().create_future()
            live.pending[aid] = fut
            live.flush_text()   # type: ignore[attr-defined]
            self._emit(sid, "approval_needed", id=aid, tool=name, reason=reason,
                       input=_preview(inputs, 2000))
            self.store.update_meta(sid, status="waiting")   # the chat list shows it
            try:
                allow = await asyncio.wait_for(fut, timeout=self.cfg.approval_timeout_seconds or None)
                by = "user"
            except asyncio.TimeoutError:
                allow, by = False, "timeout"
            finally:
                live.pending.pop(aid, None)
                if not live.pending:
                    self.store.update_meta(sid, status="running")
            self._emit(sid, "approval_resolved", id=aid, allow=allow, by=by)
            return allow
        return ask

    def pending_approvals(self, sid: str) -> list[str]:
        live = self._live.get(sid)
        return list(live.pending) if live else []

    def resolve_approval(self, sid: str, aid: str, allow: bool) -> bool:
        """Answer a waiting approval. False if there is no such approval waiting."""
        live = self._live.get(sid)
        fut = live.pending.get(aid) if live else None
        if fut is None or fut.done():
            return False
        fut.set_result(bool(allow))
        return True

    def list(self) -> list[dict]:
        metas = self.store.list()
        for m in metas:
            live = self._live.get(m["id"])
            if m.get("status") in ("running", "waiting") and not (live and live.busy):
                m["status"] = "interrupted"   # server restarted mid-turn
        return metas

    def info(self) -> dict:
        return {
            "model": self.cfg.model,
            "backend": self.cfg.backend,
            "models": self.router.describe() if self.router else {},
            "max_concurrent_requests": self.cfg.max_concurrent_requests,
            "waiting_requests": self.router.gate.waiting if self.router else 0,
            "active_requests": self.router.gate.active if self.router else 0,
            "live_sessions": sum(1 for s in self._live.values() if s.busy),
            "approval_mode": self.cfg.approval_mode,
            "timezone": self.cfg.timezone,
        }

    def _emit(self, sid: str, kind: str, **data) -> None:
        self.store.append(sid, kind, **data)

    def _live_session(self, sid: str) -> LiveSession:
        if sid in self._live:
            return self._live[sid]
        meta = self.store.meta(sid)   # KeyError if unknown
        live = LiveSession(id=sid, forge=None)  # type: ignore[arg-type]

        def flush_text() -> None:
            if live.text_buf:
                self._emit(sid, "text", chunk="".join(live.text_buf))
                live.text_buf.clear()

        def on_text(chunk: str) -> None:
            live.text_buf.append(chunk)
            if sum(len(c) for c in live.text_buf) >= CHUNK_FLUSH_CHARS or "\n" in chunk:
                flush_text()

        def on_thinking(on: bool) -> None:
            flush_text()
            self._emit(sid, "thinking", on=on)

        live.flush_text = flush_text  # type: ignore[attr-defined]
        live.think = ThinkFilter(on_text, on_thinking)  # type: ignore[attr-defined]

        def on_tool(name: str, inputs: dict, result: str, depth: int = 0) -> None:
            flush_text()
            if name == "__compact__":
                self._emit(sid, "compacted", detail=_preview(result, 200), depth=depth)
                return
            self._emit(sid, "tool", name=name, depth=depth,
                       input=_preview(inputs, 300), result=_preview(result))

        def on_spawn(ev: SpawnEvent) -> None:
            flush_text()
            data = {"phase": ev.kind, "task": _preview(ev.task, 300), "depth": ev.depth, "role": ev.role}
            if ev.result is not None:
                data.update(status=ev.result.status, answer=_preview(ev.result.answer))
            self._emit(sid, "agent", **data)

        live.forge = build_forge(
            self.cfg,
            client=self.client,
            workspace=meta.get("workspace") or None,
            on_tool_call=on_tool,
            on_spawn=on_spawn,
            router=self.router,
            ask_fn=None if meta.get("unattended") else self._make_ask(sid, live),
            approval_mode=meta.get("mode") or None,
            plugins=self.plugins if self.plugins.started else None,
        )
        live.forge.orchestrator.messages = self.store.load_messages(sid)
        self._live[sid] = live
        return live

    # -- turns ------------------------------------------------------------

    def upload(self, sid: str, name: str, data: bytes, content_type: str = "") -> dict:
        """Save an attached file in the folder this chat works in."""
        from harness import uploads
        from harness.tools.workspace import Workspace
        meta = self.store.meta(sid)   # KeyError if unknown
        folder = Workspace(meta.get("workspace") or self.cfg.workspace or None).cwd
        try:
            path = uploads.save(folder, name, data)
        except uploads.UploadError as exc:
            raise BadRequest(str(exc)) from None
        rel = path.relative_to(folder).as_posix()
        self._emit(sid, "file_attached", path=rel, size=len(data), type=content_type)
        return {"path": rel, "name": path.name, "size": len(data), "type": content_type}

    def attached(self, sid: str, paths: list[str]) -> list[dict]:
        """The files this chat uploaded, by the paths upload() returned."""
        known = {e.data["path"]: e.data for e in self.store.read(sid) if e.kind == "file_attached"}
        out = []
        for p in paths[:20]:
            if p not in known:
                raise BadRequest(f"{p!r} wasn't uploaded to this chat")
            out.append(known[p])
        return out

    async def send(self, sid: str, text: str) -> None:
        """Start a turn in the background. Raises SessionBusy if one is running."""
        live = self._live_session(sid)
        if live.busy:
            raise SessionBusy(sid)
        self._emit(sid, "user_message", text=text)
        self.store.update_meta(sid, status="running")
        self._emit(sid, "status", status="running")
        live.task = asyncio.create_task(self._turn(live, text))

    async def _turn(self, live: LiveSession, text: str) -> None:
        sid, agent = live.id, live.forge.orchestrator
        stats = agent.session_stats
        before = stats.total_tokens if stats else 0
        status = "idle"
        if self.cfg.stream:
            agent.on_stream_chunk = live.think.feed  # type: ignore[attr-defined]
        try:
            answer = await agent.run(text)
            live.think.flush()  # type: ignore[attr-defined]
            live.flush_text()   # type: ignore[attr-defined]
            self._emit(sid, "assistant_message", text=strip_think(answer).strip())
        except asyncio.CancelledError:
            live.flush_text()   # type: ignore[attr-defined]
            _drop_unfinished_turn(agent)
            self._emit(sid, "cancelled")
            status = "idle"
        except HarnessAbort as exc:
            live.flush_text()   # type: ignore[attr-defined]
            _drop_unfinished_turn(agent)
            self._emit(sid, "error", message=f"stopped: {exc}")
            status = "error"
        except Exception as exc:  # surface any failure to every client
            live.flush_text()   # type: ignore[attr-defined]
            _drop_unfinished_turn(agent)
            self._emit(sid, "error", message=f"{type(exc).__name__}: {exc}")
            status = "error"
        finally:
            agent.on_stream_chunk = None
            self.store.save_messages(sid, agent.messages)
            used = (stats.total_tokens - before) if stats else 0
            meta = self.store.meta(sid)
            changes = {"status": status}
            if meta.get("title") in ("", "New session"):
                changes["title"] = _title_from(text)
            self.store.update_meta(sid, **changes)
            self._emit(sid, "turn_end", status=status, tokens=used)
            self._emit(sid, "status", status=status)

    async def cancel(self, sid: str) -> bool:
        live = self._live.get(sid)
        if not live or not live.busy:
            return False
        live.task.cancel()
        try:
            await live.task
        except asyncio.CancelledError:
            pass
        return True

    async def run_job(self, job: dict, on_session=None) -> str:
        """Run a scheduled job as a new unattended session; returns how it ended."""
        from harness.scheduler import zone
        if job.get("kind") == "scorecard":
            from harness.scorecard import run_scorecard
            result = await run_scorecard(self, job.get("project", ""), on_session=on_session)
            return f"scored {result['passed']}/{result['total']}"
        stamp = datetime.now(zone(self.cfg.timezone)).strftime("%b %d %H:%M")
        meta = self.create(title=f"{job['name']} · {stamp}", project=job.get("project", ""),
                           unattended=True)
        sid = meta["id"]
        self.store.update_meta(sid, job=job["id"])
        if on_session:
            on_session(sid)
        await self.send(sid, job["prompt"])
        await self.wait_idle(sid)
        return self.store.meta(sid).get("status", "idle")

    async def wait_idle(self, sid: str) -> None:
        live = self._live.get(sid)
        if live and live.task:
            try:
                await live.task
            except asyncio.CancelledError:
                pass

    async def shutdown(self) -> None:
        for sid, live in list(self._live.items()):
            if live.busy:
                await self.cancel(sid)
        await self.plugins.close()


def _title_from(text: str) -> str:
    line = " ".join(text.strip().split())
    return (line[:57] + "…") if len(line) > 60 else (line or "New session")


def _drop_unfinished_turn(agent) -> None:
    """
    After a cancelled or failed turn, cut the history back to the last user
    message that started it, so a half-finished tool exchange never reaches
    the model on the next turn.
    """
    msgs = agent.messages
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m["role"] == "user" and isinstance(m["content"], str):
            del msgs[i:]
            return
