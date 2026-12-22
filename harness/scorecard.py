"""
Project scorecards: a fixed set of real questions that Jarvis answers on a
schedule and is graded on, so you can see when a project (the budget first)
is as reliable as the tool it is meant to replace.

A project opts in with `scorecard.yaml` in its folder:

    questions:
      - id: groceries-month
        ask: How much did we spend on groceries last month?
        expect: The answer your current budget chat gives, in a sentence.
        must_include: ["412"]          # optional: exact text the answer must contain
        must_not_include: ["I don't know"]   # optional

Each question runs in a fresh unattended session in the project, so one
answer can't lean on another. An answer passes when it contains every
`must_include` phrase, none of the `must_not_include` phrases, and (when
`expect` is given) a grading model agrees it says the same thing as the
reference. Figures are compared with commas and spacing ignored.

Results go in the project's `scores/` folder: one `<stamp>.json` and
`<stamp>.md` per run and a line per run in `history.jsonl`. The questions and
answers stay in the project folder on the NAS; nothing goes into the repo.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from harness import projects
from harness.text import strip_think

SCORECARD_FILE = "scorecard.yaml"
SCORES_DIR = "scores"
MAX_QUESTIONS = 50
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

JUDGE_SYSTEM = """You grade an assistant's answer against a reference answer to the same question.

Pass when the answer states the same facts and figures as the reference. Wording, order and extra
detail don't matter, unless the extra detail contradicts the reference. Fail when any figure, date or
name differs, when the answer leaves out something the reference says, or when it hedges, refuses or
says it can't find the information.

Reply with JSON only, no other text: {"pass": true, "reason": "one short sentence"}"""


class ScorecardError(ValueError):
    pass


@dataclass
class Question:
    id: str
    ask: str
    expect: str = ""
    must_include: list[str] = field(default_factory=list)
    must_not_include: list[str] = field(default_factory=list)


def _phrases(raw, qid: str, key: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(x, (str, int, float)) for x in raw):
        raise ScorecardError(f"{qid}: {key} must be a list of text")
    return [str(x) for x in raw if str(x).strip()]


def parse(text: str) -> list[Question]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ScorecardError(f"{SCORECARD_FILE} isn't valid YAML: {exc}") from None
    raw = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not raw:
        raise ScorecardError(f"{SCORECARD_FILE} needs a 'questions' list")
    if len(raw) > MAX_QUESTIONS:
        raise ScorecardError(f"a scorecard holds at most {MAX_QUESTIONS} questions")
    out, seen = [], set()
    for i, q in enumerate(raw, 1):
        if not isinstance(q, dict):
            raise ScorecardError(f"question {i} must be a mapping with 'id' and 'ask'")
        qid = str(q.get("id") or f"q{i}").strip()
        if not ID_RE.match(qid):
            raise ScorecardError(f"question {i}: id {qid!r} may use letters, numbers, dots, dashes and underscores")
        if qid in seen:
            raise ScorecardError(f"question id {qid!r} is used twice")
        seen.add(qid)
        ask = str(q.get("ask") or "").strip()
        if not ask:
            raise ScorecardError(f"{qid}: 'ask' is required")
        expect = str(q.get("expect") or "").strip()
        inc = _phrases(q.get("must_include"), qid, "must_include")
        exc_ = _phrases(q.get("must_not_include"), qid, "must_not_include")
        if not expect and not inc:
            raise ScorecardError(f"{qid}: give 'expect', 'must_include' or both, so there is something to grade")
        out.append(Question(qid, ask, expect, inc, exc_))
    return out


def scorecard_path(project_dir: str | Path) -> Path:
    return Path(project_dir) / SCORECARD_FILE


def load(project_dir: str | Path) -> list[Question]:
    path = scorecard_path(project_dir)
    if not path.is_file():
        raise ScorecardError(f"this project has no {SCORECARD_FILE} yet")
    return parse(path.read_text(encoding="utf-8"))


def _norm(s: str) -> str:
    s = s.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)       # 1,234 -> 1234
    s = re.sub(r"(?<=\$)\s+(?=\d)", "", s)          # $ 12 -> $12
    s = re.sub(r"(?<=\d)\.00\b", "", s)              # 12.00 -> 12
    return " ".join(s.split())


def check_phrases(answer: str, q: Question) -> list[str]:
    """What the answer got wrong on the exact-text checks (empty = fine)."""
    a = _norm(answer)
    problems = [f"missing {p!r}" for p in q.must_include if _norm(p) not in a]
    problems += [f"says {p!r}" for p in q.must_not_include if _norm(p) in a]
    return problems


def parse_verdict(reply: str) -> tuple[bool | None, str]:
    reply = strip_think(reply or "").strip()
    m = re.search(r"\{.*\}", reply, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data.get("pass"), bool):
                return data["pass"], str(data.get("reason") or "").strip()[:300]
        except (json.JSONDecodeError, AttributeError):
            pass
    return None, "the grading model gave no clear verdict"


async def judge(client, q: Question, answer: str) -> tuple[bool | None, str]:
    msg = (f"Question:\n{q.ask}\n\nReference answer:\n{q.expect}\n\n"
           f"Answer to grade:\n{answer}")
    resp = await client.send([{"role": "user", "content": msg}], system=JUDGE_SYSTEM, max_tokens=400)
    return parse_verdict(resp.text)


def _last_answer(store, sid: str) -> tuple[str, str]:
    """(answer text, error) from a finished session's events."""
    answer, error = "", ""
    for e in store.read(sid):
        if e.kind == "assistant_message":
            answer = e.data.get("text", "")
        elif e.kind == "error":
            error = e.data.get("message", "")
    return answer.strip(), error


