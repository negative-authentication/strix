"""Tests for `strix llm` — the STRIX_LLM changer subcommand."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from strix.config import loader
from strix.interface import llm_cli


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the config file at a temp path and reset loader/env state."""
    monkeypatch.setattr(loader, "_DEFAULT_PATH", tmp_path / "cli-config.json")
    monkeypatch.setattr(loader, "_cached", None)
    monkeypatch.setattr(loader, "_override", None)
    monkeypatch.delenv("STRIX_LLM", raising=False)


def _config_path() -> Path:
    return loader.active_config_path()


def _env_block() -> dict[str, str]:
    data = json.loads(_config_path().read_text(encoding="utf-8"))
    return data.get("env", {})


def test_llm_get_when_unset(capsys: pytest.CaptureFixture[str]) -> None:
    rc = llm_cli.run_llm(["get"])
    assert rc == 0
    assert "no model configured" in capsys.readouterr().out


def test_llm_set_persists_and_resolves(capsys: pytest.CaptureFixture[str]) -> None:
    rc = llm_cli.run_llm(["set", "deepseek/deepseek-v4-flash"])
    assert rc == 0
    assert _env_block()["STRIX_LLM"] == "deepseek/deepseek-v4-flash"

    # The cache was invalidated, so the next load resolves the persisted value.
    assert loader.load_settings().llm.model == "deepseek/deepseek-v4-flash"
    capsys.readouterr()  # drain

    rc = llm_cli.run_llm(["get"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "deepseek/deepseek-v4-flash" in out
    assert "persisted" in out


def test_llm_set_merges_not_clobbers() -> None:
    """Setting STRIX_LLM must keep other persisted env keys (e.g. API keys)."""
    _config_path().write_text(
        json.dumps({"env": {"OPENAI_BASE_URL": "http://127.0.0.1:8790/v1"}}),
        encoding="utf-8",
    )
    llm_cli.run_llm(["set", "openai/gpt-5.4"])
    env = _env_block()
    assert env["STRIX_LLM"] == "openai/gpt-5.4"
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:8790/v1"


def test_llm_set_missing_model_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert llm_cli.run_llm(["set"]) == 2
    assert "Missing model" in capsys.readouterr().out


def test_llm_unset_clears(capsys: pytest.CaptureFixture[str]) -> None:
    llm_cli.run_llm(["set", "anthropic/claude-sonnet-4-6"])
    assert _env_block()["STRIX_LLM"] == "anthropic/claude-sonnet-4-6"
    capsys.readouterr()

    assert llm_cli.run_llm(["unset"]) == 0
    assert "STRIX_LLM" not in _env_block()
    assert loader.load_settings().llm.model is None
    capsys.readouterr()

    # Unset again is a no-op, not an error.
    assert llm_cli.run_llm(["unset"]) == 0


def test_llm_env_var_wins_over_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIX_LLM", "gemini/gemini-3.6-flash")
    llm_cli.run_llm(["set", "openai/gpt-5.4"])
    # Env var still wins at load time, per loader precedence.
    assert loader.load_settings().llm.model == "gemini/gemini-3.6-flash"
    # But the file records the persisted choice.
    assert _env_block()["STRIX_LLM"] == "openai/gpt-5.4"


def test_llm_list_marks_current(capsys: pytest.CaptureFixture[str]) -> None:
    llm_cli.run_llm(["set", "deepseek/deepseek-v4-flash"])
    capsys.readouterr()
    assert llm_cli.run_llm(["list"]) == 0
    out = capsys.readouterr().out
    assert "deepseek/deepseek-v4-flash" in out
    assert "current" in out


def test_llm_unknown_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    assert llm_cli.run_llm(["frobnicate"]) == 2
    assert "Unknown command" in capsys.readouterr().out


def test_llm_bare_corrupt_config_recovers() -> None:
    """A corrupt config file must not crash the changer."""
    _config_path().write_text("{not json", encoding="utf-8")
    assert llm_cli.run_llm(["set", "moonshot/kimi-k3"]) == 0
    assert _env_block()["STRIX_LLM"] == "moonshot/kimi-k3"
