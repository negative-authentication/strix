"""Wiring: kernel tools + self-learning into Strix scans.

Called from ``strix.core.runner.run_strix_scan`` (and safe to call from any
entry point — every install is idempotent):

1. ``install()`` — registers the kernel tools for every scan agent (root +
   children) via ``strix.agents.factory.register_agent_tools`` and primes the
   learning registry.
2. ``set_target_roots(local_sources)`` — maps each local target's host
   ``source_path`` so kernel tools operate on the real repo (the sandbox
   mounts the same dir read-write at ``/workspace/<subdir>``).
3. ``record_run_outcome(...)`` — run-level learning: which scan mode /
   model actually produced a completed scan for which target kind. Future
   runs consult ``suggest_scan_mode()`` (advisory only — user-chosen modes
   are never overridden).
4. ``learning_summary()`` — compact registry view for logs/report.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from pathlib import Path
from typing import Any

from strix.agents.factory import register_agent_tools
from strix.sskernel import binding
from strix.sskernel.learning import default_registry, disabled, resource_tag
from strix.sskernel.tools import TOOLS


logger = logging.getLogger(__name__)

__all__ = [
    "install",
    "learning_summary",
    "record_run_outcome",
    "set_target_roots",
    "suggest_scan_mode",
    "target_roots",
]

_installed = False
_install_lock = threading.Lock()

_roots_lock = threading.Lock()
_roots: dict[str, str] = {}  # workspace_subdir/name -> host path


def target_roots() -> dict[str, str]:
    """Registered target roots: name -> host path (registration order)."""
    with _roots_lock:
        return dict(_roots)


def set_target_roots(local_sources: list[dict[str, Any]] | None) -> None:
    """Register host paths for kernel ops from the runner's local sources.

    Entries carry ``source_path`` (host) and ``workspace_subdir`` (name
    inside the sandbox). Names map 1:1 so agents can address a root either
    way. An explicit ``STRIX_SS_ROOTS`` env (colon-separated host paths)
    overrides discovery for standalone/CLI use.
    """
    global _roots  # noqa: PLW0603
    env_roots = [p for p in os.environ.get("STRIX_SS_ROOTS", "").split(":") if p]
    with _roots_lock:
        if env_roots:
            _roots = {Path(p).name: str(Path(p).expanduser().resolve()) for p in env_roots}
            logger.info("Kernel target roots from STRIX_SS_ROOTS: %s", sorted(_roots))
            return
        discovered: dict[str, str] = {}
        for src in local_sources or []:
            host = src.get("source_path") or ""
            name = src.get("workspace_subdir") or Path(host).name
            if not host:
                continue
            resolved = str(Path(host).expanduser().resolve())
            if resolved in discovered.values():
                continue
            discovered[str(name)] = resolved
        _roots = discovered
        if _roots:
            logger.info("Kernel target roots registered: %s", sorted(_roots))


def install() -> None:
    """Register kernel tools + prime the learning registry (idempotent)."""
    global _installed  # noqa: PLW0603
    if _installed:
        return
    with _install_lock:
        if _installed:
            return
        register_agent_tools(*TOOLS)
        if binding.kernel_available():
            logger.info(
                "SwarmState kernel available (%s); kernel tools enabled",
                binding.kernel_version(),
            )
        else:
            logger.warning(
                "SwarmState kernel not found — kernel tools will return errors. %s",
                binding._unavailable_message(),
            )
        if not disabled():
            reg = default_registry()
            if reg is not None:
                logger.info(
                    "Self-learning enabled: registry at %s (source %s)",
                    reg.path,
                    reg.source_id,
                )
        _installed = True


def _target_kind(local_sources: list[dict[str, Any]] | None, targets: Any = None) -> str:
    """Coarse target kind for learning signatures: repo, api, url, host..."""
    if local_sources:
        return "repo"
    # Fall back to whatever the scan config says about target types.
    kind = "unknown"
    with contextlib.suppress(Exception):  # best-effort kind sniffing
        if targets is not None:
            kinds = {
                t.get("kind") or t.get("type")
                for t in targets
                if isinstance(t, dict) and (t.get("kind") or t.get("type"))
            }
            kinds.discard(None)
            if kinds:
                kind = sorted(kinds)[0]
    return kind or "unknown"


def record_run_outcome(
    *,
    scan_id: str,
    local_sources: list[dict[str, Any]] | None,
    targets: Any = None,
    scan_mode: str,
    model: str | None,
    ok: bool,
    note: str | None = None,
) -> None:
    """Run-level semantic feedback into the learning registry.

    ``RUN:<target-kind>:<scan-mode>`` and ``MODEL:<target-kind>:<model>``
    accumulate per scan; after ≥2 samples the router can suggest better
    modes/models for the same target kind.
    """
    reg = default_registry()
    if reg is None:
        return
    kind = _target_kind(local_sources, targets)
    tag = resource_tag()
    reg.record(f"RUN:{kind}:{scan_mode}", bool(ok), tag=tag, semantic=True)
    if model:
        reg.record(f"MODEL:{kind}:{model}", bool(ok), tag=tag, semantic=True)
    logger.info(
        "Learning: run %s (%s/%s, model=%s) recorded ok=%s",
        scan_id,
        kind,
        scan_mode,
        model,
        ok,
    )
    if note:
        logger.info("Learning note for %s: %s", scan_id, note)


def suggest_scan_mode(target_kind: str, fallback: str = "deep") -> tuple[str, dict[str, Any]]:
    """Advisory scan-mode suggestion from proven rates (never overrides an
    explicit user choice — callers decide). Returns (mode, evidence)."""
    reg = default_registry()
    if reg is None:
        return fallback, {}
    candidates = ["quick", "standard", "deep"]
    winner = reg.decide(
        signature=target_kind,
        kind="RUN",
        candidates=candidates,
        default=fallback,
    )
    evidence = {}
    for mode in candidates:
        st = reg.stats(f"RUN:{target_kind}:{mode}")
        if st["seen"]:
            evidence[mode] = {"rate": st["rate"], "samples": st["fb_samples"]}
    return winner, evidence


def learning_summary(prefix: str | None = None) -> str:
    reg = default_registry()
    if reg is None:
        return "(self-learning disabled)"
    return reg.summary(prefix=prefix)
