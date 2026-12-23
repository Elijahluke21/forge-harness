"""
`forge serve`: the engine as a small HTTP server (phase 2).

    GET  /api/health                         ok, version
    GET  /api/info                           models per job, request queue
    GET  /api/sessions                       sessions, newest first
    POST /api/sessions                       {"title"?, "workspace"?, "project"?, "mode"?} -> meta
    GET  /api/sessions/{id}                  meta
    POST /api/sessions/{id}/files?name=      raw file body -> {"path", ...} saved in the chat's folder
    POST /api/sessions/{id}/messages         {"text", "files"?} -> 202, turn runs in the background
    POST /api/sessions/{id}/cancel           stop the running turn
    GET  /api/sessions/{id}/events?after=N   events after N as JSON
    GET  /api/sessions/{id}/stream?after=N   the same as Server-Sent Events, live;
                                             &until_idle=1 closes after the turn ends
    PATCH /api/sessions/{id}                 {"title"} -> meta
    PATCH /api/sessions/{id}                 {"mode"} -> full | ask | read
    POST /api/sessions/{id}/approvals/{aid}  {"allow": true|false} answers a waiting step
    GET  /api/profile                        who Jarvis is talking to, and what they wrote about themselves
    PUT  /api/profile                        {"text"} replace that profile
    GET  /api/plugins                        plug-in (MCP) servers, their status and tools
    GET  /api/projects                       projects and templates
    POST /api/projects                       {"name", "template"?} -> project
    GET  /api/projects/{name}/instructions   {"text"} (its FORGE.md)
    PUT  /api/projects/{name}/instructions   {"text"} -> project
    GET  /api/projects/{name}/scorecard      whether it has scorecard.yaml, last results
    POST /api/projects/{name}/scorecard/run  ask and grade every question now
    GET  /api/jobs                           scheduled jobs, time zone
    POST /api/jobs                           {"name", "schedule", "prompt", "project"?, "enabled"?}
    PATCH /api/jobs/{id}                     any of those fields
    DELETE /api/jobs/{id}
    POST /api/jobs/{id}/run                  run it now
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
import mimetypes
import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from harness import projects, scorecard, uploads
from harness.prompt import MAX_PROFILE_CHARS, load_profile, save_profile
from harness.scheduler import JobStore, Scheduler, ScheduleError
from harness.service import BadRequest, SessionBusy, SessionManager
from harness.voice import Voice, VoiceError

try:
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
    from fastapi.staticfiles import StaticFiles
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError("forge serve needs the server extra: pip install 'forge-harness[server]'") from exc

KEEPALIVE_SECONDS = 15
PACKAGED_WEB = Path(__file__).parent / "web"
# So phones read the home screen manifest (Python doesn't know the extension).
mimetypes.add_type("application/manifest+json", ".webmanifest")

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
               voice: Voice | None = None, web_dir: str | Path | None = None,
               scheduler: Scheduler | None = None) -> FastAPI:
    cfg = manager.cfg
    if scheduler is None:
        scheduler = Scheduler(JobStore(cfg.jobs_path, cfg.timezone), manager.run_job)
    jobs = scheduler.store
    background: set[asyncio.Task] = set()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        await manager.start()
        if cfg.scheduler_enabled:
            scheduler.start()
        yield
        await scheduler.stop()
        for t in list(background):
            t.cancel()
        await manager.shutdown()

    app = FastAPI(title="Forge", version=_version(), lifespan=lifespan)
    app.state.manager = manager
    app.state.scheduler = scheduler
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

    @app.get("/api/profile", dependencies=[Depends(auth)])
    def get_profile():
        return {"name": cfg.user_name, "text": load_profile(cfg.profile_path),
                "max_chars": MAX_PROFILE_CHARS}

    @app.put("/api/profile", dependencies=[Depends(auth)])
    async def put_profile(request: Request):
        text = (await _json(request)).get("text")
        if not isinstance(text, str):
            raise HTTPException(status_code=400, detail="text is required")
        try:
            saved = save_profile(cfg.profile_path, text)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"name": cfg.user_name, "text": saved, "max_chars": MAX_PROFILE_CHARS}

    @app.get("/api/plugins", dependencies=[Depends(auth)])
    def plugins():
        return manager.plugins.info()

    @app.get("/api/sessions", dependencies=[Depends(auth)])
    def list_sessions():
        return {"sessions": manager.list()}

    @app.post("/api/sessions", dependencies=[Depends(auth)], status_code=201)
    async def create_session(request: Request):
        body = await _json(request)
        try:
            return manager.create(title=str(body.get("title", ""))[:200],
                                  workspace=str(body.get("workspace", "")),
                                  project=str(body.get("project", "") or ""),
                                  mode=str(body.get("mode", "") or ""))
        except BadRequest as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.get("/api/sessions/{sid}", dependencies=[Depends(auth)])
    def get_session(sid: str):
        return meta_or_404(sid)

    @app.patch("/api/sessions/{sid}", dependencies=[Depends(auth)])
    async def rename_session(sid: str, request: Request):
        meta_or_404(sid)
        body = await _json(request)
        meta = None
        if "mode" in body:
            try:
                meta = manager.set_mode(sid, str(body["mode"]))
            except BadRequest as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        if "title" in body or meta is None:
            title = " ".join(str(body.get("title", "")).split())[:200]
            if not title:
                raise HTTPException(status_code=400, detail="title is required")
            meta = manager.store.update_meta(sid, title=title)
        return meta

    @app.post("/api/sessions/{sid}/approvals/{aid}", dependencies=[Depends(auth)])
    async def answer_approval(sid: str, aid: str, request: Request):
        meta_or_404(sid)
        body = await _json(request)
        if not isinstance(body.get("allow"), bool):
            raise HTTPException(status_code=400, detail="allow must be true or false")
        if not manager.resolve_approval(sid, aid, body["allow"]):
            raise HTTPException(status_code=404, detail="nothing is waiting for that approval")
        return {"ok": True}

    # -- projects ---------------------------------------------------------

    def project_call(fn, *args):
        try:
            return fn(cfg.projects_dir, *args, instructions_file=cfg.instructions_file)
        except projects.ProjectError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except KeyError:
            raise HTTPException(status_code=404, detail="no such project") from None

    @app.get("/api/projects", dependencies=[Depends(auth)])
    def list_projects():
        return {"projects": projects.list_projects(cfg.projects_dir, cfg.instructions_file),
                "templates": projects.templates(), "projects_dir": cfg.projects_dir}

    @app.post("/api/projects", dependencies=[Depends(auth)], status_code=201)
    async def create_project(request: Request):
        body = await _json(request)
        return project_call(projects.create_project, str(body.get("name", "")),
                            str(body.get("template") or "blank"))

    @app.get("/api/projects/{name}/instructions", dependencies=[Depends(auth)])
    def get_instructions(name: str):
        return {"text": project_call(projects.read_instructions, name), "file": cfg.instructions_file}

    @app.put("/api/projects/{name}/instructions", dependencies=[Depends(auth)])
    async def put_instructions(name: str, request: Request):
        text = (await _json(request)).get("text")
        if not isinstance(text, str):
            raise HTTPException(status_code=400, detail="text is required")
        return project_call(projects.write_instructions, name, text)

    # -- scorecards -------------------------------------------------------

    scoring: set[str] = set()

    @app.get("/api/projects/{name}/scorecard", dependencies=[Depends(auth)])
    def get_scorecard(name: str):
        info = project_call(projects.get_project, name)
        return {**scorecard.status(info["path"]), "running": info["name"] in scoring,
                "file": scorecard.SCORECARD_FILE}

    @app.post("/api/projects/{name}/scorecard/run", dependencies=[Depends(auth)], status_code=202)
    async def run_scorecard_now(name: str):
        info = project_call(projects.get_project, name)
        try:
            questions = scorecard.load(info["path"])
        except scorecard.ScorecardError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if info["name"] in scoring:
            raise HTTPException(status_code=409, detail="this project's scorecard is already running")
        scoring.add(info["name"])

        async def go():
            try:
                await scorecard.run_scorecard(manager, info["name"])
            finally:
                scoring.discard(info["name"])

        task = asyncio.create_task(go())
        background.add(task)
        task.add_done_callback(background.discard)
        return {"started": True, "questions": len(questions)}

    # -- scheduled jobs ---------------------------------------------------

    def job_or_404(jid: str) -> dict:
        try:
            return jobs.get(jid)
        except KeyError:
            raise HTTPException(status_code=404, detail="no such job") from None

    def check_job_project(body: dict) -> None:
        name = str(body.get("project") or "")
        if name:
            project_call(projects.get_project, name)
        if str(body.get("kind") or "").lower() == "scorecard" and name:
            info = project_call(projects.get_project, name)
            if not scorecard.scorecard_path(info["path"]).is_file():
                raise HTTPException(status_code=400,
                                    detail=f"{info['name']} has no {scorecard.SCORECARD_FILE} yet")

    @app.get("/api/jobs", dependencies=[Depends(auth)])
    def list_jobs():
        return {"jobs": jobs.list(), "timezone": cfg.timezone, "enabled": cfg.scheduler_enabled}

    @app.post("/api/jobs", dependencies=[Depends(auth)], status_code=201)
    async def create_job(request: Request):
        body = await _json(request)
        check_job_project(body)
        try:
            return jobs.create(body)
        except ScheduleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.patch("/api/jobs/{jid}", dependencies=[Depends(auth)])
    async def update_job(jid: str, request: Request):
        job_or_404(jid)
        body = await _json(request)
        check_job_project(body)
        try:
            return jobs.update(jid, body)
        except ScheduleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.delete("/api/jobs/{jid}", dependencies=[Depends(auth)])
    def delete_job(jid: str):
        job_or_404(jid)
        jobs.delete(jid)
        return {"deleted": True}

    @app.post("/api/jobs/{jid}/run", dependencies=[Depends(auth)], status_code=202)
    async def run_job_now(jid: str):
        job_or_404(jid)
        task = asyncio.create_task(scheduler.run_now(jid))
        background.add(task)
        task.add_done_callback(background.discard)
        await asyncio.sleep(0.05)   # let it create the session so the reply can name it
        return {"started": True, "session": jobs.get(jid).get("last_session")}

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

    @app.post("/api/sessions/{sid}/files", dependencies=[Depends(auth)], status_code=201)
    async def upload_file(sid: str, request: Request, name: str = ""):
        meta_or_404(sid)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > uploads.MAX_BYTES:
            raise HTTPException(status_code=413, detail=f"files are limited to {uploads.MAX_BYTES // (1024 * 1024)} MB")
        data = await request.body()
        try:
            return manager.upload(sid, name, data, request.headers.get("content-type", ""))
        except BadRequest as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/sessions/{sid}/messages", dependencies=[Depends(auth)], status_code=202)
    async def send_message(sid: str, request: Request):
        meta_or_404(sid)
        body = await _json(request)
        text = str(body.get("text", "")).strip()
        files = body.get("files") or []
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise HTTPException(status_code=400, detail="files must be a list of paths from /files")
        if not text and not files:
            raise HTTPException(status_code=400, detail="text is required")
        if files:
            try:
                attached = manager.attached(sid, files)
            except BadRequest as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            text = ((text or "Here are some files.") + "\n\n" + uploads.note(attached)).strip()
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
                if until_idle and manager.store.meta(sid).get("status") not in ("running", "waiting"):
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
