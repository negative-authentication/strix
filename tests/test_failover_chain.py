"""Tests for the STRIX_FAILOVER_LLMS failover chain."""

from __future__ import annotations

from agents import RunConfig

from strix.config.settings import LlmSettings, Settings
from strix.core.execution import (
    _failover_chain,
    _failover_run_config,
)
from strix.llm.request_log import current_call_context, set_failover_model


def _settings(failover: list[str]) -> Settings:
    """A full Settings whose llm block carries the given failover chain."""
    return Settings(llm=LlmSettings(STRIX_FAILOVER_LLMS=",".join(failover)))


def _run_config(model: str = "openai/gpt-5.4") -> RunConfig:
    return RunConfig(model=model, model_provider=None)


# ---------------------------------------------------------------- chain


def test_failover_chain_from_settings(monkeypatch) -> None:
    # execution.py does `from strix.config import load_settings` at call time;
    # patching the package attribute covers it.
    import strix.config as sc

    monkeypatch.setattr(sc, "load_settings", lambda: _settings(["a/b", "c/d"]))
    assert _failover_chain(_run_config()) == ["a/b", "c/d"]


def test_failover_chain_excludes_current_model(monkeypatch) -> None:
    import strix.config as sc

    monkeypatch.setattr(sc, "load_settings", lambda: _settings(["a/b", "c/d"]))
    assert _failover_chain(_run_config("c/d")) == ["a/b"]


def test_failover_chain_empty_when_unset(monkeypatch) -> None:
    import strix.config as sc

    monkeypatch.setattr(sc, "load_settings", lambda: _settings([]))
    assert _failover_chain(_run_config()) == []


def test_failover_chain_survives_broken_settings(monkeypatch) -> None:
    def boom():
        raise RuntimeError("broken settings")

    import strix.config as sc

    monkeypatch.setattr(sc, "load_settings", boom)
    assert _failover_chain(_run_config()) == []


# ---------------------------------------------------------------- run config


def test_failover_run_config_swaps_model(monkeypatch) -> None:
    settings = _settings(["deepseek/deepseek-v4-pro"])
    base = _run_config("openai/gpt-5.4")
    swapped = _failover_run_config(base, "deepseek/deepseek-v4-pro", settings)
    assert swapped.model == "deepseek/deepseek-v4-pro"
    assert swapped.model is not base.model
    assert swapped.model_provider is not base.model_provider
    assert swapped.model_settings is not base.model_settings
    # sandbox and other fields ride along
    assert swapped.sandbox is base.sandbox


# ---------------------------------------------------------------- context


def test_set_failover_model_stamps_context() -> None:
    set_failover_model("xai/grok-4")
    ctx = current_call_context()
    assert ctx.failover_model == "xai/grok-4"
    set_failover_model(None)
    assert current_call_context().failover_model is None


# ---------------------------------------------------------------- settings


def test_settings_parse_comma_separated_failover() -> None:
    s = LlmSettings(STRIX_FAILOVER_LLMS="a/b, c/d")
    assert s.failover_models == ["a/b", "c/d"]


def test_settings_parse_json_failover() -> None:
    s = LlmSettings(STRIX_FAILOVER_LLMS='["a/b", "c/d"]')
    assert s.failover_models == ["a/b", "c/d"]


def test_settings_empty_failover_default() -> None:
    assert LlmSettings().failover_models == []
