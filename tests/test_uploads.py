"""Files and photos attached to a chat from the web app."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient, text
from harness import uploads
from harness.config import ForgeConfig
from harness.server import create_app
from harness.service import SessionManager


def _cfg(tmp_path):
    (tmp_path / "ws").mkdir(exist_ok=True)
    return ForgeConfig(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                       workspace=str(tmp_path / "ws"), projects_dir=str(tmp_path / "projects"),
                       jobs_path=str(tmp_path / "jobs.json"), stream=False, scheduler_enabled=False)


@pytest.mark.parametrize("raw, want", [
    ("statement.csv", "statement.csv"),
    ("../../etc/passwd", "passwd"),
    ("C:\\\\Users\\\\Eli\\\\IMG 0042.HEIC", "IMG 0042.HEIC"),
    ("we|ird<na>me?.pdf", "we_ird_na_me_.pdf"),
    ("...", "file"),
    ("", "file"),
])
def test_safe_names(raw, want):
    assert uploads.safe_name(raw) == want


def test_save_never_overwrites_and_refuses_empty_or_huge(tmp_path, monkeypatch):
    now = datetime(2026, 12, 23, 9, 30, 0)
    a = uploads.save(tmp_path, "a.csv", b"1", now)
    b = uploads.save(tmp_path, "a.csv", b"2", now)
    assert a.name == "20261223-093000-a.csv" and b.name == "20261223-093000-2-a.csv"
    assert a.read_bytes() == b"1" and a.parent == tmp_path / "uploads"
    with pytest.raises(uploads.UploadError, match="empty"):
        uploads.save(tmp_path, "x", b"")
    monkeypatch.setattr(uploads, "MAX_BYTES", 4)
    with pytest.raises(uploads.UploadError, match="limited"):
        uploads.save(tmp_path, "x", b"12345")


def test_note_says_what_jarvis_can_do_with_each_file():
    note = uploads.note([{"path": "uploads/a.csv", "type": "text/csv", "size": 2048},
                         {"path": "uploads/b.jpg", "type": "image/jpeg", "size": 3_000_000},
                         {"path": "uploads/c.pdf", "type": "application/pdf", "size": 10}])
    lines = note.splitlines()
    assert lines[1] == "- `uploads/a.csv` (text/csv, 2 KB)"
    assert "can't see images yet" in lines[2] and "2.9 MB" in lines[2]
    assert "not plain text" in lines[3]


def test_upload_then_send_tells_jarvis_where_the_file_is(tmp_path):
    cfg = _cfg(tmp_path)
    seen = []

    def reply(m, s, t):
        seen.append(m[-1]["content"])
        return text("got it")

    mgr = SessionManager(cfg, client=FakeClient(reply))
    with TestClient(create_app(mgr, token="t")) as c:
        h = {"Authorization": "Bearer t"}
        sid = c.post("/api/sessions", json={}, headers=h).json()["id"]
        r = c.post(f"/api/sessions/{sid}/files?name=bank%20export.csv", content=b"date,amount\n",
                   headers={**h, "content-type": "text/csv"})
        assert r.status_code == 201
        up = r.json()
        assert up["path"].startswith("uploads/") and up["path"].endswith("-bank export.csv") and up["size"] == 12
        assert (tmp_path / "ws" / up["path"]).read_bytes() == b"date,amount\n"
        assert c.post(f"/api/sessions/{sid}/messages", json={"text": "", "files": ["uploads/nope.csv"]},
                      headers=h).status_code == 400
        assert c.post(f"/api/sessions/{sid}/files?name=x", content=b"", headers=h).status_code == 400
        assert c.post("/api/sessions/nope-1/files?name=x", content=b"1", headers=h).status_code == 404
        r = c.post(f"/api/sessions/{sid}/messages", json={"text": "Sort this", "files": [up["path"]]}, headers=h)
        assert r.status_code == 202
        for _ in range(300):
            if seen:
                break
            import time
            time.sleep(0.01)
        assert seen[0].startswith("Sort this\n\nAttached files") and up["path"] in seen[0]


def test_files_alone_are_enough_to_send(tmp_path):
    cfg = _cfg(tmp_path)
    mgr = SessionManager(cfg, client=FakeClient(lambda m, s, t: text("ok")))
    with TestClient(create_app(mgr)) as c:
        sid = c.post("/api/sessions", json={}).json()["id"]
        path = c.post(f"/api/sessions/{sid}/files?name=a.txt", content=b"hi").json()["path"]
        assert c.post(f"/api/sessions/{sid}/messages", json={"files": [path]}).status_code == 202
        assert c.post(f"/api/sessions/{sid}/messages", json={"files": "a.txt"}).status_code == 400
