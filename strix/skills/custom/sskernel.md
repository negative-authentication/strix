---
name: sskernel
description: SwarmState kernel tools — contained, audited, context-minimizing repo operations with checkpoint/rollback and self-learning routing
---

# SwarmState Kernel Playbook

Use this skill when the scan involves a **code/repo target** (whitebox
scanning) and you need to inspect source, search for patterns, understand
changes, or make contained edits — without burning context tokens on whole
files.

The `kernel_*` tools are the SwarmState C kernel (libswarmstate.so) bound
into Strix. They are **contained** to the target root (no path escapes),
**audited** (every op lands in the kernel event log), and **context-
minimizing** (reads return DELTA summaries, not whole files — ~95% fewer
tokens than a naive file read).

## Fast Start

```text
1. kernel_status            — what's in scope, state hash, resource tag
2. kernel_symbol_summary    — map the codebase (functions/structs with signatures)
3. kernel_grep <pattern>    — hunt for dangerous sinks/patterns (POSIX ERE)
4. kernel_read <path>       — contained read; ask for line ranges, not whole files
5. kernel_checkpoint        — BEFORE any destructive change
6. kernel_rollback <id>     — undo kernel-tracked writes
```

## When to use which tool

| Goal | Tool |
|---|---|
| Scope + repo state | `kernel_status` |
| Find a pattern (sink, credential, TODO) | `kernel_grep` |
| Understand one file cheaply | `kernel_read` (strategy=auto → DELTA) |
| Map the whole codebase | `kernel_symbol_summary` (tree-sitter) |
| What changed | `kernel_diff` |
| Undo a bad edit | `kernel_checkpoint` → `kernel_rollback` |
| Is this host safe for heavy scans? | `kernel_sysinfo` (mem/load/battery tag) |
| What has worked before on this machine? | `kernel_learning` |
| Teach the registry | `kernel_feedback` |

## Context containment rules

- **Never ask for `strategy=full` by default.** DELTA (stats + head) is
  enough for most triage; the registry learns which strategy actually wins
  per task shape. Use line ranges (`line_start`/`line_end`) to zoom.
- `kernel_symbol_summary` beats reading files for codebase understanding —
  signatures + line ranges + in-file call edges in ~200-800 bytes.
- The kernel executes **no shell** — commands you might run in the sandbox
  shell (`git status`, `grep -r`) have kernel equivalents that are audited
  and path-safe.

## Self-learning loop

Every `kernel_*` call records an outcome (ok/error, latency, resource tag)
into `~/.strix/learning/registry.json`. After ≥2 samples with rate > 0.5
for a signature, routing switches from heuristics to proven rates:

- read strategy (DELTA/SYMBOLIC/TARGETED/FULL) per task shape
- scan mode per target kind (advisory)
- model hints per target kind

**Feedback discipline**: call `kernel_feedback` (or let the runner record
run outcomes) when an approach clearly worked or failed — the registry
only routes on evidence, never on a single call.

## Boundaries

- Kernel tools operate on the **host-side target root**, not inside the
  sandbox container. For in-container tooling (nuclei, sqlmap, ffuf...)
  keep using the sandbox shell.
- Remote targets (URLs/APIs without a local repo) have no kernel root —
  kernel repo tools return a clear error; `kernel_sysinfo` and
  `kernel_learning` still work.
- If the kernel library is missing the tools return errors explaining how
  to build/point it (`make ss-kernel-lib` or `STRIX_SS_KERNEL`).
