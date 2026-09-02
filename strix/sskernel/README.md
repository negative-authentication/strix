# strix/sskernel — SwarmState kernel + self-learning

Contained, audited, context-minimizing repo operations for Strix scan agents,
backed by the [SwarmState](https://github.com/swarmstate) C kernel
(`libswarmstate.so`), plus a self-learning registry that routes strategies,
tools, models, and scan modes by proven success rate on this machine.

## Layout

| module | purpose |
|---|---|
| `binding.py` | ctypes FFI to `libswarmstate.so` (port of `py/swarmstate.py`). Lazy, thread-safe, `KernelUnavailable` when the lib is missing. |
| `learning.py` | proven-rate registry (`~/.strix/learning/registry.json`, atomic writes). Keys: `STRAT:<sig>:<strategy>`, `TOOL:<sig>:<tool>`, `MODEL:<kind>:<model>`, `RUN:<kind>:<mode>`. |
| `tools.py` | 10 `@function_tool` agent tools (`kernel_status`, `kernel_grep`, `kernel_read`, `kernel_diff`, `kernel_symbol_summary`, `kernel_checkpoint`, `kernel_rollback`, `kernel_sysinfo`, `kernel_learning`, `kernel_feedback`). |
| `wire.py` | scan wiring: `install()`, `set_target_roots()`, `record_run_outcome()`, `suggest_scan_mode()`, `learning_summary()`. |

## How it works

* **Containment** — every kernel op resolves symlinks and rejects `..` /
  absolute escapes; the agent physically cannot read or write outside the
  target root(s) the runner registered.
* **Context containment** — `kernel_read` returns DELTA summaries (~200
  tokens) by default instead of whole files; `kernel_symbol_summary` returns
  per-symbol docs. Strategy is chosen by the registry once it has evidence.
* **Audit + undo** — every op is written to the kernel event log;
  `kernel_checkpoint` / `kernel_rollback` undo kernel-tracked writes.
* **Self-learning** — every tool call records outcome + latency + resource
  tag; run outcomes record scan-mode/model success per target kind.
  `suggest_scan_mode()` is advisory only — the user's `-m/--scan-mode` always
  wins. Routing switches only after ≥2 samples with rate > 0.5.

## Degradation

If `libswarmstate.so` is missing the kernel tools still register but return
clear JSON errors (`success: false`), and learning continues untagged. A scan
never hard-fails because the kernel is absent.

## Library search order

1. `STRIX_SS_KERNEL` env var
2. bundled `strix/sskernel/lib/libswarmstate.so` (`make ss-kernel-lib`)
3. the swarmstate repo build dir
4. `~/.local/lib`, `/usr/local/lib`

`STRIX_SS_EXPECT_KERNEL=1` turns a missing lib into a hard error (mirrors
upstream `SS_EXPECT_KERNEL`).

## Env knobs

| var | effect |
|---|---|
| `STRIX_SS_KERNEL` | explicit path to `libswarmstate.so` |
| `STRIX_SS_LEARNING=0` | disable the learning registry |
| `STRIX_SS_LEARNING_DIR` | registry location (default `~/.strix/learning/registry.json`) |
| `STRIX_SS_ROOTS` | colon-separated host roots (overrides runner `local_sources`) |
| `STRIX_SS_EXPECT_KERNEL=1` | hard-fail when the kernel lib is missing |

## Tests

```bash
uv run pytest tests/test_sskernel.py -q   # registry + binding + tools + wiring
```

Kernel-backed tests are skipped automatically when the lib is absent.

## Bundling the kernel

```bash
make ss-kernel-lib          # copies libswarmstate.so into strix/sskernel/lib/
make ss-test                # runs the sskernel test suite
```

`strix.spec` bundles the .so when present (guarded), so the PyInstaller build
ships it without requiring it.
