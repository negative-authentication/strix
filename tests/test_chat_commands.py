"""Tests for the chat !command palette."""

from __future__ import annotations

import json

import pytest

from strix.interface import chat_commands as cc
from strix.interface.chat_commands import (
    _ENV_NAME,
    _FAILOVER_NAME,
    autocomplete,
    dispatch,
    get_command,
    list_commands,
)


@pytest.fixture()
def tmp_config(tmp_path, monkeypatch):
    """Point the active config file at a temp path and clear env overrides."""
    from strix.config import loader

    cfg = tmp_path / "cli-config.json"
    loader.apply_config_override(cfg)
    monkeypatch.delenv(_ENV_NAME, raising=False)
    monkeypatch.delenv(_FAILOVER_NAME, raising=False)
    yield cfg
    loader.apply_config_override(None)


# ---------------------------------------------------------------- registry


def test_registry_has_core_commands() -> None:
    names = {c.name for c in list_commands()}
    assert {
        "help",
        "models",
        "model",
        "provider",
        "routing",
        "effort",
        "failover",
        "config",
        "theme",
        "scan",
        "status",
        "budget",
        "auth",
        "clear",
        "quit",
    } <= names


def test_dispatch_none_for_plain_text() -> None:
    assert dispatch("hello world") is None
    assert dispatch("") is None


def test_dispatch_unknown_command_suggests() -> None:
    out = dispatch("!modles")
    assert "Unknown command" in out
    assert "!models" in out


def test_autocomplete_prefix() -> None:
    assert "!models" in autocomplete("!mo")
    assert "!model" in autocomplete("mo")
    assert all(r.startswith("!") for r in autocomplete("!m"))


def test_get_command_alias() -> None:
    assert get_command("?") is get_command("help")
    assert get_command("M") is get_command("model")


# ---------------------------------------------------------------- model


def test_model_show_current(tmp_config) -> None:
    out = dispatch("!model")
    assert "Current model:" in out
    assert "Source:" in out


def test_model_set_persists(tmp_config) -> None:
    out = dispatch("!model deepseek/deepseek-v4-pro")
    assert "set to deepseek/deepseek-v4-pro" in out
    data = json.loads(tmp_config.read_text())
    assert data["env"][_ENV_NAME] == "deepseek/deepseek-v4-pro"


def test_model_set_warns_bare_name(tmp_config) -> None:
    out = dispatch("!model my-private-model")
    assert "bare" in out.lower()
    assert "set to my-private-model" in out
    tmp_config.parent.mkdir(parents=True, exist_ok=True)
    # first dispatch created it
    data = json.loads(tmp_config.read_text())
    assert data["env"][_ENV_NAME] == "my-private-model"


def test_model_set_env_override_warning(tmp_config, monkeypatch) -> None:
    monkeypatch.setenv(_ENV_NAME, "openai/gpt-5.4")
    out = dispatch("!model anthropic/claude-sonnet-5")
    assert "still wins" in out
    # persisted anyway
    data = json.loads(tmp_config.read_text())
    assert data["env"][_ENV_NAME] == "anthropic/claude-sonnet-5"


# ---------------------------------------------------------------- effort


def test_effort_set_and_show(tmp_config) -> None:
    out = dispatch("!effort deepseek/deepseek-v4-flash deepseek/deepseek-v4-pro")
    assert "STRIX_EFFORT_LLMS set to" in out
    data = json.loads(tmp_config.read_text())
    assert data["env"]["STRIX_EFFORT_LLMS"] == (
        "deepseek/deepseek-v4-flash,deepseek/deepseek-v4-pro"
    )
    out2 = dispatch("!effort")
    assert "deepseek/deepseek-v4-flash" in out2


