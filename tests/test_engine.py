"""Phase 2: model router, session events, session manager and the HTTP server."""

import asyncio

import pytest

from harness.agent import Agent, spawn_subagent
from harness.config import ForgeConfig
from harness.events import SessionStore
from harness.router import ModelRouter, RequestGate
from harness.service import SessionBusy, SessionManager, ThinkFilter
from harness.tools.registry import ToolRegistry
from conftest import FakeClient, call, text


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

def _router(models=None, limit=1):
    made = []

    def make(model):
        made.append(model)
        return FakeClient(lambda m, s, t: text(f"from {model}"), model=model)

    return ModelRouter("main-fast", make, models=models, max_concurrent=limit), made


def test_router_maps_jobs_with_fallbacks():
    router, _ = _router({"orchestrator": "main", "worker": "main-fast", "small": "small"})
    assert router.model_for("orchestrator") == "main"
    assert router.model_for("planner") == "main"          # falls back to orchestrator
    assert router.model_for("verifier") == "main-fast"    # falls back to worker
    assert router.model_for("reader") == "main-fast"      # any role falls back to worker
    assert router.model_for("small") == "small"


def test_router_without_models_uses_default():
    router, _ = _router()
    assert router.model_for("planner") == "main-fast"
    assert router.model_for("") == "main-fast"


def test_router_shares_one_client_per_model():
    router, made = _router({"orchestrator": "main", "planner": "main"})
    assert router.for_role("orchestrator") is router.for_role("planner")
    assert made == ["main"]


async def test_gate_runs_one_request_at_a_time():
    gate = RequestGate(1)
    active, peak = 0, 0

    async def job():
        nonlocal active, peak
        async with gate:
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    await asyncio.gather(*(job() for _ in range(5)))
    assert peak == 1


async def test_gate_zero_means_no_limit():
    gate = RequestGate(0)
    active, peak = 0, 0

    async def job():
        nonlocal active, peak
        async with gate:
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    await asyncio.gather(*(job() for _ in range(4)))
    assert peak == 4


async def test_subagents_get_their_role_model():
    seen = []

    def make(model):
        def handler(messages, system, tools):
            seen.append(model)
            return text("done")
        return FakeClient(handler, model=model)

    router = ModelRouter("main-fast", make, models={"orchestrator": "main", "reader": "small"})
    parent = Agent(client=router.for_role("orchestrator"), registry=ToolRegistry(), router=router)
    await spawn_subagent(parent, ToolRegistry(), "read it", role="reader")
    await spawn_subagent(parent, ToolRegistry(), "do it", role="executor")
    assert seen == ["small", "main-fast"]


# ---------------------------------------------------------------------------
# Session store
# ---------------------------------------------------------------------------

def test_store_appends_reads_and_survives_reload(tmp_path):
    store = SessionStore(tmp_path)
    meta = store.create(title="Budget")
    sid = meta["id"]
    store.append(sid, "user_message", text="hi")
    store.append(sid, "assistant_message", text="hello")
    assert [e.kind for e in store.read(sid)] == ["user_message", "assistant_message"]
    assert [e.seq for e in store.read(sid, after=1)] == [2]

    again = SessionStore(tmp_path)           # a restarted server
    assert again.append(sid, "status", status="idle").seq == 3
    assert again.list()[0]["title"] == "Budget"


def test_store_rejects_bad_ids(tmp_path):
    store = SessionStore(tmp_path)
    assert not store.exists("../etc")
    with pytest.raises(KeyError):
        store.read("../../x")


