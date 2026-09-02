"""Self-learning registry for Strix (ported from SwarmState's §9.3 router).

SwarmState's core learning loop: the kernel registry records *which strategy
actually won* per plan signature, semantic feedback accumulates per key, and a
proven-rate router replaces heuristics once a key has enough samples. Strix
adapts that loop to its own domain without copying the kernel's internals:

* **Keys** — ``STRAT:<sig>:<strategy>`` (which context strategy won for a
  task shape), ``TOOL:<sig>:<tool>`` (which tool won), ``MODEL:<sig>:<model>``
  (which LLM won), ``RUN:<target-kind>:<scan-mode>`` (which scan mode won for
  a target kind).
* **Signatures** — task shapes like ``repo/code-explore`` or
  ``api/auth-testing``; the run-level caller supplies them (see ``wire.py``).
* **Proven-rate routing** — a candidate wins once it has ≥2 samples and a
  rate > 0.5; ties break on samples, then cost order. Cold start falls back
  to the caller's default — never to the most expensive option.
* **Resource context** — every record carries the kernel's bucketed resource
  tag (``m#:d#:b#``), so outcomes are tied to the machine conditions they ran
  under, exactly like SwarmState's Phase 3.5.
* **Source tagging + mesh-ready ops** — records are source-tagged
  (``strix:<run-id>``) and ``export_ops()`` emits the same JSON op lines
  SwarmState nodes exchange over the mesh, so a Strix fleet can fold each
  other's learning later without a format change.

Persistence is a JSON sidecar at ``~/.strix/learning/registry.json``
(``STRIX_SS_LEARNING_DIR`` to override, ``STRIX_SS_LEARNING=0`` to disable).
Writes are atomic (temp file + rename) and lock-guarded; the registry is
cheap and synchronous — tool-call overhead stays in the microseconds.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)

__all__ = [
    "LearningRegistry",
    "decide",
    "default_registry",
    "disabled",
    "resource_tag",
    "strategy_cost_order",
]

_STRATEGY_COST_ORDER = ("DELTA", "SYMBOLIC", "TARGETED", "FULL")
MIN_SAMPLES_TO_ROUTE = 2
MIN_RATE_TO_WIN = 0.5


def _now_ms() -> int:
    return int(time.time() * 1000)


def strategy_cost_order(strategy: str) -> int:
    """Cheapest strategy ranks 0; unknown strategies rank after all known."""
    try:
        return _STRATEGY_COST_ORDER.index(strategy)
    except ValueError:
        return len(_STRATEGY_COST_ORDER)


def default_registry_dir() -> Path:
    override = os.environ.get("STRIX_SS_LEARNING_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".strix" / "learning"


def disabled() -> bool:
    return os.environ.get("STRIX_SS_LEARNING", "1").strip() in {"0", "false", "no", "off"}


def resource_tag() -> str:
    """Bucketed resource tag from the kernel (m#:d#:b#); 'm?:d?:b?' when
    the kernel is unavailable (registry still works — just untagged)."""
    from strix.sskernel.binding import kernel_available

    if not kernel_available():
        return "m?:d?:b?"
    try:
        from strix.sskernel.binding import SwarmState

        with SwarmState(Path.cwd()) as st:
            return st.resource_tag()
    except Exception:  # noqa: BLE001 - tagging must never break learning
        return "m?:d?:b?"


class LearningRegistry:
    """Persistent, thread-safe, proven-rate learning sidecar."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else default_registry_dir() / "registry.json"
        self.source_id = f"strix:{uuid.uuid4().hex[:8]}"
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._load()

    # -- persistence ----------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("Learning registry %s unreadable; starting empty", self.path)
            return
        if isinstance(data, dict):
            self._records = {
                str(k): v
                for k, v in data.items()
                if isinstance(v, dict) and isinstance(k, str)
            }

    def _persist(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(self._records, ensure_ascii=False, sort_keys=True, indent=1)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".reg-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                Path(tmp).replace(self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    Path(tmp).unlink()
                raise
        except OSError:
            logger.exception("Failed to persist learning registry to %s", self.path)

    # -- recording ------------------------------------------------------
    def record(
        self,
        key: str,
        ok: bool,
        *,
        latency_us: int | None = None,
        tag: str | None = None,
        semantic: bool = True,
        persist: bool = True,
    ) -> None:
        """Record one outcome for ``key``. Mechanical results (tool ran
        without error) count toward latency/samples; ``semantic=True`` also
        counts toward the semantic feedback sample that drives routing."""
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                rec = {
                    "ok": 0,
                    "samples": 0,
                    "fb_samples": 0,
                    "latency_us_sum": 0,
                    "min_us": 0,
                    "max_us": 0,
                    "last_ts_ms": _now_ms(),
                    "source": self.source_id,
                    "tag": tag or resource_tag(),
                }
                self._records[key] = rec
            if ok:
                rec["ok"] += 1
            rec["samples"] += 1
            if semantic:
                rec["fb_samples"] += 1
            if latency_us is not None:
                rec["latency_us_sum"] += int(latency_us)
                rec["min_us"] = (
                    int(latency_us)
                    if not rec["min_us"]
                    else min(rec["min_us"], int(latency_us))
                )
                rec["max_us"] = max(rec["max_us"], int(latency_us))
            rec["last_ts_ms"] = _now_ms()
            if persist:
                self._persist()

    # -- queries --------------------------------------------------------
    def rate(self, key: str) -> tuple[float, int] | None:
        """Semantic success rate + sample count for a key, or None if unseen."""
        with self._lock:
            rec = self._records.get(key)
            if rec is None or not rec.get("fb_samples"):
                return None
            samples = int(rec["fb_samples"])
            return (float(rec["ok"]) / float(rec["samples"]) if rec["samples"] else 0.0, samples)

    def stats(self, key: str) -> dict[str, Any]:
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                return {"seen": False, "samples": 0, "fb_samples": 0, "rate": None}
            samples = int(rec["samples"])
            return {
                "seen": True,
                "samples": samples,
                "fb_samples": int(rec["fb_samples"]),
                "ok": int(rec["ok"]),
                "rate": (float(rec["ok"]) / samples) if samples else 0.0,
                "avg_us": (int(rec["latency_us_sum"]) // samples) if samples else 0,
                "min_us": int(rec["min_us"]),
                "max_us": int(rec["max_us"]),
                "last_ts_ms": int(rec["last_ts_ms"]),
                "source": rec.get("source", "?"),
                "tag": rec.get("tag", "?"),
            }

    def decide(
        self,
        *,
        signature: str,
        kind: str,
        candidates: list[str],
        default: str,
    ) -> str:
        """Proven-rate routing over ``candidates`` for one signature.

        Mirrors SwarmState §9.3: a candidate wins once it has ≥2 semantic
        samples with rate > 0.5; ties break on samples, then caller order
        (treat the list as cheapest-first). Returns ``default`` on cold
        start — routing must never invent an expensive winner.
        """
        with self._lock:
            scored: list[tuple[float, int, int, str]] = []
            for cost, cand in enumerate(candidates):
                rate_info = self.rate(f"{kind}:{signature}:{cand}")
                if rate_info is None:
                    continue
                rate, samples = rate_info
                if samples < MIN_SAMPLES_TO_ROUTE or rate <= MIN_RATE_TO_WIN:
                    continue
                scored.append((rate, samples, -cost, cand))
        if not scored:
            return default
        scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        return scored[0][3]

    def summary(self, prefix: str | None = None, limit: int = 40) -> str:
        """Compact human-readable view of the registry (for logs/report)."""
        with self._lock:
            items = sorted(self._records.items(), key=lambda kv: kv[1]["last_ts_ms"], reverse=True)
        lines: list[str] = []
        for key, rec in items:
            if prefix and not key.startswith(prefix):
                continue
            samples = int(rec["samples"])
            rate = (float(rec["ok"]) / samples) if samples else 0.0
            avg_us = (int(rec.get("latency_us_sum", 0)) // samples) if samples else 0
            lines.append(
                f"{key}: rate={rate:.2f} n={samples} "
                f"fb={rec['fb_samples']} avg={avg_us}us "
                f"tag={rec.get('tag', '?')}"
            )
            if len(lines) >= limit:
                lines.append(f"... ({len(items) - limit} more)")
                break
        return "\n".join(lines) if lines else "(empty)"

    def export_ops(self) -> list[dict[str, Any]]:
        """Mesh-ready op lines in SwarmState's exchange format — a Strix
        fleet can fold peers' learning through the same bridge the
        SwarmState nodes use (``reg/KEY<TAB>value`` JSON lines, source-
        tagged). Not wired to a mesh transport yet."""
        with self._lock:
            items = list(self._records.items())
        return [
            {
                "op": "reg",
                "key": f"reg/{key}",
                "value": 1 if rec.get("ok") else 0,
                "meta": {
                    "source": rec.get("source", "?"),
                    "tag": rec.get("tag", "?"),
                    "samples": rec.get("samples", 0),
                    "ts_ms": rec.get("last_ts_ms", 0),
                },
            }
            for key, rec in items
        ]

    def keys(self) -> list[str]:
        with self._lock:
            return sorted(self._records)

    def __iter__(self):
        with self._lock:
            yield from sorted(self._records)


_registry: LearningRegistry | None = None
_registry_lock = threading.Lock()


def default_registry() -> LearningRegistry | None:
    """Process-wide registry (None when learning is disabled)."""
    global _registry  # noqa: PLW0603
    if disabled():
        return None
    if _registry is not None:
        return _registry
    with _registry_lock:
        if _registry is None:
            _registry = LearningRegistry()
        return _registry


def decide(
    *,
    signature: str,
    kind: str = "STRAT",
    candidates: list[str],
    default: str,
) -> str:
    """Convenience: route via the default registry (default on cold start)."""
    reg = default_registry()
    if reg is None:
        return default
    return reg.decide(signature=signature, kind=kind, candidates=candidates, default=default)
