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


@command("models", "List or select available models")
def cmd_models(args: List[str]) -> str:
    # Placeholder – integrate with strix.config.models.RECOMMENDED_MODEL_NAMES
    return "Model selector opened. Current: (see STRIX_LLM)"


@command("provider", "Manage LLM providers (list/set)")
def cmd_provider(args: List[str]) -> str:
    if not args:
        return "Usage: !provider [list|set <name>]"
    sub = args[0].lower()
    if sub == "list":
        return "Providers: openai, anthropic, xai, deepseek, ollama, ..."
    if sub == "set" and len(args) > 1:
        return f"Provider set to {args[1]} (stub)"
    return "Unknown subcommand for !provider"


@command("theme", "Change chat UI theme")
def cmd_theme(args: List[str]) -> str:
    themes = ["dark", "light", "solarized", "dracula", "catppuccin"]
    if not args:
        return f"Available themes: {', '.join(themes)}\nUsage: !theme <name>"
    theme = args[0].lower()
    if theme in themes:
        # TODO: persist + notify TUI
        return f"Theme switched to {theme}"
    return f"Unknown theme. Available: {', '.join(themes)}"


@command("quit", "Exit the current chat/session", aliases=["exit", "q"])
def cmd_quit(args: List[str]) -> str:
    # The actual exit should be handled by the caller
    return "Exiting chat..."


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