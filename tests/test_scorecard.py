"""Project scorecards: real questions answered on a schedule and graded."""

import json

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient, text
from harness import projects, scorecard
from harness.config import ForgeConfig
from harness.scheduler import JobStore, ScheduleError
from harness.server import create_app
from harness.service import SessionManager

CARD = """
questions:
  - id: groceries
    ask: How much on groceries this month?
    expect: 1,234.50 on groceries.
    must_include: ["1234.50"]
  - id: over-plan
    ask: Which categories are over plan?
    expect: Dining out is over plan.
  - id: phrase-only
    ask: What is the savings category called?
    must_include: ["Rainy day"]
    must_not_include: ["I don't know"]
"""


def _cfg(tmp_path, **kw):
    base = dict(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                workspace=str(tmp_path / "ws"), projects_dir=str(tmp_path / "projects"),
                jobs_path=str(tmp_path / "jobs.json"), stream=False, scheduler_enabled=False)
    base.update(kw)
    (tmp_path / "ws").mkdir(exist_ok=True)
    return ForgeConfig(**base)


def _answers(m, system, tools):
    """Answers the three questions (one of them wrongly) and plays the grader."""
    last = m[-1]["content"] if isinstance(m[-1]["content"], str) else ""
    if system == scorecard.JUDGE_SYSTEM:
        wrong = "Travel" in last.split("Answer to grade:")[-1]
        return text(json.dumps({"pass": not wrong, "reason": "differs" if wrong else "same facts"}))
    if "groceries" in last:
        return text("<think>adding up</think>You spent $1,234.50 on groceries.")
    if "over plan" in last:
        return text("Travel is over plan.")
    if "savings" in last:
        return text("It's called Rainy Day.")
    return text("?")


def _project(cfg, card=CARD):
    info = projects.create_project(cfg.projects_dir, "Budget", "budget")
    if card is not None:
        (scorecard.scorecard_path(info["path"])).write_text(card, encoding="utf-8")
    return info


# -- parsing and checks ---------------------------------------------------

def test_parse_reads_questions_and_defaults():
    qs = scorecard.parse(CARD)
    assert [q.id for q in qs] == ["groceries", "over-plan", "phrase-only"]
    assert qs[0].must_include == ["1234.50"] and qs[2].must_not_include == ["I don't know"]


@pytest.mark.parametrize("bad, words", [
    ("nope: 1", "questions"),
    ("questions: []", "questions"),
    ("questions:\n  - id: a\n    expect: x", "'ask' is required"),
    ("questions:\n  - id: a\n    ask: q", "something to grade"),
    ("questions:\n  - {id: a, ask: q, expect: x}\n  - {id: a, ask: q, expect: x}", "used twice"),
    ("questions:\n  - {id: '../x', ask: q, expect: x}", "may use letters"),
    ("questions: [", "valid YAML"),
])
def test_parse_refuses_bad_files(bad, words):
    with pytest.raises(scorecard.ScorecardError, match=words):
        scorecard.parse(bad)


def test_phrase_checks_ignore_commas_case_and_cents():
    q = scorecard.Question("a", "q", must_include=["1234.50", "rainy day", "$12"], must_not_include=["unsure"])
    assert scorecard.check_phrases("Rainy Day has $1,234.50 and $12.00", q) == []
    assert scorecard.check_phrases("Rainy Day: 99, I'm unsure", q) == ["missing '1234.50'", "missing '$12'", "says 'unsure'"]


def test_verdicts_survive_think_blocks_and_chatter():
    assert scorecard.parse_verdict('<think>hmm {"pass": false}</think>Sure: {"pass": true, "reason": "ok"}') == (True, "ok")
    assert scorecard.parse_verdict("looks right to me")[0] is None


# -- running ----------------------------------------------------------------

async def test_run_asks_each_question_in_its_own_chat_and_writes_reports(tmp_path):
    cfg = _cfg(tmp_path)
    info = _project(cfg)
    mgr = SessionManager(cfg, client=FakeClient(_answers))
    seen = []
    result = await scorecard.run_scorecard(mgr, "Budget", on_session=seen.append)
    by_id = {r["id"]: r for r in result["results"]}
    assert (result["passed"], result["total"]) == (2, 3)
    assert by_id["groceries"]["passed"] and by_id["groceries"]["answer"] == "You spent $1,234.50 on groceries."
    assert not by_id["over-plan"]["passed"] and by_id["over-plan"]["reason"] == "differs"
    assert by_id["phrase-only"]["passed"] and by_id["phrase-only"]["verdict"] is None
    sessions = {r["session"] for r in result["results"]}
    assert len(sessions) == 3 and seen == [result["results"][0]["session"]]
    for sid in sessions:
        meta = mgr.store.meta(sid)
        assert meta["unattended"] and meta["scorecard"] and meta["project"] == "Budget"
    scores = tmp_path / "projects" / "Budget" / "scores"
    assert (scores / f"{result['stamp']}.json").is_file()
    md = (scores / f"{result['stamp']}.md").read_text()
    assert "2 of 3 passed" in md and "FAIL · over-plan" in md
    st = scorecard.status(info["path"])
    assert st["exists"] and st["questions"] == 3 and st["latest"]["passed"] == 2


