"""Jarvis knows who it's talking to, and can save what it learns."""

from fastapi.testclient import TestClient

from conftest import FakeClient, text
from harness.app import build_forge
from harness.config import ForgeConfig
from harness.memory import tools as memory_tools
from harness.memory.store import MemoryStore
from harness.prompt import MAX_PROFILE_CHARS, about_user, load_profile, save_profile
from harness.server import create_app
from harness.service import SessionManager
from harness.tools.registry import ToolRegistry


def _cfg(tmp_path, **kw):
    (tmp_path / "ws").mkdir(exist_ok=True)
    return ForgeConfig(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                       workspace=str(tmp_path / "ws"), projects_dir=str(tmp_path / "projects"),
                       jobs_path=str(tmp_path / "jobs.json"), profile_path=str(tmp_path / "profile.md"),
                       stream=False, scheduler_enabled=False, **kw)


def test_orchestrator_can_write_and_delete_memory(tmp_path):
    forge = build_forge(_cfg(tmp_path), client=FakeClient(lambda m, s, t: text("ok")))
    names = set(forge.orchestrator.registry.names())
    assert {"memory_write", "memory_delete", "memory_read", "memory_search"} <= names
    workers = set(forge.worker_registry.names())
    assert "memory_write" not in workers and "memory_delete" not in workers


async def test_memory_write_then_delete_round_trip(tmp_path):
    store = MemoryStore(tmp_path / "m.json")
    reg = ToolRegistry()
    memory_tools.register(reg, store)
    out = await reg.execute("memory_write", {"key": "home", "content": "Lives in Gardendale", "tags": ["pinned"]})
    assert "remembered" in str(out)
    assert MemoryStore(tmp_path / "m.json").get("home").content == "Lives in Gardendale"
    await reg.execute("memory_delete", {"key": "home"})
    assert MemoryStore(tmp_path / "m.json").get("home") is None


def test_prompt_says_who_jarvis_is_talking_to(tmp_path):
    save_profile(tmp_path / "profile.md", "Married to Bella. Likes short answers.")
    forge = build_forge(_cfg(tmp_path), client=FakeClient(lambda m, s, t: text("ok")))
    system = forge.orchestrator.system
    assert "You're talking with Eli" in system
    assert "Married to Bella. Likes short answers." in system
    assert "memory_write" in system


def test_about_user_without_a_name_or_profile():
    section = about_user("", "")
    assert "the person who runs this Forge" in section
    assert "What they've told you" not in section


def test_profile_file_is_optional_and_capped(tmp_path):
    assert load_profile(tmp_path / "missing.md") == ""
    p = tmp_path / "deep" / "profile.md"
    assert save_profile(p, "  hello  ") == "hello"
    assert load_profile(p) == "hello"
    try:
        save_profile(p, "x" * (MAX_PROFILE_CHARS + 1))
    except ValueError as exc:
        assert "limited" in str(exc)
    else:
        raise AssertionError("an oversized profile should be refused")
    assert load_profile(p) == "hello"


def test_profile_api(tmp_path):
    mgr = SessionManager(_cfg(tmp_path), client=FakeClient(lambda m, s, t: text("ok")))
    with TestClient(create_app(mgr, token="t")) as c:
        h = {"Authorization": "Bearer t"}
        assert c.get("/api/profile").status_code == 401
        r = c.get("/api/profile", headers=h).json()
        assert r["name"] == "Eli" and r["text"] == "" and r["max_chars"] == MAX_PROFILE_CHARS
        r = c.put("/api/profile", json={"text": "Works at Kratos."}, headers=h)
        assert r.status_code == 200 and r.json()["text"] == "Works at Kratos."
        assert c.get("/api/profile", headers=h).json()["text"] == "Works at Kratos."
        assert c.put("/api/profile", json={}, headers=h).status_code == 400
        assert c.put("/api/profile", json={"text": "x" * (MAX_PROFILE_CHARS + 1)}, headers=h).status_code == 400
