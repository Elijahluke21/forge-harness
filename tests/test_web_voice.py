"""Phase 4 server side: voice through the gateway, rename, and the web app at /."""

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient, text
from harness.config import ForgeConfig
from harness.server import create_app
from harness.service import SessionManager
from harness.voice import Voice, VoiceError


def _gateway(seen):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("authorization") != "Bearer k-123":
            return httpx.Response(401)
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": " Jarvis, what's my budget? "})
        if request.url.path.endswith("/audio/speech"):
            return httpx.Response(200, content=b"ID3fake-mp3", headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)
    return httpx.MockTransport(handle)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_API_KEY", "k-123")
    return ForgeConfig(backend="litellm", base_url="http://orin:4000/v1", api_key_env="FORGE_API_KEY",
                       sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                       workspace=str(tmp_path), stream=False)


async def test_voice_goes_to_the_gateway_with_the_key(cfg):
    seen = []
    v = Voice(cfg, transport=_gateway(seen))
    assert await v.transcribe(b"\x1aE\xdf\xa3audio", "audio/webm;codecs=opus") == "Jarvis, what's my budget?"
    assert seen[0].url == "http://orin:4000/v1/audio/transcriptions"
    assert b'name="model"' in seen[0].content and b"stt" in seen[0].content
    audio = await v.speak("Good evening.", "bm_lewis")
    assert audio.startswith(b"ID3")
    import json
    body = json.loads(seen[1].content)
    assert body == {"model": "tts", "input": "Good evening.", "voice": "bm_lewis", "response_format": "mp3"}


async def test_voice_rejects_bad_input(cfg):
    v = Voice(cfg, transport=_gateway([]))
    with pytest.raises(VoiceError):
        await v.transcribe(b"", "audio/webm")
    with pytest.raises(VoiceError):
        await v.transcribe(b"x", "text/html")
    with pytest.raises(VoiceError):
        await v.speak("   ")
    with pytest.raises(VoiceError):
        await v.speak("hi", "someone-elses-voice")


def _client(cfg, tmp_path, web_dir=None, token=None):
    mgr = SessionManager(cfg, client=FakeClient(lambda m, s, t: text("ok")))
    app = create_app(mgr, token=token, voice=Voice(cfg, transport=_gateway([])), web_dir=web_dir)
    return TestClient(app)


def test_voice_endpoints(cfg, tmp_path):
    with _client(cfg, tmp_path, token="tok") as c:
        h = {"Authorization": "Bearer tok"}
        assert c.post("/api/voice/transcribe", content=b"abc", headers={"content-type": "audio/ogg"}).status_code == 401
        r = c.post("/api/voice/transcribe", content=b"abc", headers={**h, "content-type": "audio/ogg"})
        assert r.json() == {"text": "Jarvis, what's my budget?"}
        r = c.post("/api/voice/speak", json={"text": "hello"}, headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
        assert c.post("/api/voice/speak", json={"text": ""}, headers=h).status_code == 400
        v = c.get("/api/voice", headers=h).json()
        assert v["voice"] == "bm_george" and v["wake_word"] == "jarvis" and "bm_lewis" in v["voices"]


def test_rename_session(cfg, tmp_path):
    with _client(cfg, tmp_path) as c:
        sid = c.post("/api/sessions", json={}).json()["id"]
        assert c.patch(f"/api/sessions/{sid}", json={"title": "  Budget   review "}).json()["title"] == "Budget review"
        assert c.patch(f"/api/sessions/{sid}", json={"title": ""}).status_code == 400
        assert c.patch("/api/sessions/nope-123", json={"title": "x"}).status_code == 404


def test_web_app_served_when_built(cfg, tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>Jarvis</title>")
    (web / "assets" / "app.js").write_text("console.log(1)")
    with _client(cfg, tmp_path, web_dir=web, token="tok") as c:
        assert "Jarvis" in c.get("/").text                 # the page is public
        assert c.get("/assets/app.js").status_code == 200
        assert c.get("/api/sessions").status_code == 401   # the API is not
        assert c.get("/api/health").json()["ok"]


def test_placeholder_when_not_built(cfg, tmp_path):
    with _client(cfg, tmp_path, web_dir=tmp_path / "missing") as c:
        assert "isn't built" in c.get("/").text


def test_home_screen_files_are_served(cfg, tmp_path):
    import json
    import shutil
    from pathlib import Path
    public = Path(__file__).parent.parent / "web" / "public"
    web = tmp_path / "web"
    shutil.copytree(public, web)
    (web / "index.html").write_text("<!doctype html><title>Jarvis</title>")
    with _client(cfg, tmp_path, web_dir=web) as c:
        r = c.get("/manifest.webmanifest")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
        manifest = json.loads(r.text)
        assert manifest["display"] == "standalone" and manifest["short_name"] == "Jarvis"
        for icon in manifest["icons"]:
            got = c.get(icon["src"])
            assert got.status_code == 200 and got.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert c.get("/apple-touch-icon.png").status_code == 200
