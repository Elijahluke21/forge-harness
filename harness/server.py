"""
`forge serve`: the engine as a small HTTP server (phase 2).

    GET  /api/health                         ok, version
    GET  /api/info                           models per job, request queue
    GET  /api/sessions                       sessions, newest first
    POST /api/sessions                       {"title"?, "workspace"?} -> meta
    GET  /api/sessions/{id}                  meta
    POST /api/sessions/{id}/messages         {"text"} -> 202, turn runs in the background
    POST /api/sessions/{id}/cancel           stop the running turn
    GET  /api/sessions/{id}/events?after=N   events after N as JSON
    GET  /api/sessions/{id}/stream?after=N   the same as Server-Sent Events, live;
                                             &until_idle=1 closes after the turn ends

Access: when the env var named by `server_token_env` (FORGE_SERVER_TOKEN by
default) is set, every /api call needs `Authorization: Bearer <token>`, or
`?token=` for browsers' EventSource. Without it the server only binds to
127.0.0.1 unless you pass --host explicitly.
"""

import asyncio
import contextlib
import hmac
import json
import os
from importlib.metadata import PackageNotFoundError, version

from harness.service import SessionBusy, SessionManager

try:
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse, StreamingResponse
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError("forge serve needs the server extra: pip install 'forge-harness[server]'") from exc

KEEPALIVE_SECONDS = 15


def _version() -> str:
    try:
        return version("forge-harness")
    except PackageNotFoundError:
        return "dev"


def create_app(manager: SessionManager, token: str | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await manager.shutdown()

    app = FastAPI(title="Forge", version=_version(), lifespan=lifespan)
    app.state.manager = manager

    def auth(request: Request) -> None:
        if not token:
            return
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else request.query_params.get("token", "")
        if not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="missing or wrong token")

    def meta_or_404(sid: str) -> dict:
        try:
            return manager.store.meta(sid)
        except KeyError:
            raise HTTPException(status_code=404, detail="no such session") from None

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": _version()}

    @app.get("/api/info", dependencies=[Depends(auth)])
    def info():
        return manager.info()

    @app.get("/api/sessions", dependencies=[Depends(auth)])
    def list_sessions():
        return {"sessions": manager.list()}

    @app.post("/api/sessions", dependencies=[Depends(auth)], status_code=201)
    async def create_session(request: Request):
        body = await _json(request)
        return manager.create(title=str(body.get("title", ""))[:200],
                              workspace=str(body.get("workspace", "")))

    @app.get("/api/sessions/{sid}", dependencies=[Depends(auth)])
    def get_session(sid: str):
        return meta_or_404(sid)

    @app.post("/api/sessions/{sid}/messages", dependencies=[Depends(auth)], status_code=202)
    async def send_message(sid: str, request: Request):
        meta_or_404(sid)
        body = await _json(request)
        text = str(body.get("text", "")).strip()
        if not text:
            raise HTTPException(status_code=400, detail="text is required")
        try:
            await manager.send(sid, text)
        except SessionBusy:
            raise HTTPException(status_code=409, detail="a turn is already running in this session") from None
        return {"accepted": True, "after": manager.store.last_seq(sid)}

    @app.post("/api/sessions/{sid}/cancel", dependencies=[Depends(auth)])
    async def cancel(sid: str):
        meta_or_404(sid)
        return {"cancelled": await manager.cancel(sid)}

    @app.get("/api/sessions/{sid}/events", dependencies=[Depends(auth)])
    def events(sid: str, after: int = 0, limit: int = 0):
        meta_or_404(sid)
        return {"events": [e.__dict__ for e in manager.store.read(sid, after=after, limit=limit)]}

    @app.get("/api/sessions/{sid}/stream", dependencies=[Depends(auth)])
    async def stream(sid: str, request: Request, after: int = 0, until_idle: bool = False):
        meta_or_404(sid)
        last_id = request.headers.get("last-event-id")
        if last_id and last_id.isdigit():
            after = max(after, int(last_id))

        async def gen():
            q = manager.store.subscribe(sid)
            try:
                seen = after
                for e in manager.store.read(sid, after=after):
                    seen = e.seq
                    yield _sse(e)
                if until_idle and manager.store.meta(sid).get("status") != "running":
                    return
                while True:
                    try:
                        e = await asyncio.wait_for(q.get(), timeout=KEEPALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": keepalive\n\n"
                        continue
                    if e.seq <= seen:
                        continue
                    seen = e.seq
                    yield _sse(e)
                    if until_idle and e.kind == "turn_end":
                        return
            finally:
                manager.store.unsubscribe(sid, q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def _sse(e) -> str:
    return f"id: {e.seq}\nevent: {e.kind}\ndata: {json.dumps(e.__dict__, ensure_ascii=False)}\n\n"


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


def server_token(cfg) -> str | None:
    name = (cfg.server_token_env or "").strip()
    return (os.environ.get(name) or "").strip() or None if name else None


def serve(cfg, host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    token = server_token(cfg)
    host = host or cfg.server_host
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        print(f"[forge] warning: serving on {host} with no token; anyone who can reach it can "
              f"run commands. Set {cfg.server_token_env} or keep it inside Tailscale.")
    app = create_app(SessionManager(cfg), token=token)
    uvicorn.run(app, host=host, port=port or cfg.server_port, log_level="info")
