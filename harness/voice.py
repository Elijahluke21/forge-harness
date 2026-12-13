"""
Voice for the web app: speech to text and text to speech through the same
LiteLLM gateway the models use (aliases `stt` and `tts` on the Orin), so audio
never leaves the tailnet and the gateway key stays on the engine.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from harness.client import LITELLM_BASE_URL, OLLAMA_BASE_URL
from harness.config import ForgeConfig, resolve_api_key

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_SPEAK_CHARS = 4_000

# Kokoro's British male voices first: the closest to a JARVIS-style voice
# without copying anyone's real voice. Each person picks their own.
VOICES = ["bm_george", "bm_lewis", "bm_daniel", "bm_fable",
          "bf_emma", "bf_isabella", "am_michael", "am_adam", "af_heart", "af_bella"]

AUDIO_TYPES = {
    "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/mpeg": "mp3",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/aac": "aac",
}


class VoiceError(RuntimeError):
    pass


def gateway_url(cfg: ForgeConfig) -> str:
    if cfg.base_url:
        return cfg.base_url.rstrip("/")
    return LITELLM_BASE_URL if cfg.backend == "litellm" else OLLAMA_BASE_URL


@dataclass
class Voice:
    cfg: ForgeConfig
    transport: httpx.AsyncBaseTransport | None = None   # tests swap in a mock

    def _client(self) -> httpx.AsyncClient:
        key = resolve_api_key(self.cfg)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return httpx.AsyncClient(base_url=gateway_url(self.cfg), headers=headers,
                                 timeout=120, transport=self.transport)

    def settings(self) -> dict:
        return {"stt_model": self.cfg.voice_stt_model, "tts_model": self.cfg.voice_tts_model,
                "voice": self.cfg.voice_name, "voices": VOICES, "wake_word": self.cfg.wake_word}

    async def transcribe(self, audio: bytes, content_type: str) -> str:
        if not audio:
            raise VoiceError("no audio")
        if len(audio) > MAX_AUDIO_BYTES:
            raise VoiceError("recording is too long")
        base_type = (content_type or "audio/webm").split(";")[0].strip().lower()
        ext = AUDIO_TYPES.get(base_type)
        if not ext:
            raise VoiceError(f"unsupported audio type {base_type}")
        async with self._client() as http:
            r = await http.post("/audio/transcriptions",
                                data={"model": self.cfg.voice_stt_model},
                                files={"file": (f"speech.{ext}", audio, base_type)})
        if r.status_code != 200:
            raise VoiceError(f"speech to text failed ({r.status_code})")
        try:
            return str(r.json().get("text", "")).strip()
        except ValueError:
            return r.text.strip()

    async def speak(self, text: str, voice: str | None = None) -> bytes:
        text = (text or "").strip()
        if not text:
            raise VoiceError("nothing to say")
        voice = voice or self.cfg.voice_name
        if voice not in VOICES and voice != self.cfg.voice_name:
            raise VoiceError(f"unknown voice {voice}")
        async with self._client() as http:
            r = await http.post("/audio/speech", json={
                "model": self.cfg.voice_tts_model, "input": text[:MAX_SPEAK_CHARS],
                "voice": voice, "response_format": "mp3"})
        if r.status_code != 200:
            raise VoiceError(f"text to speech failed ({r.status_code})")
        return r.content
