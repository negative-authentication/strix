"""SwarmState integration for Strix.

The SwarmState C kernel (``libswarmstate.so``) and its self-learning loop,
ported into Strix:

* **C kernel** — contained, audited, context-minimizing repo ops
  (``binding.py``): READ/WRITE/GREP/DIFF/STATUS/EXECUTE (whitelisted)/
  AST/SYMBOL_SUMMARY with DELTA/SYMBOLIC/TARGETED/FULL context containment,
  event log + checkpoint/rollback, machine resource snapshot
  (``kernel_sysinfo``), and a performance registry.
* **Self-learning** (``learning.py``) — SwarmState's §9.3 proven-rate router
  adapted to Strix's domain: per-signature ``STRAT:``/``TOOL:``/``MODEL:``/
  ``RUN:`` keys accumulate ok/error + latency + resource tags, and routing
  decisions (read strategy, scan mode, model hints) switch from heuristics
  to proven rates once ≥2 samples with rate > 0.5 exist. Source-tagged,
  mesh-ready op export so a Strix fleet can fold peers' learning later.
* **Agent tools** (``tools.py``) — ``kernel_*`` tools registered on every
  scan agent: contained status/grep/read/diff/symbol-summary, checkpoint/
  rollback, sysinfo, and learning queries/feedback.
* **Wiring** (``wire.py``) — runner hooks: target-root registration,
  run-level outcome feedback, advisory scan-mode suggestion.
"""

from __future__ import annotations


__version__ = "0.1.0"