def test_effort_rejects_cross_provider(tmp_config, monkeypatch) -> None:
    monkeypatch.setenv(_ENV_NAME, "deepseek/deepseek-v4-pro")
    out = dispatch("!effort anthropic/claude-sonnet-5")
    assert "different provider" in out
    assert not tmp_config.exists() or "STRIX_EFFORT_LLMS" not in json.loads(
        tmp_config.read_text()
    ).get("env", {})


def test_effort_clear(tmp_config) -> None:
    dispatch("!effort openai/gpt-5.4")
    out = dispatch("!effort clear")
    assert "Cleared" in out
    data = json.loads(tmp_config.read_text())
    assert "STRIX_EFFORT_LLMS" not in data.get("env", {})


# ---------------------------------------------------------------- failover


def test_failover_set_and_show(tmp_config) -> None:
    out = dispatch("!failover openai/gpt-5.4 anthropic/claude-sonnet-5")
    assert "STRIX_FAILOVER_LLMS set to" in out
    out2 = dispatch("!failover")
    assert "openai/gpt-5.4" in out2


def test_failover_clear(tmp_config) -> None:
    dispatch("!failover openai/gpt-5.4")
    out = dispatch("!failover clear")
    assert "Cleared" in out


# ---------------------------------------------------------------- provider


def test_provider_list_from_families() -> None:
    out = dispatch("!provider list")
    assert "anthropic" in out
    assert "openai" in out


def test_provider_set_known_provider(tmp_config) -> None:
    out = dispatch("!provider set deepseek")
    assert "set to" in out
    data = json.loads(tmp_config.read_text())
    assert data["env"][_ENV_NAME].startswith("deepseek/")


def test_provider_set_unknown(tmp_config) -> None:
    out = dispatch("!provider set nope")
    assert "Unknown provider" in out


# ---------------------------------------------------------------- routing


def test_routing_shows_overview(tmp_config, monkeypatch) -> None:
    monkeypatch.setenv(_ENV_NAME, "openai/gpt-5.4")
    out = dispatch("!routing")
    assert "Routing overview:" in out
    assert "openai/gpt-5.4" in out
    assert "API route:" in out


def test_routing_shows_failover_chain(tmp_config) -> None:
    dispatch("!failover openai/gpt-5.4")
    out = dispatch("!routing")
    assert "Failover chain" in out
    assert "openai/gpt-5.4" in out


# ---------------------------------------------------------------- models


def test_models_lists_recommended_and_families() -> None:
    out = dispatch("!models")
    assert "Recommended models:" in out
    assert "Frontier families:" in out


def test_models_marks_current(tmp_config, monkeypatch) -> None:
    from strix.config.models import RECOMMENDED_MODEL_NAMES

    first = RECOMMENDED_MODEL_NAMES[0]
    monkeypatch.setenv(_ENV_NAME, first)
    out = dispatch("!models")
    assert "← current" in out


# ---------------------------------------------------------------- config


def test_config_masks_keys(tmp_config) -> None:
    tmp_config.parent.mkdir(parents=True, exist_ok=True)
    tmp_config.write_text(json.dumps({"env": {"LLM_API_KEY": "supersecretvalue123"}}))
    out = dispatch("!config")
    assert "supersecretvalue123" not in out
    assert "…" in out


def test_config_missing_file(tmp_config) -> None:
    out = dispatch("!config")
    assert "No config file" in out


# ---------------------------------------------------------------- budget


def test_budget_persists(tmp_config) -> None:
    out = dispatch("!budget 100")
    assert "persisted" in out
    data = json.loads(tmp_config.read_text())
    assert data["env"]["STRIX_MAX_BUDGET_USD"] == "100"


# ---------------------------------------------------------------- robustness


def test_dispatch_handler_exception_is_caught(tmp_config) -> None:
    def boom(args):
        raise RuntimeError("kaboom")

    cc.command("boom", "test")(boom)
    out = dispatch("!boom")
    assert "Error running !boom" in out
    assert "kaboom" in out


def test_dispatch_bare_bang_shows_help() -> None:
    out = dispatch("!")
    assert "Available commands:" in out
