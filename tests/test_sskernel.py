"""Tests for the SwarmState kernel + self-learning integration.

Covers the pure-Python learning registry (no kernel needed), the ctypes
binding against the real ``libswarmstate.so`` (skipped when unavailable),
the agent tool surface, and runner wiring helpers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from strix.sskernel import binding, learning, wire


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _reset_learning_singleton():
    """Each test gets its own registry dir (env-var override) — reset the
    process-wide singleton so it is rebuilt per test."""
    learning._registry = None
    yield
    learning._registry = None


# ----------------------------------------------------------------------
# Learning registry (pure Python)
# ----------------------------------------------------------------------
def test_registry_record_and_rate(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    assert reg.rate("STRAT:x:DELTA") is None

    reg.record("STRAT:x:DELTA", ok=True, latency_us=100, tag="m0:d0:bc")
    reg.record("STRAT:x:DELTA", ok=False, latency_us=200, tag="m0:d0:bc")
    rate, samples = reg.rate("STRAT:x:DELTA")
    assert rate == 0.5
    assert samples == 2

    stats = reg.stats("STRAT:x:DELTA")
    assert stats["samples"] == 2
    assert stats["avg_us"] == 150
    assert stats["min_us"] == 100
    assert stats["max_us"] == 200
    assert stats["tag"] == "m0:d0:bc"


def test_registry_persists_across_reload(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    reg = learning.LearningRegistry(path)
    reg.record("TOOL:repo/READ:kernel_read", ok=True, latency_us=50)
    reg.record("TOOL:repo/READ:kernel_read", ok=True, latency_us=60)

    reg2 = learning.LearningRegistry(path)
    rate, samples = reg2.rate("TOOL:repo/READ:kernel_read")
    assert rate == 1.0
    assert samples == 2


def test_decide_cold_start_returns_default(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    winner = reg.decide(
        signature="repo/code-explore",
        kind="STRAT",
        candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
        default="DELTA",
    )
    assert winner == "DELTA"


def test_decide_needs_two_samples_and_rate(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    # One perfect sample is not enough to route.
    reg.record("STRAT:repo/code-explore:FULL", ok=True)
    assert (
        reg.decide(
            signature="repo/code-explore",
            kind="STRAT",
            candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
            default="DELTA",
        )
        == "DELTA"
    )
    # Two samples, rate 0.5 — not above the 0.5 threshold.
    reg.record("STRAT:repo/code-explore:FULL", ok=False)
    assert (
        reg.decide(
            signature="repo/code-explore",
            kind="STRAT",
            candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
            default="DELTA",
        )
        == "DELTA"
    )


def test_decide_proven_winner_beats_default(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    sig = "repo/code-explore"
    for _ in range(3):
        reg.record(f"STRAT:{sig}:SYMBOLIC", ok=True)
    for _ in range(2):
        reg.record(f"STRAT:{sig}:DELTA", ok=False)
    winner = reg.decide(
        signature=sig,
        kind="STRAT",
        candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
        default="DELTA",
    )
    assert winner == "SYMBOLIC"


def test_decide_ties_break_on_samples_then_cost(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    sig = "repo/x"
    # TARGETED: 3 samples all ok (rate 1.0). DELTA: 2 samples all ok (rate 1.0).
    for _ in range(3):
        reg.record(f"STRAT:{sig}:TARGETED", ok=True)
    for _ in range(2):
        reg.record(f"STRAT:{sig}:DELTA", ok=True)
    winner = reg.decide(
        signature=sig,
        kind="STRAT",
        candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
        default="DELTA",
    )
    assert winner == "TARGETED"  # more samples wins the rate tie


def test_export_ops_source_tagged(tmp_path: Path) -> None:
    reg = learning.LearningRegistry(tmp_path / "reg.json")
    reg.record("RUN:repo:deep", ok=True)
    ops = reg.export_ops()
    assert ops
    assert ops[0]["op"] == "reg"
    assert ops[0]["key"].startswith("reg/")
    assert ops[0]["meta"]["source"].startswith("strix:")


def test_registry_resilient_to_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    path.write_text("{not json", encoding="utf-8")
    reg = learning.LearningRegistry(path)  # must not raise
    reg.record("RUN:repo:quick", ok=True)
    assert reg.rate("RUN:repo:quick") == (1.0, 1)


# ----------------------------------------------------------------------
# Binding (skipped without libswarmstate.so)
# ----------------------------------------------------------------------
@pytest.mark.skipif(not binding.kernel_available(), reason="libswarmstate.so unavailable")
def test_binding_state_and_sysinfo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    with binding.SwarmState(str(repo)) as st:
        status = st.status()
        assert isinstance(status, str)
        tag = st.resource_tag()
        assert tag.startswith("m")
        info = st.sysinfo()
        assert info["mem_total_kb"] > 0
        assert info["load1"] >= 0


@pytest.mark.skipif(not binding.kernel_available(), reason="libswarmstate.so unavailable")
def test_binding_grep_and_read_contained(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    with binding.SwarmState(str(repo)) as st:
        matches = st.grep("main")
        assert "main" in matches
        summary = st.read("a.c", strategy=binding.SS_CONTEXT_DELTA)
        assert "a.c" in summary
        # Out-of-root escape is refused by the kernel.
        res = st.execute([{"type": binding.SS_OP_READ, "path": "../etc/passwd"}])
        assert not res.ok


@pytest.mark.skipif(not binding.kernel_available(), reason="libswarmstate.so unavailable")
def test_binding_checkpoint_rollback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with binding.SwarmState(str(repo)) as st:
        st.write("x.txt", "one\n")
        ck = st.checkpoint()
        st.write("x.txt", "two\n")
        assert "two" in st.read_file("x.txt")
        st.rollback(ck)
        assert "one" in st.read_file("x.txt")


# ----------------------------------------------------------------------
# Agent tools
# ----------------------------------------------------------------------
def test_kernel_tools_unique_names() -> None:
    from strix.sskernel.tools import TOOLS

    names = [t.name for t in TOOLS]
    assert len(names) == len(set(names))
    assert "kernel_status" in names
    assert "kernel_read" in names
    assert "kernel_learning" in names


def test_tools_registrable_into_factory() -> None:
    from strix.agents.factory import register_agent_tools, registered_agent_tools

    before = {t.name for t in registered_agent_tools()}
    from strix.sskernel.tools import TOOLS

    register_agent_tools(*TOOLS)
    after = {t.name for t in registered_agent_tools()}
    assert before | {t.name for t in TOOLS} == after


@pytest.mark.skipif(not binding.kernel_available(), reason="libswarmstate.so unavailable")
def test_kernel_sysinfo_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    from strix.sskernel.tools import _kernel_sysinfo_impl

    out = _kernel_sysinfo_impl()
    assert out is not None
    assert "mem_total_kb" in out


# ----------------------------------------------------------------------
# Wiring
# ----------------------------------------------------------------------
def test_set_target_roots_maps_workspace_subdir(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    wire.set_target_roots([{"source_path": str(repo), "workspace_subdir": "repo"}])
    roots = wire.target_roots()
    assert roots["repo"] == str(repo.resolve())


def test_record_run_outcome_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIX_SS_LEARNING_DIR", str(tmp_path))
    reg = learning.default_registry()
    assert reg is not None
    wire.record_run_outcome(
        scan_id="s1",
        local_sources=[{"source_path": str(tmp_path), "workspace_subdir": "x"}],
        scan_mode="deep",
        model="deepseek-v4-flash",
        ok=True,
    )
    rate, samples = reg.rate("RUN:repo:deep")
    assert rate == 1.0
    assert samples == 1
    model_rate, _ = reg.rate("MODEL:repo:deepseek-v4-flash")
    assert model_rate == 1.0


def test_suggest_scan_mode_cold_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIX_SS_LEARNING_DIR", str(tmp_path))
    mode, evidence = wire.suggest_scan_mode("repo")
    assert mode == "deep"
    assert evidence == {}
