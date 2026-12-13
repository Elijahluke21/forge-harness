"""Phase 1: reaching an OpenAI-compatible gateway (LiteLLM on the Orin)."""

import pytest

from harness.cli import _run_doctor
from harness.client import (
    LITELLM_BASE_URL,
    OllamaClient,
    OpenAICompatClient,
    Response,
    make_client,
)
from harness.config import ConfigError, ForgeConfig, resolve_api_key
from harness.context.manager import ContextManager


def test_litellm_backend_defaults_and_key():
    client = make_client(backend="litellm", api_key="test-key")
    assert isinstance(client, OpenAICompatClient)
    assert client.model == "main-fast"
    assert str(client._api.base_url).rstrip("/") == LITELLM_BASE_URL
    assert client._api.api_key == "test-key"


def test_ollama_backend_still_works_without_key():
    client = make_client(backend="ollama", model="qwen3.6:27b")
    assert isinstance(client, OllamaClient)          # alias kept for old imports
    assert client._api.api_key == "ollama"


def test_openai_backend_requires_base_url():
    with pytest.raises(ValueError, match="base_url"):
        make_client(backend="openai", model="x")


def test_unknown_backend_lists_choices():
    with pytest.raises(ValueError, match="litellm"):
        make_client(backend="nope")


def test_api_key_read_from_named_env_var(monkeypatch):
    monkeypatch.setenv("FORGE_TEST_KEY", "  secret  ")
    assert resolve_api_key(ForgeConfig(api_key_env="FORGE_TEST_KEY")) == "secret"


def test_no_api_key_env_means_no_key():
    assert resolve_api_key(ForgeConfig()) is None


def test_missing_env_var_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("FORGE_TEST_KEY", raising=False)
    with pytest.raises(ConfigError, match="FORGE_TEST_KEY"):
        resolve_api_key(ForgeConfig(api_key_env="FORGE_TEST_KEY"))


def test_key_pasted_into_config_is_refused():
    with pytest.raises(ConfigError, match="NAME of an environment variable"):
        resolve_api_key(ForgeConfig(api_key_env="sk-1234567890abcdef"))


def test_orin_aliases_get_128k_window():
    ctx = ContextManager(model="main", budget_fraction=1.0)
    assert ctx.base_window == 131_072


async def test_doctor_reports_without_printing_key(monkeypatch, capsys):
    monkeypatch.setenv("FORGE_TEST_KEY", "do-not-print-me")
    cfg = ForgeConfig(backend="litellm", model="main-fast", api_key_env="FORGE_TEST_KEY")
    monkeypatch.setattr("harness.cli.load_config", lambda: cfg)

    async def fake_models(self):
        return ["main", "main-fast", "small"]

    async def fake_send(self, messages, system="", tools=None, max_tokens=0, on_text_chunk=None):
        return Response(text="<think>hmm</think>ready", tool_calls=[], input_tokens=12, output_tokens=3)

    monkeypatch.setattr(OpenAICompatClient, "list_models", fake_models)
    monkeypatch.setattr(OpenAICompatClient, "send", fake_send)

    class Args:
        model = None

    assert await _run_doctor(Args()) == 0
    out = capsys.readouterr().out
    assert "do-not-print-me" not in out
    assert "FORGE_TEST_KEY" in out
    assert "'ready'" in out


async def test_doctor_fails_cleanly_when_key_missing(monkeypatch):
    monkeypatch.delenv("FORGE_TEST_KEY", raising=False)
    cfg = ForgeConfig(backend="litellm", api_key_env="FORGE_TEST_KEY")
    monkeypatch.setattr("harness.cli.load_config", lambda: cfg)

    class Args:
        model = None

    assert await _run_doctor(Args()) == 1
