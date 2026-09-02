"""`strix llm` — inspect and change the model strix runs scans with.

``STRIX_LLM`` is the single knob for model selection. Resolution order
(see :func:`strix.config.loader.load_settings`):

1. ``STRIX_LLM`` environment variable (always wins),
2. ``env.STRIX_LLM`` persisted in the active config file
   (``~/.strix/cli-config.json`` by default),
3. no default — the SDK/provider default applies.

This subcommand is the *changer*: ``strix llm set <model>`` persists the
choice into the config file (0o600) so it survives shells and reboots,
``strix llm unset`` clears it, ``strix llm get`` shows the resolved value
and where it comes from, and ``strix llm list`` shows models strix
recommends. Setting the ``STRIX_LLM`` env var in the calling shell still
overrides everything.

Examples::

    strix llm get
    strix llm set deepseek/deepseek-v4-flash
    strix llm set chatgpt/gpt-5.4
    strix llm unset
    strix llm list
"""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from strix.config import active_config_path, invalidate_settings_cache, load_settings
from strix.utils.secret_files import write_secret_text


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


logger = logging.getLogger(__name__)

# Env var that drives model selection (alias of settings.llm.model).
_ENV_NAME = "STRIX_LLM"

_USAGE = (
    "Usage:\n"
    "  strix llm get              show the resolved model and its source\n"
    "  strix llm set <model>      persist the model into the config file\n"
    "  strix llm unset            clear the persisted model\n"
    "  strix llm list             show models strix recommends\n"
)


def run_llm(argv: list[str]) -> int:
    """Entry point for ``strix llm …``. Returns a process exit code."""
    console = Console()
    subcommand = argv[0] if argv else "get"
    rest = argv[1:]

    if subcommand in ("-h", "--help", "help"):
        console.print(_USAGE)
        return 0

    handlers: dict[str, Callable[[], int]] = {
        "get": lambda: _get(console),
        "set": lambda: _set(console, rest),
        "unset": lambda: _unset(console),
        "list": lambda: _list(console),
    }
    handler = handlers.get(subcommand)
    if handler is None:
        console.print(f"[bold red]Unknown command:[/] strix llm {subcommand}\n")
        console.print(_USAGE)
        return 2
    return handler()


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _read_config() -> tuple[dict[str, Any], Path]:
    """Read the active config file (raw) and its path. Missing/corrupt files
    yield an empty env block — the changer never fails on a bad config."""
    path = active_config_path()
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


def _write_config(data: dict[str, Any], path: Path) -> None:
    """Write the config file atomically via the secret-file writer (0o600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_secret_text(path, json.dumps(data, indent=2) + "\n")
    invalidate_settings_cache()
    logger.info("config file updated: %s", path)


def _model_source() -> str:
    """Where the resolved model currently comes from: env / config file /
    default."""
    if os.environ.get(_ENV_NAME):
        return f"{_ENV_NAME} env var"
    data, _ = _read_config()
    if data.get("env", {}).get(_ENV_NAME):
        return f"{active_config_path()} (persisted)"
    return "unset (SDK/provider default)"


def _warn_unknown_model(console: Console, model: str) -> None:
    """Advisory check mirroring warm_up_llm's gate, but never fatal here."""
    from strix.config.models import (  # noqa: PLC0415 - lazy, mirrors warm_up_llm
        is_known_openai_bare_model,
    )

    if "/" in model or is_known_openai_bare_model(model):
        return
    console.print(
        Panel(
            "[yellow]This looks like a bare, non-OpenAI model name. Prefer the "
            "[bold cyan]<provider>/<model>[/] form, e.g. "
            "[bold cyan]anthropic/claude-opus-4-7[/], "
            "[bold cyan]deepseek/deepseek-v4-pro[/]. "
            "Bare names route to OpenAI by default.[/]",
            title="[bold yellow]MODEL NAME WARNING[/]",
            title_align="left",
            border_style="yellow",
            padding=(1, 2),
        )
    )


# ----------------------------------------------------------------------
# Actions
# ----------------------------------------------------------------------
def _get(console: Console) -> int:
    resolved = load_settings().llm.model
    if resolved:
        console.print(f"[bold green]{resolved}[/]")
        console.print(f"source: {_model_source()}")
    else:
        console.print("[dim](no model configured)[/]")
        console.print(f"source: {_model_source()}")
        console.print("Set one with: [cyan]strix llm set <model>[/]")
    return 0


def _set(console: Console, rest: list[str]) -> int:
    if not rest:
        console.print("[bold red]Missing model name.[/]\n")
        console.print(_USAGE)
        return 2
    model = " ".join(rest).strip()
    if not model or model.startswith("-"):
        console.print("[bold red]Missing model name.[/]\n")
        console.print(_USAGE)
        return 2

    _warn_unknown_model(console, model)

    data, path = _read_config()
    env_block = data.setdefault("env", {})
    env_block[_ENV_NAME] = model
    _write_config(data, path)
    console.print(f"[bold green]STRIX_LLM set to:[/] {model}")
    console.print(f"persisted in: {path}")
    console.print(
        "[dim]Note: a STRIX_LLM env var in the current shell would still win. "
        "Next scan picks this up automatically.[/]"
    )
    return 0


def _unset(console: Console) -> int:
    data, path = _read_config()
    env_block = data.get("env", {})
    if isinstance(env_block, dict) and _ENV_NAME in env_block:
        del env_block[_ENV_NAME]
        if not env_block:
            data.pop("env", None)
        _write_config(data, path)
        console.print(f"[bold green]Cleared[/] {_ENV_NAME} from {path}")
    else:
        console.print(f"[dim]{_ENV_NAME} is not persisted — nothing to clear.[/]")
    console.print(f"current source: {_model_source()}")
    return 0


def _list(console: Console) -> int:
    from strix.config.models import (  # noqa: PLC0415 - lazy, mirrors warm_up_llm
        RECOMMENDED_MODEL_NAMES,
    )

    resolved = load_settings().llm.model
    table = Table(title="Strix-recommended models", title_justify="left")
    table.add_column("model", style="bold cyan")
    table.add_column("status")
    for name in RECOMMENDED_MODEL_NAMES:
        status = ""
        if resolved and name.lower() == resolved.lower():
            status = "← current"
        table.add_row(name, status)
    console.print(table)
    console.print(f"\ncurrent: [bold green]{resolved or '(none)'}[/] ({_model_source()})")
    console.print("Switch with: [cyan]strix llm set <model>[/]")
    return 0


__all__ = ["run_llm"]
