"""SwarmState kernel tools for Strix scan agents.

Each ``@function_tool`` wraps a contained, host-side operation on the target
repo(s) via the C kernel (``libswarmstate.so``). The kernel:

* **contains** every op to the target root (symlink-resolved, ``..`` /
  absolute paths rejected), so an agent cannot wander outside scope;
* **contains context** — reads return DELTA summaries by default (stats +
  head), not full files, so the LLM sees ~95% fewer tokens;
* **audits** every op into the kernel event log and supports
  checkpoint/rollback, so destructive work can be undone;
* **learns** — each tool call records ``TOOL:``/``STRAT:`` outcomes
  (ok/error, latency, resource tag) into the self-learning registry, and
  read strategies are chosen by proven rate once evidence accumulates.

Kernel tools are registered for every scan agent (root + children) via
``strix.sskernel.wire.install()``. If the kernel library is unavailable the
tools still register but return a clear error — a scan never hard-fails
because the kernel is missing.

Target roots come from ``wire.set_target_roots()`` (the runner feeds it the
host ``source_path`` of each local target); ``root`` arguments are
repo-relative names (``workspace_subdir``) or absolute host paths.

Each tool is split into a pure ``_impl`` function (unit-testable without the
SDK) and a thin ``@function_tool`` wrapper (SDK registration surface).
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from agents import function_tool

from strix.sskernel.binding import (
    SS_CONTEXT_DELTA,
    SS_CONTEXT_FULL,
    SS_CONTEXT_SYMBOLIC,
    SS_CONTEXT_TARGETED,
    KernelUnavailable,
    SwarmState,
)
from strix.sskernel.learning import default_registry


logger = logging.getLogger(__name__)

# Context containment: how the orchestrator (LLM) sees files.
_STRATEGY_ALIASES = {
    "delta": SS_CONTEXT_DELTA,
    "symbolic": SS_CONTEXT_SYMBOLIC,
    "targeted": SS_CONTEXT_TARGETED,
    "full": SS_CONTEXT_FULL,
    "auto": None,  # registry-decided
}
_STRATEGY_NAMES = {
    SS_CONTEXT_DELTA: "DELTA",
    SS_CONTEXT_SYMBOLIC: "SYMBOLIC",
    SS_CONTEXT_TARGETED: "TARGETED",
    SS_CONTEXT_FULL: "FULL",
}


def _roots() -> dict[str, str]:
    from strix.sskernel.wire import target_roots

    return target_roots()


def _root_for(root: str | None) -> tuple[str, str]:
    """Resolve a tool ``root`` argument (None = default/first) to
    (name, host_path)."""
    roots = _roots()
    if not roots:
        raise RuntimeError(
            "No target roots registered. Kernel tools need a local code target "
            "(STRIX_SS_ROOTS or the runner's local_sources)."
        )
    if root is None or root == "":
        name = next(iter(roots))
        return name, roots[name]
    if root in roots:
        return root, roots[root]
    resolved = str(Path(root).expanduser().resolve())
    for name, host in roots.items():
        if str(Path(host).resolve()) == resolved:
            return name, host
    # Allow an absolute path that isn't registered but exists: the kernel
    # itself refuses anything that escapes the root it is given, and the
    # caller explicitly asked for this path.
    if Path(resolved).is_dir():
        return resolved, resolved
    raise RuntimeError(f"Unknown kernel root {root!r}; known: {sorted(roots)}")


def _sig(root_name: str, op: str, path: str | None = None) -> str:
    """Learning signature: target root + op shape (path kind for reads)."""
    kind = "file" if path else "repo"
    return f"{root_name}/{op}:{kind}"


def _bounded(text: str, max_chars: int = 120_000) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"


def _result_json(**fields: Any) -> str:
    return json.dumps(fields, ensure_ascii=False, default=str)


def _tool_outcome(
    tool_name: str,
    signature: str,
    ok: bool,
    latency_us: int,
    strategy: str | None = None,
) -> None:
    reg = default_registry()
    if reg is None:
        return
    reg.record(f"TOOL:{signature}:{tool_name}", ok, latency_us=latency_us)
    if strategy is not None:
        reg.record(f"STRAT:{signature}:{strategy}", ok, latency_us=latency_us)


def _decide_strategy(signature: str) -> int:
    """Registry-driven context strategy (SwarmState §9.3), DELTA cold start."""
    reg = default_registry()
    if reg is None:
        return SS_CONTEXT_DELTA
    winner = reg.decide(
        signature=signature,
        kind="STRAT",
        candidates=["DELTA", "SYMBOLIC", "TARGETED", "FULL"],
        default="DELTA",
    )
    return _STRATEGY_ALIASES.get(winner.lower(), SS_CONTEXT_DELTA)


# ----------------------------------------------------------------------
# Impls — pure, unit-testable (thin @function_tool wrappers live below)
# ----------------------------------------------------------------------
def _kernel_status_impl(root: str | None = None) -> str:
    """Repository status through the SwarmState kernel: git status, state
    hash, and resource tag.

    Prefer this over running `git status` in the sandbox shell: it is
    contained to the target root and feeds the kernel's event log.

    Args:
        root: target root name (workspace_subdir) or host path; omit for the
            default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "STATUS")
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            status = st.status()
            result = _result_json(
                success=True,
                root=name,
                state_hash=st.state_hash,
                resource_tag=st.resource_tag(),
                git_status=status,
            )
            ok = True
            strategy = None
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        strategy = None
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_status", sig, ok, int((time.perf_counter() - t0) * 1e6), strategy)
    return result


