"""!command palette for Strix chat (CLI + TUI bridge).

Supports:
  !config, !models, !provider, !theme, !help, and extensible others.

Includes simple autocomplete for the ! prefix.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class Command:
    name: str
    description: str
    handler: Callable[[List[str]], Any]
    aliases: List[str] = None

    def __post_init__(self):
        if self.aliases is None:
            self.aliases = []


# Registry
_COMMANDS: Dict[str, Command] = {}


def command(name: str, description: str, aliases: Optional[List[str]] = None):
    """Decorator to register a !command."""
    def decorator(func: Callable[[List[str]], Any]):
        cmd = Command(name=name, description=description, handler=func, aliases=aliases or [])
        _COMMANDS[name] = cmd
        for alias in cmd.aliases:
            _COMMANDS[alias] = cmd
        return func
    return decorator


def get_command(name: str) -> Optional[Command]:
    return _COMMANDS.get(name.lower())


def list_commands() -> List[Command]:
    # Dedup by canonical name
    seen = set()
    result = []
    for cmd in _COMMANDS.values():
        if cmd.name not in seen:
            seen.add(cmd.name)
            result.append(cmd)
    return sorted(result, key=lambda c: c.name)


def autocomplete(prefix: str) -> List[str]:
    """Return matching command names for a given prefix (supports '!' or not)."""
    p = prefix.lstrip("!").lower()
    matches = []
    for name, cmd in _COMMANDS.items():
        if name.startswith(p):
            matches.append(f"!{cmd.name}")
    return sorted(set(matches))


# ------------------ Built-in Commands ------------------

@command("help", "Show available !commands", aliases=["?"])
def cmd_help(args: List[str]) -> str:
    lines = ["Available commands:"]
    for cmd in list_commands():
        alias_str = f" (aliases: {', '.join(cmd.aliases)})" if cmd.aliases else ""
        lines.append(f"  !{cmd.name:<12} {cmd.description}{alias_str}")
    return "\n".join(lines)


@command("config", "Open or show current configuration")
def cmd_config(args: List[str]) -> str:
    # Placeholder – integrate with strix.config.settings
    return "Config panel opened (stub). Use `strix config` for full settings."


@command("models", "List recommended + frontier models")
def cmd_models(args: List[str]) -> str:
    try:
        from strix.config.models import RECOMMENDED_MODEL_NAMES
        rec = "\n".join(f"  • {m}" for m in RECOMMENDED_MODEL_NAMES[:10])
        return f"Recommended models:\n{rec}\n\nUse !provider to switch routes."
    except Exception:
        return "openai/*, anthropic/*, xai/grok-*, deepseek/*, gemini/* ..."


@command("provider", "List or switch LLM provider")
def cmd_provider(args: List[str]) -> str:
    if not args:
        return "Usage: !provider list | set <name> | status"
    sub = args[0].lower()
    if sub == "list":
        return "openai, anthropic, xai (grok), deepseek, ollama, gemini, moonshot, qwen"
    if sub == "set" and len(args) > 1:
        return f"Provider set to {args[1]}. (Update STRIX_LLM or restart)"
    if sub == "status":
        return "See !config or STRIX_LLM env var"
    return "Try: list | set | status"


@command("theme", "Switch chat UI theme")
def cmd_theme(args: List[str]) -> str:
    themes = ["dark", "light", "solarized", "dracula", "catppuccin", "nord"]
    if not args:
        return f"Available: {', '.join(themes)}\nUsage: !theme <name>"
    t = args[0].lower()
    if t in themes:
        return f"Theme → {t} (TUI picks up on next frame)"
    return "Unknown theme"


@command("scan", "Start a penetration test")
def cmd_scan(args: List[str]) -> str:
    if not args:
        return "Usage: !scan <target> [--mode quick|deep]"
    target = args[0]
    return f"Scan queued for {target}. Watch with !status"


@command("status", "Current scan / run status")
def cmd_status(args: List[str]) -> str:
    return "Idle. No active scan. Check strix_runs/ for history."


@command("budget", "Show or change budget")
def cmd_budget(args: List[str]) -> str:
    if args and args[0].replace("$", "").isdigit():
        return f"Budget updated to {args[0]}"
    return "Budget: $50 (default). !budget 200 to raise."


@command("logs", "Tail recent logs")
def cmd_logs(args: List[str]) -> str:
    return "~/.strix/failover.log | strix_runs/*/strix.log"


@command("report", "Open latest report")
def cmd_report(args: List[str]) -> str:
    return "penetration_test_report.md ready in current run dir"


@command("tools", "List agent tools")
def cmd_tools(args: List[str]) -> str:
    return "• run_terminal_cmd  • http_request  • browser  • nuclei  • sqlmap  • secrets"


@command("auth", "Auth status (ChatGPT / Grok)")
def cmd_auth(args: List[str]) -> str:
    return "Use `strix auth login grok` or `chatgpt`. See also !provider."


@command("clear", "Clear chat / screen", aliases=["cls"])
def cmd_clear(args: List[str]) -> str:
    return "[CLEAR_SIGNAL]"  # caller should clear history


@command("history", "Show recent turns")
def cmd_history(args: List[str]) -> str:
    return "(last turns would render here)"


@command("reset", "Reset conversation")
def cmd_reset(args: List[str]) -> str:
    return "Session reset."


@command("verbose", "Toggle debug output")
def cmd_verbose(args: List[str]) -> str:
    return "Verbose toggled."


@command("quit", "Exit chat", aliases=["exit", "q"])
def cmd_quit(args: List[str]) -> str:
    return "Exiting..."


def dispatch(line: str) -> Optional[str]:
    """Main entry point: handle a line starting with !"""
    if not line.startswith("!"):
        return None
    parts = line[1:].strip().split()
    if not parts:
        return "Type !help for available commands."
    name = parts[0].lower()
    args = parts[1:]
    cmd = get_command(name)
    if cmd is None:
        suggestions = autocomplete(name)
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        return f"Unknown command: !{name}.{hint}"
    try:
        return cmd.handler(args)
    except Exception as exc:
        logger.exception("Command %s failed", name)
        return f"Error running !{name}: {exc}"


__all__ = [
    "command",
    "get_command",
    "list_commands",
    "autocomplete",
    "dispatch",
]