async def test_a_turn_with_no_answer_fails_that_question_only(tmp_path):
    cfg = _cfg(tmp_path)
    _project(cfg, "questions:\n  - {id: a, ask: boom, expect: x}\n  - {id: b, ask: 'What is the savings category called?', must_include: [rainy]}")

    def handler(m, s, t):
        if m[-1]["content"] == "boom":
            raise RuntimeError("model fell over")
        return _answers(m, s, t)

    result = await scorecard.run_scorecard(SessionManager(cfg, client=FakeClient(handler)), "Budget")
    a, b = result["results"]
    assert not a["passed"] and "no answer" in a["problems"][0] and "model fell over" in a["problems"][0]
    assert b["passed"]


async def test_run_needs_a_scorecard_file(tmp_path):
    cfg = _cfg(tmp_path)
    _project(cfg, card=None)
    with pytest.raises(scorecard.ScorecardError, match="no scorecard.yaml"):
        await scorecard.run_scorecard(SessionManager(cfg, client=FakeClient(_answers)), "Budget")


def test_budget_template_ships_an_example_not_a_live_scorecard(tmp_path):
    cfg = _cfg(tmp_path)
    info = projects.create_project(cfg.projects_dir, "Money", "budget")
    assert (tmp_path / "projects" / "Money" / "scorecard.example.yaml").is_file()
    assert not scorecard.status(info["path"])["exists"]
    scorecard.parse((tmp_path / "projects" / "Money" / "scorecard.example.yaml").read_text())


# -- jobs and the server ----------------------------------------------------

def test_scorecard_jobs_need_a_project_but_no_prompt(tmp_path):
    store = JobStore(tmp_path / "jobs.json", "America/Chicago")
    job = store.create({"name": "Score budget", "schedule": "weekly sun 19:00", "kind": "scorecard",
                        "project": "Budget"})
    assert job["kind"] == "scorecard" and not job.get("prompt")
    assert store.create({"name": "n", "schedule": "daily 07:30", "prompt": "p"})["kind"] == "chat"
    with pytest.raises(ScheduleError, match="needs a project"):
        store.create({"name": "n", "schedule": "daily 07:30", "kind": "scorecard"})
    with pytest.raises(ScheduleError, match="kind must be"):
        store.create({"name": "n", "schedule": "daily 07:30", "prompt": "p", "kind": "other"})
    with pytest.raises(ScheduleError, match="prompt is required"):
        store.update(job["id"], {"kind": "chat"})


async def test_a_scorecard_job_runs_the_scorecard(tmp_path):
    cfg = _cfg(tmp_path)
    _project(cfg)
    mgr = SessionManager(cfg, client=FakeClient(_answers))
    status = await mgr.run_job({"id": "job-1", "name": "Score", "kind": "scorecard", "project": "Budget"})
    assert status == "scored 2/3"


def test_server_scorecard_endpoints(tmp_path):
    cfg = _cfg(tmp_path)
    _project(cfg)
    projects.create_project(cfg.projects_dir, "Empty", "blank")
    mgr = SessionManager(cfg, client=FakeClient(_answers))
    with TestClient(create_app(mgr, token="t")) as c:
        h = {"Authorization": "Bearer t"}
        st = c.get("/api/projects/Budget/scorecard", headers=h).json()
        assert st["exists"] and st["questions"] == 3 and st["latest"] is None and not st["running"]
        assert c.get("/api/projects/Empty/scorecard", headers=h).json()["exists"] is False
        assert c.post("/api/projects/Empty/scorecard/run", headers=h).status_code == 400
        assert c.get("/api/projects/Nope/scorecard", headers=h).status_code == 404
        bad = c.post("/api/jobs", headers=h, json={"name": "s", "schedule": "daily 07:30",
                                                    "kind": "scorecard", "project": "Empty"})
        assert bad.status_code == 400 and "scorecard.yaml" in bad.json()["detail"]
        assert c.post("/api/jobs", headers=h, json={"name": "s", "schedule": "daily 07:30",
                                                     "kind": "scorecard", "project": "Budget"}).status_code == 201
        r = c.post("/api/projects/Budget/scorecard/run", headers=h)
        assert r.status_code == 202 and r.json()["questions"] == 3
        import time
        for _ in range(300):
            st = c.get("/api/projects/Budget/scorecard", headers=h).json()
            if st["latest"]:
                break
            time.sleep(0.01)
        assert st["latest"]["passed"] == 2 and not st["running"]