def summary(result: dict) -> dict:
    keys = ("project", "started", "finished", "passed", "total", "stamp")
    return {k: result[k] for k in keys if k in result}


def history(project_dir: str | Path, limit: int = 12) -> list[dict]:
    f = Path(project_dir) / SCORES_DIR / "history.jsonl"
    if not f.is_file():
        return []
    rows = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:]


def status(project_dir: str | Path) -> dict:
    """What the Projects panel shows: whether a scorecard exists and how it last went."""
    path = scorecard_path(project_dir)
    out: dict = {"exists": path.is_file(), "questions": 0, "error": "", "latest": None, "history": []}
    if out["exists"]:
        try:
            out["questions"] = len(parse(path.read_text(encoding="utf-8")))
        except ScorecardError as exc:
            out["error"] = str(exc)
    out["history"] = history(project_dir)
    out["latest"] = out["history"][-1] if out["history"] else None
    return out


def _report_md(result: dict) -> str:
    lines = [f"# Scorecard · {result['project']} · {result['started_label']}", "",
             f"**{result['passed']} of {result['total']} passed.**", ""]
    for r in result["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        lines.append(f"## {mark} · {r['id']}")
        lines.append("")
        lines.append(f"**Asked:** {r['ask']}")
        lines.append("")
        lines.append(f"**Answer:** {r['answer'] or '(no answer)'}")
        lines.append("")
        if r["problems"]:
            lines.append("**Problems:** " + "; ".join(r["problems"]))
            lines.append("")
        if r["reason"]:
            lines.append(f"**Grader:** {r['reason']}")
            lines.append("")
        lines.append(f"Session `{r['session']}`")
        lines.append("")
    return "\n".join(lines)


def _write(project_dir: Path, result: dict) -> None:
    out = project_dir / SCORES_DIR
    out.mkdir(exist_ok=True)
    (out / f"{result['stamp']}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (out / f"{result['stamp']}.md").write_text(_report_md(result), encoding="utf-8")
    with (out / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(summary(result)) + "\n")


async def run_scorecard(manager, project: str, on_session=None) -> dict:
    """
    Ask every question in a fresh unattended session in `project`, grade the
    answers, write the report, and return the result. `manager` is a
    harness.service.SessionManager.
    """
    from harness.scheduler import zone

    cfg = manager.cfg
    try:
        info = projects.get_project(cfg.projects_dir, project, cfg.instructions_file)
    except KeyError:
        raise ScorecardError(f"no project called {project!r}") from None
    except projects.ProjectError as exc:
        raise ScorecardError(str(exc)) from None
    pdir = Path(info["path"])
    questions = load(pdir)
    now = datetime.now(zone(cfg.timezone))
    result = {"project": info["name"], "started": now.timestamp(),
              "started_label": now.strftime("%b %d %Y %H:%M"),
              "stamp": now.strftime("%Y-%m-%d-%H%M%S"), "results": []}
    grader = manager.client or manager.router.for_role("verifier")
    for q in questions:
        meta = manager.create(title=f"Scorecard · {q.id} · {now.strftime('%b %d %H:%M')}",
                              project=info["name"], unattended=True)
        sid = meta["id"]
        manager.store.update_meta(sid, scorecard=True)
        if on_session:
            on_session(sid)
            on_session = None
        await manager.send(sid, q.ask)
        await manager.wait_idle(sid)
        answer, error = _last_answer(manager.store, sid)
        problems = [] if answer else [f"no answer ({error or 'the turn ended without one'})"]
        if answer:
            problems += check_phrases(answer, q)
        verdict, reason = None, ""
        if answer and q.expect:
            try:
                verdict, reason = await judge(grader, q, answer)
            except Exception as exc:  # grading model down: count it, keep going
                verdict, reason = None, f"grading failed: {type(exc).__name__}"
        passed = bool(answer) and not problems and (verdict is True if q.expect else True)
        result["results"].append({"id": q.id, "ask": q.ask, "answer": answer, "passed": passed,
                                  "problems": problems, "verdict": verdict, "reason": reason,
                                  "session": sid})
    result["passed"] = sum(r["passed"] for r in result["results"])
    result["total"] = len(result["results"])
    result["finished"] = datetime.now(zone(cfg.timezone)).timestamp()
    _write(pdir, result)
    return result
