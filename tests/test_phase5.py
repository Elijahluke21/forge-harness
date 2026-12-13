"""Phase 5: approvals answered in the app, projects, and scheduled jobs."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient, call, text, tool_results
from harness import projects
from harness.config import ForgeConfig
from harness.scheduler import JobStore, Schedule, ScheduleError, Scheduler
from harness.server import create_app
from harness.service import BadRequest, SessionManager

CHI = ZoneInfo("America/Chicago")


def _cfg(tmp_path, **kw):
    base = dict(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                workspace=str(tmp_path / "ws"), projects_dir=str(tmp_path / "projects"),
                jobs_path=str(tmp_path / "jobs.json"), stream=False, scheduler_enabled=False)
    base.update(kw)
    (tmp_path / "ws").mkdir(exist_ok=True)
    return ForgeConfig(**base)


def _admin_then_answer(m, s, t):
    """First asks for an admin step (sudo), then answers with what came back."""
    done = tool_results(m)
    if not done:
        return call("bash", command="sudo systemctl restart ollama")
    return text("result: " + done[-1][:40])


async def _wait_for(store, sid, kind, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        evs = [e for e in store.read(sid) if e.kind == kind]
        if evs:
            return evs[-1]
        await asyncio.sleep(0.01)
    raise AssertionError(f"no {kind} event")


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

async def test_admin_step_waits_for_approval_and_runs_when_allowed(tmp_path):
    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(_admin_then_answer))
    sid = mgr.create()["id"]
    await mgr.send(sid, "restart ollama")
    ev = await _wait_for(mgr.store, sid, "approval_needed")
    assert ev.data["tool"] == "bash" and "sudo" in ev.data["input"] and ev.data["reason"]
    assert mgr.pending_approvals(sid) == [ev.data["id"]]
    assert mgr.resolve_approval(sid, "nope", True) is False
    assert mgr.resolve_approval(sid, ev.data["id"], True) is True
    await mgr.wait_idle(sid)
    kinds = [e.kind for e in mgr.store.read(sid)]
    assert kinds.index("approval_resolved") < kinds.index("tool")
    resolved = [e for e in mgr.store.read(sid) if e.kind == "approval_resolved"][0]
    assert resolved.data == {"id": ev.data["id"], "allow": True, "by": "user"}
    assert mgr.pending_approvals(sid) == []


async def test_denied_step_is_not_run(tmp_path):
    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(_admin_then_answer))
    sid = mgr.create()["id"]
    await mgr.send(sid, "restart ollama")
    ev = await _wait_for(mgr.store, sid, "approval_needed")
    mgr.resolve_approval(sid, ev.data["id"], False)
    await mgr.wait_idle(sid)
    tool = [e for e in mgr.store.read(sid) if e.kind == "tool"][0]
    assert tool.data["result"].startswith("[cancelled]")


async def test_unanswered_approval_times_out_as_no(tmp_path):
    mgr = SessionManager(_cfg(tmp_path, approval_timeout_seconds=0.05), client=FakeClient(_admin_then_answer))
    sid = mgr.create()["id"]
    await mgr.send(sid, "restart ollama")
    await mgr.wait_idle(sid)
    resolved = [e for e in mgr.store.read(sid) if e.kind == "approval_resolved"][0]
    assert resolved.data["allow"] is False and resolved.data["by"] == "timeout"


async def test_unattended_session_refuses_instead_of_waiting(tmp_path):
    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(_admin_then_answer))
    sid = mgr.create(unattended=True)["id"]
    await mgr.send(sid, "restart ollama")
    await asyncio.wait_for(mgr.wait_idle(sid), 2)
    kinds = [e.kind for e in mgr.store.read(sid)]
    assert "approval_needed" not in kinds
    tool = [e for e in mgr.store.read(sid) if e.kind == "tool"][0]
    assert tool.data["result"].startswith("[needs approval]")


async def test_cancel_while_waiting_for_approval(tmp_path):
    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(_admin_then_answer))
    sid = mgr.create()["id"]
    await mgr.send(sid, "restart ollama")
    await _wait_for(mgr.store, sid, "approval_needed")
    assert await mgr.cancel(sid) is True
    assert mgr.pending_approvals(sid) == []
    assert "cancelled" in [e.kind for e in mgr.store.read(sid)]


async def test_session_mode_read_blocks_changes(tmp_path):
    def write(m, s, t):
        fresh = isinstance(m[-1]["content"], str)       # a new user message, not a tool result
        return call("write_file", path="a.txt", content="x") if fresh else text("ok")

    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(write))
    sid = mgr.create(mode="read")["id"]
    await mgr.send(sid, "write a file")
    await mgr.wait_idle(sid)
    assert [e for e in mgr.store.read(sid) if e.kind == "tool"][0].data["result"].startswith("[denied]")
    mgr.set_mode(sid, "full")
    await mgr.send(sid, "again")
    await mgr.wait_idle(sid)
    assert (tmp_path / "ws" / "a.txt").read_text() == "x"
    with pytest.raises(BadRequest):
        mgr.set_mode(sid, "yolo")
    with pytest.raises(BadRequest):
        mgr.create(mode="yolo")


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

def test_projects_create_list_and_instructions(tmp_path):
    root = tmp_path / "projects"
    assert projects.list_projects(root) == []
    assert {"blank", "budget"} <= set(projects.templates())
    p = projects.create_project(root, "Budget", template="budget")
    assert p["has_instructions"] and (root / "Budget" / "inbox").is_dir()
    text_ = projects.read_instructions(root, "Budget")
    assert text_.startswith("# Budget") and "{name}" not in text_
    projects.write_instructions(root, "Budget", "# Budget\nUse the 50/30/20 rule.")
    assert "50/30/20" in projects.read_instructions(root, "Budget")
    assert [x["name"] for x in projects.list_projects(root)] == ["Budget"]
    with pytest.raises(projects.ProjectError):
        projects.create_project(root, "Budget")
    with pytest.raises(KeyError):
        projects.read_instructions(root, "Nope")


@pytest.mark.parametrize("bad", ["", "../etc", "a/b", ".hidden", "x" * 65, "..", "a..b", "trailing."])
def test_project_names_cannot_escape(tmp_path, bad):
    with pytest.raises(projects.ProjectError):
        projects.create_project(tmp_path / "projects", bad)


async def test_session_in_a_project_uses_its_folder_and_instructions(tmp_path):
    cfg = _cfg(tmp_path)
    projects.create_project(cfg.projects_dir, "Budget", template="budget")
    projects.write_instructions(cfg.projects_dir, "Budget", "Always answer in dollars.")
    client = FakeClient(lambda m, s, t: text("ok"))
    mgr = SessionManager(cfg, client=client)
    meta = mgr.create(project="Budget")
    assert meta["project"] == "Budget" and meta["workspace"].endswith("Budget")
    await mgr.send(meta["id"], "hi")
    await mgr.wait_idle(meta["id"])
    assert "Always answer in dollars." in client.calls[0]["system"]
    with pytest.raises(BadRequest):
        mgr.create(project="Missing")
    with pytest.raises(BadRequest):
        mgr.create(project="../x")


# ---------------------------------------------------------------------------
# Schedules and jobs
# ---------------------------------------------------------------------------

def test_schedule_parsing_and_next_run():
    at = datetime(2026, 12, 13, 9, 0, tzinfo=CHI)            # a Sunday
    assert Schedule.parse("daily 07:30").next_after(at) == datetime(2026, 12, 14, 7, 30, tzinfo=CHI)
    assert Schedule.parse("daily 10:00").next_after(at) == datetime(2026, 12, 13, 10, 0, tzinfo=CHI)
    assert Schedule.parse("weekdays 09:00").next_after(at) == datetime(2026, 12, 14, 9, 0, tzinfo=CHI)
    fri = datetime(2026, 12, 18, 18, 0, tzinfo=CHI)
    assert Schedule.parse("weekdays 18:00").next_after(fri) == datetime(2026, 12, 21, 18, 0, tzinfo=CHI)
    assert Schedule.parse("weekly sun 19:00").next_after(at) == datetime(2026, 12, 13, 19, 0, tzinfo=CHI)
    assert Schedule.parse("weekly Sunday 08:00").next_after(at) == datetime(2026, 12, 20, 8, 0, tzinfo=CHI)
    assert (Schedule.parse("every 2 hours").next_after(at) - at).total_seconds() == 7200
    assert Schedule.parse("weekly sun 19:00").describe() == "every Sunday at 19:00"
    assert Schedule.parse("every 90 minutes").describe() == "every 90 minutes"


def test_schedule_keeps_wall_clock_across_dst():
    before = datetime(2027, 3, 13, 8, 0, tzinfo=CHI)          # day before DST starts
    nxt = Schedule.parse("daily 07:30").next_after(before)
    assert (nxt.month, nxt.day, nxt.hour, nxt.minute) == (3, 14, 7, 30)


@pytest.mark.parametrize("bad", ["", "daily", "daily 25:00", "daily 7am", "weekly funday 10:00",
                                 "every 1 minute", "every 0 hours", "every two hours", "hourly"])
def test_bad_schedules(bad):
    with pytest.raises(ScheduleError):
        Schedule.parse(bad)


def test_job_store_crud_and_due(tmp_path):
    store = JobStore(tmp_path / "jobs.json", "America/Chicago")
    job = store.create({"name": "Budget review", "schedule": "weekly sun 19:00",
                        "prompt": "Do the weekly budget review.", "project": "Budget"})
    assert job["when"] == "every Sunday at 19:00" and job["next_run"]
    assert JobStore(tmp_path / "jobs.json", "America/Chicago").get(job["id"])["name"] == "Budget review"
    store.update(job["id"], {"enabled": False})
    assert store.get(job["id"])["next_run"] is None
    store.update(job["id"], {"enabled": True})
    assert store.due() == []
    later = datetime.fromtimestamp(job["next_run"] + 1, CHI)
    assert [j["id"] for j in store.due(later)] == [job["id"]]
    with pytest.raises(ScheduleError):
        store.create({"name": "x", "schedule": "sometimes", "prompt": "y"})
    with pytest.raises(ScheduleError):
        store.create({"name": "x", "schedule": "daily 08:00"})
    store.delete(job["id"])
    assert store.list() == []


async def test_scheduler_runs_a_due_job_as_an_unattended_session(tmp_path):
    cfg = _cfg(tmp_path)
    projects.create_project(cfg.projects_dir, "Budget", template="budget")
    client = FakeClient(_admin_then_answer)
    mgr = SessionManager(cfg, client=client)
    store = JobStore(cfg.jobs_path, cfg.timezone)
    job = store.create({"name": "Weekly review", "schedule": "every 5 minutes",
                        "prompt": "Do the weekly budget review.", "project": "Budget"})
    sched = Scheduler(store, mgr.run_job)
    sid = await asyncio.wait_for(sched.run_now(job["id"]), 3)
    meta = mgr.store.meta(sid)
    assert meta["unattended"] and meta["project"] == "Budget" and meta["job"] == job["id"]
    assert meta["title"].startswith("Weekly review · ")
    done = store.get(job["id"])
    assert done["last_session"] == sid and done["last_status"] == "idle" and done["last_run"]
    # nobody was there, so the admin step was refused, not left waiting
    assert "approval_needed" not in [e.kind for e in mgr.store.read(sid)]


def test_replan_skips_runs_missed_while_down(tmp_path):
    store = JobStore(tmp_path / "jobs.json", "America/Chicago")
    job = store.create({"name": "x", "schedule": "daily 07:00", "prompt": "y"})
    store.get(job["id"])["next_run"] = 1000.0          # long ago
    store.replan_all()
    assert store.get(job["id"])["next_run"] > datetime.now(CHI).timestamp()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def test_http_projects_jobs_and_approvals(tmp_path):
    cfg = _cfg(tmp_path)
    mgr = SessionManager(cfg, client=FakeClient(_admin_then_answer))
    with TestClient(create_app(mgr, token="t0k")) as c:
        h = {"Authorization": "Bearer t0k"}
        assert c.get("/api/projects").status_code == 401
        r = c.get("/api/projects", headers=h).json()
        assert r["projects"] == [] and "budget" in r["templates"]
        assert c.post("/api/projects", json={"name": "Budget", "template": "budget"}, headers=h).status_code == 201
        assert c.post("/api/projects", json={"name": "../x"}, headers=h).status_code == 400
        assert c.post("/api/projects", json={"name": "B2", "template": "nope"}, headers=h).status_code == 400
        assert "# Budget" in c.get("/api/projects/Budget/instructions", headers=h).json()["text"]
        assert c.put("/api/projects/Budget/instructions", json={"text": "Be brief."}, headers=h).status_code == 200
        assert c.get("/api/projects/Budget/instructions", headers=h).json()["text"] == "Be brief."
        assert c.get("/api/projects/Nope/instructions", headers=h).status_code == 404

        s = c.post("/api/sessions", json={"project": "Budget", "mode": "ask"}, headers=h).json()
        assert s["project"] == "Budget" and s["mode"] == "ask"
        assert c.post("/api/sessions", json={"project": "Nope"}, headers=h).status_code == 400
        assert c.patch(f"/api/sessions/{s['id']}", json={"mode": "full"}, headers=h).json()["mode"] == "full"
        assert c.patch(f"/api/sessions/{s['id']}", json={"mode": "bad"}, headers=h).status_code == 400

        assert c.post(f"/api/sessions/{s['id']}/messages", json={"text": "restart"}, headers=h).status_code == 202
        aid = None
        for _ in range(300):
            evs = c.get(f"/api/sessions/{s['id']}/events", headers=h).json()["events"]
            need = [e for e in evs if e["kind"] == "approval_needed"]
            if need:
                aid = need[0]["data"]["id"]
                break
            import time; time.sleep(0.01)
        assert aid
        assert c.post(f"/api/sessions/{s['id']}/approvals/{aid}", json={"allow": "yes"}, headers=h).status_code == 400
        assert c.post(f"/api/sessions/{s['id']}/approvals/zzz", json={"allow": True}, headers=h).status_code == 404
        assert c.post(f"/api/sessions/{s['id']}/approvals/{aid}", json={"allow": False}, headers=h).json() == {"ok": True}

        j = c.post("/api/jobs", json={"name": "Review", "schedule": "weekly sun 19:00",
                                      "prompt": "Do the weekly budget review.", "project": "Budget"}, headers=h)
        assert j.status_code == 201
        jid = j.json()["id"]
        assert c.post("/api/jobs", json={"name": "x", "schedule": "never", "prompt": "y"}, headers=h).status_code == 400
        assert c.post("/api/jobs", json={"name": "x", "schedule": "daily 08:00", "prompt": "y",
                                         "project": "Nope"}, headers=h).status_code == 404
        listed = c.get("/api/jobs", headers=h).json()
        assert listed["timezone"] == "America/Chicago" and listed["jobs"][0]["when"] == "every Sunday at 19:00"
        assert c.patch(f"/api/jobs/{jid}", json={"schedule": "daily 06:15"}, headers=h).json()["when"] == "every day at 06:15"
        run = c.post(f"/api/jobs/{jid}/run", headers=h)
        assert run.status_code == 202 and run.json()["session"]
        assert c.delete(f"/api/jobs/{jid}", headers=h).json() == {"deleted": True}
        assert c.delete(f"/api/jobs/{jid}", headers=h).status_code == 404
