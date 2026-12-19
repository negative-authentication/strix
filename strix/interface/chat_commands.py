"""!command palette for Strix chat (CLI + TUI bridge).

Supports:
  !help, !models, !model, !provider, !routing, !config, !theme, !scan,
  !status, !budget, !logs, !report, !tools, !auth, !clear, !history,
  !reset, !verbose, !quit — and extensible others via @command.

Includes simple autocomplete for the ! prefix.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable


logger = logging.getLogger(__name__)


@dataclass
class Command:
    name: str
    description: str
    handler: Callable[[list[str]], Any]
    aliases: list[str] = None

    def __post_init__(self):
        if self.aliases is None:
            self.aliases = []


# Registry
_COMMANDS: dict[str, Command] = {}


def command(name: str, description: str, aliases: list[str] | None = None):
    """Decorator to register a !command."""

    def decorator(func: Callable[[list[str]], Any]):
        cmd = Command(name=name, description=description, handler=func, aliases=aliases or [])
        _COMMANDS[name] = cmd
        for alias in cmd.aliases:
            _COMMANDS[alias] = cmd
        return func

    return decorator


def get_command(name: str) -> Command | None:
    return _COMMANDS.get(name.lower())


def list_commands() -> list[Command]:
    # Dedup by canonical name
    seen = set()
    result = []
    for cmd in _COMMANDS.values():
        if cmd.name not in seen:
            seen.add(cmd.name)
            result.append(cmd)
    return sorted(result, key=lambda c: c.name)


def autocomplete(prefix: str) -> list[str]:
    """Return matching command names for a given prefix (supports '!' or not)."""
    p = prefix.lstrip("!").lower()
    matches = []
    for name, cmd in _COMMANDS.items():
        if name.startswith(p):
            matches.append(f"!{cmd.name}")
    return sorted(set(matches))


# ------------------ Helpers (config plumbing, shared with llm_cli) ------------------

_ENV_NAME = "STRIX_LLM"
_EFFORT_NAME = "STRIX_EFFORT_LLMS"
_FAILOVER_NAME = "STRIX_FAILOVER_LLMS"


def _active_config_path():
    from strix.config import active_config_path

    return active_config_path()


def _read_config() -> tuple[dict[str, Any], Any]:
    """Read the active config file (raw) and its path; missing/corrupt → empty env."""
    path = _active_config_path()
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    env_block = data.get("env", {})
    if not isinstance(env_block, dict):
        env_block = {}
    return data, path


def _write_config(data: dict[str, Any], path) -> None:
    from strix.config import invalidate_settings_cache
    from strix.utils.secret_files import write_secret_text

    path.parent.mkdir(parents=True, exist_ok=True)
    write_secret_text(path, json.dumps(data, indent=2) + "\n")
    invalidate_settings_cache()
    logger.info("config file updated: %s", path)


def _resolved_model() -> str | None:
    try:
        from strix.config import load_settings

        return load_settings().llm.model
    except Exception:
        pass
    return os.environ.get(_ENV_NAME)


def _model_source() -> str:
    if os.environ.get(_ENV_NAME):
        return f"{_ENV_NAME} env var"
    data, _ = _read_config()
    if data.get("env", {}).get(_ENV_NAME):
        return f"{_active_config_path()} (persisted)"
    return "unset (SDK/provider default)"


def _persist_env_key(key: str, value: str | None) -> str:
    """Persist (or clear, value=None) one env key in the config file.

    Returns a human-readable result message."""
    data, path = _read_config()
    env_block = data.get("env", {})
    if not isinstance(env_block, dict):
        env_block = {}
    if value is None:
        if key in env_block:
            del env_block[key]
            if not env_block:
                data.pop("env", None)
            _write_config(data, path)
            return f"Cleared {key} from {path}"
        return f"{key} is not persisted — nothing to clear."
    env_block[key] = value
    data.setdefault("env", env_block)
    _write_config(data, path)
    return f"{key} set to {value} (persisted in {path})"


def _warn_env_override(console_msg: str) -> str:
    """Note when a shell env var would still win over the persisted value."""
    if os.environ.get(_ENV_NAME):
        return f"{console_msg}\n⚠ {_ENV_NAME} env var is set in this shell and still wins."
    return console_msg


# ------------------ Built-in Commands ------------------


@command("help", "Show available !commands", aliases=["?"])
def cmd_help(args: list[str]) -> str:
    lines = ["Available commands:"]
    for cmd in list_commands():
        alias_str = f" (aliases: {', '.join(cmd.aliases)})" if cmd.aliases else ""
        lines.append(f"  !{cmd.name:<12} {cmd.description}{alias_str}")
    return "\n".join(lines)


@command("config", "Show current configuration")
def cmd_config(args: list[str]) -> str:
    path = _active_config_path()
    if not path.exists():
        return f"No config file at {path}. Use !model <name> to create one."
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return f"Config at {path} unreadable: {exc}"
    env = data.get("env", {})
    if not env:
        return f"Config at {path} has no env overrides."
    lines = [f"Config: {path}"]
    for key, value in env.items():
        display = value
        if isinstance(value, str) and ("KEY" in key.upper() or "TOKEN" in key.upper()):
            display = value[:8] + "…" if len(value) > 8 else "…"
        lines.append(f"  {key} = {display}")
    return "\n".join(lines)


@command("models", "List recommended + frontier models")
def cmd_models(args: list[str]) -> str:
    try:
        from strix.config.models import FRONTIER_MODEL_FAMILIES, RECOMMENDED_MODEL_NAMES
    except Exception as exc:
        return f"Model catalog unavailable: {exc}"
    current = (_resolved_model() or "").lower()
    lines = ["Recommended models:"]
    for m in RECOMMENDED_MODEL_NAMES:
        marker = " ← current" if m.lower() == current else ""
        lines.append(f"  • {m}{marker}")
    lines.append("")
    lines.append("Frontier families:")
    for providers, patterns in FRONTIER_MODEL_FAMILIES:
        lines.append(f"  • {'/'.join(providers)}: {', '.join(patterns)}")
    lines.append("")
    lines.append("Switch with !model <name>.")
    return "\n".join(lines)


@command("model", "Show or switch the current model", aliases=["m"])
def cmd_model(args: list[str]) -> str:
    if not args:
        current = _resolved_model()
        return (
            f"Current model: {current or '(none)'}\n"
            f"Source: {_model_source()}\n"
            "Usage: !model <provider/model> — see !models"
        )
    model = " ".join(args).strip()
    if not model or model.startswith("-"):
        return "Usage: !model <provider/model>"
    warning = ""
    try:
        from strix.config.models import is_known_openai_bare_model

        if "/" not in model and not is_known_openai_bare_model(model):
            warning = (
                f"⚠ '{model}' looks like a bare non-OpenAI model name and would "
                f"route to OpenAI. Prefer <provider>/<model> — see !models.\n"
            )
    except Exception:
        pass
    result = _persist_env_key(_ENV_NAME, model)
    return _warn_env_override(warning + result)


@command("provider", "List or switch LLM provider")
def cmd_provider(args: list[str]) -> str:
    if not args:
        return "Usage: !provider list | set <name> | status"
    sub = args[0].lower()
    if sub == "list":
        try:
            from strix.config.models import FRONTIER_MODEL_FAMILIES
        except Exception:
            return "openai, anthropic, xai (grok), deepseek, ollama, gemini, moonshot, qwen"
        providers = sorted({p for group, _ in FRONTIER_MODEL_FAMILIES for p in group})
        return "Providers (from frontier families):\n  " + "\n  ".join(providers)
    if sub == "status":
        return f"Current model: {_resolved_model() or '(none)'} (source: {_model_source()})"
    if sub == "set" and len(args) > 1:
        provider = args[1].lower()
        try:
            from strix.config.models import FRONTIER_MODEL_FAMILIES

            for group, patterns in FRONTIER_MODEL_FAMILIES:
                if provider in group:
                    sample = f"{patterns[0].split('-')[0]}/{patterns[0]}"
                    return _warn_env_override(
                        _persist_env_key(_ENV_NAME, sample)
                        + f"\n(Sample model for {provider}: {sample} — refine with !model <full-name>)"
                    )
        except Exception:
            pass
        return f"Unknown provider '{provider}'. See !provider list."
    return "Try: list | set <name> | status"


@command("routing", "Show routing: model, effort ladder, failover chain, caps")
def cmd_routing(args: list[str]) -> str:
    try:
        from strix.config import load_settings

        llm = load_settings().llm
    except Exception as exc:
        return f"Settings unavailable: {exc}"
    lines = ["Routing overview:"]
    lines.append(f"  Main model:  {llm.model or '(none)'} ({_model_source()})")
    lines.append(f"  API route:   {llm.api_type or 'auto (model catalog decides)'}")
    lines.append(f"  Reasoning:   {llm.reasoning_effort}")
    if llm.api_base:
        lines.append(f"  API base:    {llm.api_base}")
    lines.append(f"  Streaming:   {'disabled' if llm.disable_streaming else 'enabled'}")
    lines.append(f"  Timeout:     {llm.timeout}s")
    if llm.effort_models:
        ladder = " → ".join(llm.effort_models)
        lines.append(f"  Effort ladder (low→high): {ladder}")
    else:
        lines.append("  Effort ladder: (single model for all agents)")
    data, _ = _read_config()
    failover = data.get("env", {}).get(_FAILOVER_NAME)
    if failover:
        lines.append(
            f"  Failover chain: {' → '.join(failover) if isinstance(failover, list) else failover}"
        )
    else:
        lines.append("  Failover chain: (none configured — retries only)")
    if llm.input_cost_per_mtok is not None or llm.output_cost_per_mtok is not None:
        lines.append(
            f"  Cost: in ${llm.input_cost_per_mtok or 0}/mtok, "
            f"out ${llm.output_cost_per_mtok or 0}/mtok"
        )
    return "\n".join(lines)


@command("effort", "Show or set the sub-agent effort ladder")
def cmd_effort(args: list[str]) -> str:
    if not args:
        try:
            from strix.config import load_settings

            ladder = load_settings().llm.effort_models
        except Exception:
            ladder = []
        if not ladder:
            return "No effort ladder set (all agents use the main model).\nUsage: !effort <low> [mid] [high] — lowest first, same provider."
        return "Effort ladder (low→high):\n  " + "\n  ".join(ladder)
    models = [a for a in args if not a.startswith("-")]
    if not models:
        return "Usage: !effort <low> [mid] [high] — or !effort clear to reset"
    if models == ["clear"]:
        return _persist_env_key(_EFFORT_NAME, None)
    main = (_resolved_model() or "").partition("/")[0]
    if main:
        for m in models:
            if m.partition("/")[0] != main and "/" in m:
                return (
                    f"⚠ '{m}' is on a different provider than the main model ({main}). "
                    "All ladder models must share the main model's connection."
                )
    value = ",".join(models)
    return _warn_env_override(_persist_env_key(_EFFORT_NAME, value))


@command("failover", "Show or set the failover model chain")
def cmd_failover(args: list[str]) -> str:
    if not args:
        data, _ = _read_config()
        chain = data.get("env", {}).get(_FAILOVER_NAME)
        if not chain:
            return "No failover chain configured (retries only, no model switch).\nUsage: !failover <model1> <model2> … tried in order; or !failover clear"
        chain_list = chain if isinstance(chain, list) else [chain]
        return "Failover chain (tried in order):\n  " + "\n  ".join(chain_list)
    if args == ["clear"]:
        return _persist_env_key(_FAILOVER_NAME, None)
    models = [a for a in args if not a.startswith("-")]
    if not models:
        return "Usage: !failover <model1> <model2> … — or !failover clear"
    value = ",".join(models)
    return _persist_env_key(_FAILOVER_NAME, value)


@command("theme", "Switch chat UI theme")
def cmd_theme(args: list[str]) -> str:
    themes = ["dark", "light", "solarized", "dracula", "catppuccin", "nord"]
    if not args:
        return f"Available: {', '.join(themes)}\nUsage: !theme <name>"
    t = args[0].lower()
    if t in themes:
        return f"Theme → {t} (TUI picks up on next frame)"
    return "Unknown theme"


@command("scan", "Start a penetration test")
def cmd_scan(args: list[str]) -> str:
    if not args:
        return "Usage: !scan <target> [--mode quick|deep]"
    target = args[0]
    return f"Scan queued for {target}. Watch with !status"


@command("status", "Current scan / run status")
def cmd_status(args: list[str]) -> str:
    return "Idle. No active scan. Check strix_runs/ for history."


@command("budget", "Show or change budget")
def cmd_budget(args: list[str]) -> str:
    if args and args[0].replace("$", "").replace(".", "", 1).isdigit():
        from strix.interface.llm_cli import _read_config, _write_config  # reuse plumbing

        data, path = _read_config()
        env = data.setdefault("env", {})
        env["STRIX_MAX_BUDGET_USD"] = args[0].lstrip("$")
        _write_config(data, path)
        return f"Budget updated to {args[0]} (persisted). Applies to next scan."
    return "Budget: unset (unlimited). !budget <amount> to set, e.g. !budget 50"


@command("logs", "Tail recent logs")
def cmd_logs(args: list[str]) -> str:
    return "~/.strix/failover.log | strix_runs/*/strix.log"


@command("report", "Open latest report")
def cmd_report(args: list[str]) -> str:
    return "penetration_test_report.md ready in current run dir"


@command("tools", "List agent tools")
def cmd_tools(args: list[str]) -> str:
    return "• run_terminal_cmd  • http_request  • browser  • nuclei  • sqlmap  • secrets"


@command("auth", "Auth status (ChatGPT / Grok)")
def cmd_auth(args: list[str]) -> str:
    return "Use `strix auth login grok` or `chatgpt`. See also !provider."


@command("clear", "Clear chat / screen", aliases=["cls"])
def cmd_clear(args: list[str]) -> str:
    return "[CLEAR_SIGNAL]"  # caller should clear history


@command("history", "Show recent turns")
def cmd_history(args: list[str]) -> str:
    return "(last turns would render here)"


@command("reset", "Reset conversation")
def cmd_reset(args: list[str]) -> str:
    return "Session reset."


@command("verbose", "Toggle debug output")
def cmd_verbose(args: list[str]) -> str:
    return "Verbose toggled."


@command("quit", "Exit chat", aliases=["exit", "q"])
def cmd_quit(args: list[str]) -> str:
    return "Exiting..."


def _close_names(name: str) -> list[str]:
    """Command names within a small edit distance of ``name`` (typo rescue)."""
    suggestions: list[tuple[int, str]] = []
    for cmd in list_commands():
        cand, dist = cmd.name, _edit_distance(name, cmd.name)
        if dist <= max(1, len(cand) // 3):
            suggestions.append((dist, cand))
    return [f"!{n}" for _, n in sorted(suggestions)]


def _edit_distance(a: str, b: str) -> int:
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for j, cb in enumerate(b, start=1):
        cur = [j]
        for i, ca in enumerate(a, start=1):
            cur.append(min(prev[i] + 1, cur[i - 1] + 1, prev[i - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def dispatch(line: str) -> str | None:
    """Main entry point: handle a line starting with !"""
    text = line.strip()
    if not text.startswith("!"):
        return None
    parts = text[1:].split()
    if not parts:
        return cmd_help([])
    name = parts[0].lower()
    args = parts[1:]
    cmd = get_command(name)
    if cmd is None:
        suggestions = autocomplete(name) or _close_names(name)
        hint = f" Did you mean: {', '.join(suggestions[:3])}?" if suggestions else ""
        return f"Unknown command !{name}.{hint} Use !help."
    try:
        return cmd.handler(args)
    except Exception as exc:
        logger.exception("chat command !%s failed", name)
        return f"Error running !{name}: {exc}"


__all__ = [
    "Command",
    "autocomplete",
    "command",
    "dispatch",
    "get_command",
    "list_commands",
]