def _kernel_grep_impl(
    pattern: str,
    path: str | None = None,
    max_results: int = 200,
    root: str | None = None,
) -> str:
    """Grep inside the target with the kernel's POSIX extended regex engine.

    Contained to the target root (no ``..`` escapes), capped at
    ``max_results`` matches. Use this instead of the sandbox shell for
    repo-wide searches on code targets: it is audited and ~10us/file.

    Args:
        pattern: POSIX extended regular expression.
        path: repo-relative file or directory to search; omit for the whole
            root.
        max_results: cap on matches (default 200).
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "GREP", path)
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            out = st.grep(pattern, target=path, max_results=max(1, min(max_results, 2000)))
            ok = True
            result = _result_json(success=True, root=name, matches=out)
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_grep", sig, ok, int((time.perf_counter() - t0) * 1e6))
    return result


def _kernel_read_impl(
    path: str,
    line_start: int = 0,
    line_end: int = 0,
    strategy: str = "auto",
    root: str | None = None,
) -> str:
    """Read a file through the kernel with context containment.

    By default (``strategy=auto``) returns a compact DELTA summary (file
    stats + first lines, ~200 tokens) instead of the whole file, and the
    strategy is chosen by proven success rate from the learning registry.
    Use ``strategy=full`` only when you truly need the entire file; the
    registry will learn which strategy actually wins for this task shape.

    Args:
        path: repo-relative file path inside the target root.
        line_start: 1-based inclusive start line (0 = line 1).
        line_end: 1-based inclusive end line (0 = end of file).
        strategy: 'auto' (registry-decided), 'delta', 'symbolic', 'targeted',
            or 'full'.
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "READ", path)
    t0 = time.perf_counter()
    strat_key = strategy.lower() if isinstance(strategy, str) else "auto"
    if strat_key == "auto":
        chosen = _decide_strategy(sig)
    else:
        chosen = _STRATEGY_ALIASES.get(strat_key)
        if chosen is None:
            return _result_json(
                success=False,
                error=f"unknown strategy {strategy!r}; use auto/delta/symbolic/targeted/full",
            )
    chosen_name = _STRATEGY_NAMES.get(chosen, "?")
    try:
        with SwarmState(host) as st:
            out = st.read(path, line_start=line_start, line_end=line_end, strategy=chosen)
            ok = True
            result = _result_json(
                success=True,
                root=name,
                strategy=chosen_name,
                content=out,
                hint=(
                    "This is a contained summary, not the whole file. If you need "
                    "more, read specific line ranges or use strategy=full."
                    if chosen == SS_CONTEXT_DELTA
                    else None
                ),
            )
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, strategy=chosen_name, error=str(exc))
    _tool_outcome("kernel_read", sig, ok, int((time.perf_counter() - t0) * 1e6), chosen_name)
    return result


