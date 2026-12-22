"""
Scheduled jobs (phase 5).

A job is a prompt that Forge runs on a schedule, in a project, as a new
session titled after the job. Jobs run unattended: nobody is there to answer
an approval, so security and admin steps are refused (the session shows what
was refused and why), and the job's session stays in the app to read later.

Schedules, read in the config's time zone:

    daily 07:30
    weekdays 18:00
    weekly sun 19:00        (mon tue wed thu fri sat sun; full names work too)
    every 30 minutes
    every 2 hours

Jobs are kept in `jobs_path` (JSON). Runs missed while the server was down
are skipped, not caught up.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TICK_SECONDS = 20


class ScheduleError(ValueError):
    pass


def _clock(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScheduleError(f"{text!r} is not a 24-hour time like 07:30")
    return int(m.group(1)), int(m.group(2))


@dataclass(frozen=True)
class Schedule:
    kind: str                 # daily | weekdays | weekly | every
    hour: int = 0
    minute: int = 0
    day: int = 0              # weekly: 0 = Monday
    seconds: int = 0          # every

    @classmethod
    def parse(cls, text: str) -> "Schedule":
        words = str(text).strip().lower().split()
        if len(words) == 2 and words[0] in ("daily", "weekdays"):
            h, m = _clock(words[1])
            return cls(words[0], h, m)
        if len(words) == 3 and words[0] == "weekly":
            day = words[1][:3]
            if day not in DAYS:
                raise ScheduleError(f"{words[1]!r} is not a day of the week")
            h, m = _clock(words[2])
            return cls("weekly", h, m, day=DAYS.index(day))
        if len(words) == 3 and words[0] == "every" and words[1].isdigit():
            n, unit = int(words[1]), words[2].rstrip("s")
            if unit not in ("minute", "hour") or n < 1:
                raise ScheduleError("use 'every N minutes' or 'every N hours'")
            secs = n * (60 if unit == "minute" else 3600)
            if secs < 300:
                raise ScheduleError("jobs run at most every 5 minutes")
            return cls("every", seconds=secs)
        raise ScheduleError(
            "a schedule looks like 'daily 07:30', 'weekdays 18:00', 'weekly sun 19:00', "
            "'every 30 minutes' or 'every 2 hours'")

    def next_after(self, after: datetime) -> datetime:
        """The first run strictly after `after` (an aware datetime)."""
        if self.kind == "every":
            return after + timedelta(seconds=self.seconds)
        cand = after.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        for _ in range(9):
            ok = cand > after
            if self.kind == "weekdays":
                ok = ok and cand.weekday() < 5
            elif self.kind == "weekly":
                ok = ok and cand.weekday() == self.day
            if ok:
                return cand
            # step a calendar day, keeping the wall-clock time across DST changes
            nxt = (cand + timedelta(days=1)).date()
            cand = datetime(nxt.year, nxt.month, nxt.day, self.hour, self.minute, tzinfo=cand.tzinfo)
        raise AssertionError("unreachable")  # pragma: no cover

    def describe(self) -> str:
        t = f"{self.hour:02d}:{self.minute:02d}"
        if self.kind == "daily":
            return f"every day at {t}"
        if self.kind == "weekdays":
            return f"weekdays at {t}"
        if self.kind == "weekly":
            return f"every {['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'][self.day]} at {t}"
        mins = self.seconds // 60
        return f"every {mins // 60} hours" if mins % 60 == 0 and mins >= 60 else f"every {mins} minutes"


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleError(f"unknown time zone {name!r}") from exc


FIELDS = ("name", "schedule", "prompt", "project", "enabled", "kind")
KINDS = ("chat", "scorecard")   # scorecard: run the project's scorecard.yaml instead of a prompt


class JobStore:
    """Jobs in one JSON file, written atomically."""

    def __init__(self, path: str | Path, tz: str = "UTC"):
        self.path = Path(path).expanduser()
        self.tz = zone(tz)
        self._jobs: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
            for job in data.get("jobs", []):
                if isinstance(job, dict) and job.get("id"):
                    self._jobs[job["id"]] = job

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"jobs": list(self._jobs.values())}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def _plan(self, job: dict, after: datetime | None = None) -> dict:
        sched = Schedule.parse(job["schedule"])
        job["when"] = sched.describe()
        job["next_run"] = (sched.next_after(after or self.now()).timestamp()
                           if job.get("enabled", True) else None)
        return job

    def _clean(self, data: dict, partial: bool = False) -> dict:
        out = {}
        for key in FIELDS:
            if key not in data:
                continue
            val = data[key]
            if key == "enabled":
                out[key] = bool(val)
            else:
                out[key] = " ".join(str(val).split()) if key != "prompt" else str(val).strip()
        if "kind" in out:
            out["kind"] = out["kind"].lower() or "chat"
            if out["kind"] not in KINDS:
                raise ScheduleError(f"kind must be one of {', '.join(KINDS)}")
        if not partial:
            required = ["name", "schedule"]
            if out.get("kind", "chat") == "chat":
                required.append("prompt")
            elif not out.get("project"):
                raise ScheduleError("a scorecard job needs a project")
            for key in required:
                if not out.get(key):
                    raise ScheduleError(f"{key} is required")
        if "schedule" in out:
            Schedule.parse(out["schedule"])
        if len(out.get("prompt", "")) > 8000:
            raise ScheduleError("a job's prompt is limited to 8000 characters")
        out["name"] = out.get("name", "")[:80] if "name" in out else None
        if out["name"] is None:
            del out["name"]
        return out

    def list(self) -> list[dict]:
        return sorted(self._jobs.values(), key=lambda j: (j.get("next_run") or 1e18, j["name"].lower()))

    def get(self, jid: str) -> dict:
        return self._jobs[jid]

    def create(self, data: dict) -> dict:
        job = {"id": "job-" + secrets.token_hex(4), "project": "", "enabled": True, "kind": "chat",
               "created": time.time(), "last_run": None, "last_status": None, "last_session": None}
        job.update(self._clean(data))
        self._jobs[job["id"]] = self._plan(job)
        self._save()
        return job

    def update(self, jid: str, data: dict) -> dict:
        job = self._jobs[jid]
        changes = self._clean(data, partial=True)
        merged = {**job, **changes}
        if merged.get("kind", "chat") == "scorecard" and not merged.get("project"):
            raise ScheduleError("a scorecard job needs a project")
        if merged.get("kind", "chat") == "chat" and not merged.get("prompt"):
            raise ScheduleError("prompt is required")
        job.update(changes)
        self._plan(job)
        self._save()
        return job

    def delete(self, jid: str) -> None:
        del self._jobs[jid]
        self._save()

    def due(self, now: datetime | None = None) -> list[dict]:
        ts = (now or self.now()).timestamp()
        return [j for j in self._jobs.values() if j.get("enabled", True) and j.get("next_run") and j["next_run"] <= ts]

    def mark_started(self, jid: str, session: str) -> None:
        job = self._jobs[jid]
        job.update(last_run=time.time(), last_status="running", last_session=session)
        self._plan(job)   # next run counts from now, so missed runs are skipped
        self._save()

    def mark_finished(self, jid: str, status: str) -> None:
        if jid in self._jobs:
            self._jobs[jid]["last_status"] = status
            self._save()

    def replan_all(self) -> None:
        """On start: skip runs missed while the server was down."""
        if not self._jobs:
            return
        now = self.now()
        for job in self._jobs.values():
            if not job.get("next_run") or job["next_run"] <= now.timestamp():
                try:
                    self._plan(job, now)
                except ScheduleError:
                    job["enabled"] = False
                    job["next_run"] = None
        self._save()


class Scheduler:
    """Runs due jobs inside `forge serve`, one at a time."""

    def __init__(self, store: JobStore, run_job, tick: float = TICK_SECONDS):
        """`run_job(job) -> awaitable[(session_id, status)]` starts and finishes one job."""
        self.store = store
        self.run_job = run_job
        self.tick = tick
        self._task: asyncio.Task | None = None
        self._running: set[str] = set()
        self._lock = asyncio.Lock()

    def start(self) -> None:
        self.store.replan_all()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            for job in self.store.due():
                await self.run_now(job["id"])
            await asyncio.sleep(self.tick)

    async def run_now(self, jid: str) -> str | None:
        """Run one job now; returns its session id, or None if it is already running."""
        if jid in self._running:
            return None
        self._running.add(jid)
        try:
            async with self._lock:   # one job at a time; the model queue is shared anyway
                job = dict(self.store.get(jid))
                started = asyncio.get_running_loop().create_future()

                def on_session(sid: str) -> None:
                    self.store.mark_started(jid, sid)
                    if not started.done():
                        started.set_result(sid)

                try:
                    status = await self.run_job(job, on_session)
                except Exception as exc:  # a broken job must not stop the scheduler
                    status = f"error: {type(exc).__name__}"
                self.store.mark_finished(jid, status)
                return started.result() if started.done() else None
        finally:
            self._running.discard(jid)