async def test_store_pushes_to_subscribers(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create()["id"]
    q = store.subscribe(sid)
    store.append(sid, "text", chunk="a")
    assert (await asyncio.wait_for(q.get(), 1)).data == {"chunk": "a"}
    store.unsubscribe(sid, q)


# ---------------------------------------------------------------------------
# Think filter
# ---------------------------------------------------------------------------

def test_think_filter_handles_split_tags():
    out, flags = [], []
    f = ThinkFilter(out.append, flags.append)
    for chunk in ["Hi <thi", "nk>secret pl", "an</th", "ink> there"]:
        f.feed(chunk)
    f.flush()
    assert "".join(out) == "Hi  there"
    assert flags == [True, False]


# ---------------------------------------------------------------------------
# Session manager
# ---------------------------------------------------------------------------

def _manager(tmp_path, handler):
    cfg = ForgeConfig(sessions_dir=str(tmp_path / "sessions"), memory_path=str(tmp_path / "mem.json"),
                      workspace=str(tmp_path), stream=False)
    return SessionManager(cfg, client=FakeClient(handler))


async def test_turn_produces_events_and_saves_history(tmp_path):
    def handler(messages, system, tools):
        if len(messages) == 1:
            return call("bash", command="echo hi")
        return text("<think>plan</think>All done.")

    mgr = _manager(tmp_path, handler)
    sid = mgr.create()["id"]
    await mgr.send(sid, "say hi")
    await mgr.wait_idle(sid)

    kinds = [e.kind for e in mgr.store.read(sid)]
    assert kinds[:3] == ["session_created", "user_message", "status"]
    assert "tool" in kinds
    final = [e for e in mgr.store.read(sid) if e.kind == "assistant_message"][0]
    assert final.data["text"] == "All done."
    assert kinds[-2:] == ["turn_end", "status"]
    meta = mgr.store.meta(sid)
    assert meta["status"] == "idle" and meta["title"] == "say hi"
    assert mgr.store.load_messages(sid)[0]["content"] == "say hi"


async def test_second_message_while_busy_is_refused(tmp_path):
    release = asyncio.Event()

    class Slow(FakeClient):
        async def send(self, *a, **k):
            await release.wait()
            return text("ok")

    cfg = ForgeConfig(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"), stream=False)
    mgr = SessionManager(cfg, client=Slow(None))
    sid = mgr.create()["id"]
    await mgr.send(sid, "one")
    with pytest.raises(SessionBusy):
        await mgr.send(sid, "two")
    release.set()
    await mgr.wait_idle(sid)


async def test_cancel_stops_turn_and_trims_history(tmp_path):
    class Hang(FakeClient):
        async def send(self, *a, **k):
            await asyncio.sleep(30)

    cfg = ForgeConfig(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"), stream=False)
    mgr = SessionManager(cfg, client=Hang(None))
    sid = mgr.create()["id"]
    await mgr.send(sid, "long job")
    await asyncio.sleep(0.05)
    assert await mgr.cancel(sid)
    kinds = [e.kind for e in mgr.store.read(sid)]
    assert "cancelled" in kinds and kinds[-1] == "status"
    assert mgr.store.load_messages(sid) == []


async def test_model_error_becomes_an_event(tmp_path):
    def handler(messages, system, tools):
        raise ConnectionError("orin unreachable")

    mgr = _manager(tmp_path, handler)
    sid = mgr.create()["id"]
    await mgr.send(sid, "hello")
    await mgr.wait_idle(sid)
    errors = [e for e in mgr.store.read(sid) if e.kind == "error"]
    assert "orin unreachable" in errors[0].data["message"]
    assert mgr.store.meta(sid)["status"] == "error"


async def test_history_resumes_after_restart(tmp_path):
    def handler(messages, system, tools):
        return text(f"seen {len(messages)}")

    mgr = _manager(tmp_path, handler)
    sid = mgr.create()["id"]
    await mgr.send(sid, "first")
    await mgr.wait_idle(sid)

    mgr2 = _manager(tmp_path, handler)        # new process, same sessions folder
    await mgr2.send(sid, "second")
    await mgr2.wait_idle(sid)
    finals = [e.data["text"] for e in mgr2.store.read(sid) if e.kind == "assistant_message"]
    assert finals == ["seen 1", "seen 3"]


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from harness.server import create_app  # noqa: E402


def _app(tmp_path, token=None):
    def handler(messages, system, tools):
        return text("pong")
    return create_app(_manager(tmp_path, handler), token=token)


def test_server_session_round_trip(tmp_path):
    with TestClient(_app(tmp_path)) as http:
        assert http.get("/api/health").json()["ok"]
        sid = http.post("/api/sessions", json={"title": "t"}).json()["id"]
        assert http.post(f"/api/sessions/{sid}/messages", json={"text": "ping"}).status_code == 202
        events = []
        with http.stream("GET", f"/api/sessions/{sid}/stream", params={"until_idle": "true"}) as r:
            for line in r.iter_lines():
                if line.startswith("event: "):
                    events.append(line[7:])
        assert "assistant_message" in events and "turn_end" in events
        listed = http.get("/api/sessions").json()["sessions"]
        assert listed[0]["id"] == sid
        got = http.get(f"/api/sessions/{sid}/events", params={"after": 0}).json()["events"]
        assert got[-1]["kind"] == "status"


def test_server_deletes_a_session(tmp_path):
    with TestClient(_app(tmp_path)) as http:
        sid = http.post("/api/sessions", json={"title": "gone soon"}).json()["id"]
        assert http.post(f"/api/sessions/{sid}/messages", json={"text": "ping"}).status_code == 202
        assert http.delete(f"/api/sessions/{sid}").json() == {"deleted": True}
        assert http.get(f"/api/sessions/{sid}").status_code == 404
        assert all(s["id"] != sid for s in http.get("/api/sessions").json()["sessions"])
        assert http.delete(f"/api/sessions/{sid}").status_code == 404


def test_server_validates_input(tmp_path):
    with TestClient(_app(tmp_path)) as http:
        assert http.get("/api/sessions/nope-nope").status_code == 404
        sid = http.post("/api/sessions", json={}).json()["id"]
        assert http.post(f"/api/sessions/{sid}/messages", json={"text": "  "}).status_code == 400


def test_server_token_required_when_set(tmp_path):
    with TestClient(_app(tmp_path, token="s3cret")) as http:
        assert http.get("/api/health").status_code == 200          # health stays open
        assert http.get("/api/sessions").status_code == 401
        assert http.get("/api/sessions", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert http.get("/api/sessions", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert http.get("/api/sessions", params={"token": "s3cret"}).status_code == 200