def _kernel_diff_impl(path: str | None = None, root: str | None = None) -> str:
    """git diff through the kernel — whole root or one repo-relative path.

    Use this instead of the sandbox shell for understanding what changed in
    a code target: it is audited and contained.

    Args:
        path: repo-relative path to limit the diff to; omit for the whole
            root.
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "DIFF", path)
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            out = st.diff(path)
            ok = True
            result = _result_json(success=True, root=name, diff=_bounded(out))
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_diff", sig, ok, int((time.perf_counter() - t0) * 1e6))
    return result


def _kernel_symbol_summary_impl(
    path: str | None = None,
    pattern: str | None = None,
    root: str | None = None,
) -> str:
    """Symbol summaries for a file or the whole repo (documentation layer).

    Returns compact per-symbol summaries — functions/structs/enums with
    signatures, line ranges, in-file call edges — instead of raw content
    (~200-800 bytes vs the whole file). Requires a tree-sitter build of the
    kernel. Prefer this over reading whole files to understand a codebase.

    Args:
        path: repo-relative file; omit for the whole repo.
        pattern: name substring to filter symbols by.
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "SYMBOL_SUMMARY", path)
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            out = st.symbol_summary(path=path, pattern=pattern)
            ok = True
            result = _result_json(success=True, root=name, symbols=_bounded(out))
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_symbol_summary", sig, ok, int((time.perf_counter() - t0) * 1e6))
    return result


