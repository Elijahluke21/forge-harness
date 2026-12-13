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
    PATCH /api/sessions/{id}                 {"title"} -> meta
    GET  /api/voice                          voice settings and voices
    POST /api/voice/transcribe               raw audio body -> {"text"}
    POST /api/voice/speak                    {"text", "voice"?} -> audio/mpeg
    GET  /                                   the web app, when it is built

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
from pathlib import Path

from harness.service import SessionBusy, SessionManager
from harness.voice import Voice, VoiceError

try:
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
    from fastapi.staticfiles import StaticFiles
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError("forge serve needs the server extra: pip install 'forge-harness[server]'") from exc

KEEPALIVE_SECONDS = 15
PACKAGED_WEB = Path(__file__).parent / "web"

NO_WEB_PAGE = """<!doctype html><meta charset=utf-8><title>Forge</title>
<body style="font-family:system-ui;background:#0b1220;color:#d8e6f3;padding:3rem">
<h1>Forge engine is running</h1>
<p>The web app isn't built in this install. Build it with
<code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>, or use the Docker image.</p>"""


def _version() -> str:
    try:
        return version("forge-harness")
    except PackageNotFoundError:
        return "dev"


def create_app(manager: SessionManager, token: str | None = None,
               voice: Voice | None = None, web_dir: str | Path | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await manager.shutdown()

    app = FastAPI(title="Forge", version=_version(), lifespan=lifespan)
    app.state.manager = manager
    voice = voice or Voice(manager.cfg)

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

    @app.patch("/api/sessions/{sid}", dependencies=[Depends(auth)])
    async def rename_session(sid: str, request: Request):
        meta_or_404(sid)
        title = " ".join(str((await _json(request)).get("title", "")).split())[:200]
        if not title:
            raise HTTPException(status_code=400, detail="title is required")
        return manager.store.update_meta(sid, title=title)

    @app.get("/api/voice", dependencies=[Depends(auth)])
    def voice_settings():
        return voice.settings()

    @app.post("/api/voice/transcribe", dependencies=[Depends(auth)])
    async def transcribe(request: Request):
        audio = await request.body()
        try:
            return {"text": await voice.transcribe(audio, request.headers.get("content-type", ""))}
        except VoiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception as exc:  # gateway down, timeout
            raise HTTPException(status_code=502, detail=f"speech service unreachable: {type(exc).__name__}") from None

    @app.post("/api/voice/speak", dependencies=[Depends(auth)])
    async def speak(request: Request):
        body = await _json(request)
        try:
            audio = await voice.speak(str(body.get("text", "")), body.get("voice") or None)
        except VoiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"speech service unreachable: {type(exc).__name__}") from None
        return Response(content=audio, media_type="audio/mpeg")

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

    web = Path(web_dir).expanduser() if web_dir else PACKAGED_WEB
    if (web / "index.html").is_file():
        # The page itself is public; everything it does goes through /api and the token.
        app.mount("/", StaticFiles(directory=str(web), html=True), name="web")
    else:
        @app.get("/", include_in_schema=False)
        def no_web():
            return HTMLResponse(NO_WEB_PAGE)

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
    app = create_app(SessionManager(cfg), token=token, web_dir=cfg.web_dir or None)
    uvicorn.run(app, host=host, port=port or cfg.server_port, log_level="info")