def _kernel_checkpoint_impl(root: str | None = None) -> str:
    """Snapshot the target's kernel state; roll back with kernel_rollback.

    The kernel event log + checkpoint let you undo a batch of writes. Take
    a checkpoint before any destructive change to a code target (edits,
    config rewrites). Returns a checkpoint id.

    Args:
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "CHECKPOINT")
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            ck = st.checkpoint()
            ok = True
            result = _result_json(success=True, root=name, checkpoint_id=ck)
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_checkpoint", sig, ok, int((time.perf_counter() - t0) * 1e6))
    return result


def _kernel_rollback_impl(checkpoint_id: int, root: str | None = None) -> str:
    """Undo all kernel-tracked writes since a kernel_checkpoint id.

    Only rolls back changes the kernel made (WRITE ops it executed); it
    cannot undo out-of-band edits.

    Args:
        checkpoint_id: checkpoint id from kernel_checkpoint.
        root: target root name or host path; omit for the default target.
    """
    name, host = _root_for(root)
    sig = _sig(name, "ROLLBACK")
    t0 = time.perf_counter()
    try:
        with SwarmState(host) as st:
            st.rollback(checkpoint_id)
            ok = True
            result = _result_json(
                success=True,
                root=name,
                message=f"rolled back to checkpoint {checkpoint_id}",
            )
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, root=name, error=str(exc))
    _tool_outcome("kernel_rollback", sig, ok, int((time.perf_counter() - t0) * 1e6))
    return result


def _kernel_sysinfo_impl() -> str:
    """Machine resource snapshot from the kernel: memory, load average,
    disk, battery, uptime, plus the bucketed resource tag (m#:d#:b#).

    Use when deciding whether heavy scans are safe (e.g. before launching
    resource-intensive tools on this host).
    """
    t0 = time.perf_counter()
    try:
        with SwarmState(Path.cwd()) as st:
            info = st.sysinfo()
            tag = st.resource_tag()
            ok = True
            result = _result_json(success=True, resource_tag=tag, **info)
    except (KernelUnavailable, RuntimeError, ValueError, OSError) as exc:
        ok = False
        result = _result_json(success=False, error=str(exc))
    reg = default_registry()
    if reg is not None:
        reg.record(
            "TOOL:host/sysinfo:kernel_sysinfo",
            ok,
            latency_us=int((time.perf_counter() - t0) * 1e6),
        )
    return result


def _kernel_learning_impl(signature: str | None = None) -> str:
    """Query the self-learning registry: which tools/strategies/models have
    proven success rates for a task signature on this machine.

    The registry learns from every scan: outcomes (ok/error), latency, and
    resource conditions accumulate per key. Use this to pick the approach
    the registry has proven rather than guessing. Example signatures:
    ``repo/code-explore``, ``api/auth-testing``. Omit for a full summary.

    Args:
        signature: optional task signature to focus on.
    """
    reg = default_registry()
    if reg is None:
        return _result_json(success=False, error="learning is disabled (STRIX_SS_LEARNING=0)")
    try:
        if signature:
            keys = [
                k
                for k in reg
                if f":{signature}:" in k or k.endswith(f":{signature}") or signature in k
            ]
            body = "\n".join(f"{k}: {reg.stats(k)}" for k in keys) or "(no records)"
        else:
            body = reg.summary()
        return _result_json(success=True, registry=body)
    except Exception as exc:  # noqa: BLE001 - registry query must never crash the agent
        return _result_json(success=False, error=str(exc))


def _kernel_feedback_impl(signature: str, ok: bool, note: str | None = None) -> str:
    """Give explicit semantic feedback to the learning registry.

    When a strategy/tool worked or failed for a task shape, record it so
    future scans route differently. The registry only routes after ≥2
    samples with rate > 0.5 — a single call never flips a decision, it just
    accumulates evidence.

    Args:
        signature: task signature, e.g. 'repo/code-explore'.
        ok: whether the approach succeeded semantically.
        note: optional human note (stored in the log, not the registry).
    """
    reg = default_registry()
    if reg is None:
        return _result_json(success=False, error="learning is disabled (STRIX_SS_LEARNING=0)")
    try:
        reg.record(f"RUN:{signature}:feedback", bool(ok), semantic=True)
        if note:
            logger.info("kernel_feedback %s ok=%s note=%s", signature, ok, note)
        return _result_json(success=True, recorded=True, signature=signature, ok=bool(ok))
    except Exception as exc:  # noqa: BLE001
        return _result_json(success=False, error=str(exc))


# ----------------------------------------------------------------------
# SDK tool surface (thin wrappers over the impls)
# ----------------------------------------------------------------------
@function_tool(timeout=30)
async def kernel_status(root: str | None = None) -> str:
    return _kernel_status_impl(root)


@function_tool(timeout=30)
async def kernel_grep(
    pattern: str,
    path: str | None = None,
    max_results: int = 200,
    root: str | None = None,
) -> str:
    return _kernel_grep_impl(pattern, path, max_results, root)


@function_tool(timeout=30)
async def kernel_read(
    path: str,
    line_start: int = 0,
    line_end: int = 0,
    strategy: str = "auto",
    root: str | None = None,
) -> str:
    return _kernel_read_impl(path, line_start, line_end, strategy, root)


@function_tool(timeout=30)
async def kernel_diff(path: str | None = None, root: str | None = None) -> str:
    return _kernel_diff_impl(path, root)


@function_tool(timeout=30)
async def kernel_symbol_summary(
    path: str | None = None,
    pattern: str | None = None,
    root: str | None = None,
) -> str:
    return _kernel_symbol_summary_impl(path, pattern, root)


@function_tool(timeout=30)
async def kernel_checkpoint(root: str | None = None) -> str:
    return _kernel_checkpoint_impl(root)


@function_tool(timeout=30)
async def kernel_rollback(checkpoint_id: int, root: str | None = None) -> str:
    return _kernel_rollback_impl(checkpoint_id, root)


@function_tool(timeout=15)
async def kernel_sysinfo() -> str:
    return _kernel_sysinfo_impl()


@function_tool(timeout=15)
async def kernel_learning(signature: str | None = None) -> str:
    return _kernel_learning_impl(signature)


@function_tool(timeout=15)
async def kernel_feedback(signature: str, ok: bool, note: str | None = None) -> str:
    return _kernel_feedback_impl(signature, ok, note)


TOOLS = (
    kernel_status,
    kernel_grep,
    kernel_read,
    kernel_diff,
    kernel_symbol_summary,
    kernel_checkpoint,
    kernel_rollback,
    kernel_sysinfo,
    kernel_learning,
    kernel_feedback,
)
