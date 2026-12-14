"""Settings a person changes in the copperlint window (the Settings dialog), on top of ``config.toml``.

A few config keys are offered in the window. A change applies to the running daemon at once and is saved in
``settings.json`` in the daemon's data folder, which is read at the next start and wins over the same key in
``config.toml``. Only the window's login may change them (a person's choice, not an agent's).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.runtime import LANGUAGE_CHOICES, OPEN_IN_MODES, STAGE_PROFILE_MODES, Config, Paths

SETTINGS_SCHEMA: Final = "copperlint/settings@0"
FILE_NAME: Final = "settings.json"


@dataclass(frozen=True)
class Setting:
    key: str
    """Dotted, as in ``config.toml`` (``[mcp] stage_profiles`` is ``mcp.stage_profiles``)."""
    attr: str
    """The ``Config`` field."""
    default: Any
    choices: tuple[str, ...] = ()
    """For a text setting; empty for a boolean one."""
    description: str = ""
    check: Callable[[Any], Any] | None = None
    """For a structured setting (``kind`` ``table``): checks and normalises the value, raises
    ``ServiceError``. The Settings dialog does not list such a setting; another panel edits it."""

    @property
    def kind(self) -> str:
        return "table" if self.check is not None else "choice" if self.choices else "bool"


def _stage_models(value: Any) -> Any:
    from copperlint.chat.manager import parse_stage_models  # the chat imports the daemon: import late

    return parse_stage_models(value)


def _count(key: str) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1_000_000_000:
            raise ServiceError("invalid_arguments", f"{key} must be a whole number, 0 or more")
        return value

    return check


def _limit(name: str, attr: str, default: int, description: str) -> Setting:
    """A number of the agent limits. Its ``check`` keeps it out of the Settings dialog (the Agents tab)."""
    key = f"agents.limits.{name}"
    return Setting(key, attr, default, (), description, _count(key))


USER_SETTINGS: Final = (
    Setting(
        "chat.confirm_send",
        "chat_confirm_send",
        False,
        (),
        "Ask before the AI chat sends: on the first message of a board session and the first one to an "
        "endpoint not used before, the window shows what would be sent; Cancel sends nothing.",
    ),
    _limit("max_steps", "agents_limits_max_steps", 0, "Board steps one agent may apply (0: no limit)."),
    _limit(
        "max_wall_s",
        "agents_limits_max_wall_s",
        0,
        "Seconds after its first write during which an agent may write (0: no limit).",
    ),
    _limit(
        "max_chars",
        "agents_limits_max_chars",
        0,
        "Tool characters in and out one agent connection may use (0: no limit).",
    ),
    _limit(
        "stall_steps",
        "agents_limits_stall_steps",
        0,
        "Stop an agent after this many steps in a row without the HARD count going down (0: no limit).",
    ),
    _limit(
        "escalate_nonimproving",
        "mcp_escalate_non_improving",
        5,
        "Stop agent writes after this many commits in a row that did not improve the score.",
    ),
    _limit(
        "escalate_rollbacks",
        "mcp_escalate_rollbacks",
        3,
        "Stop agent writes after this many rollbacks in a row.",
    ),
    Setting(
        "mcp.stage_profiles",
        "mcp_stage_profiles",
        "off",
        STAGE_PROFILE_MODES,
        "Stage tool sets for MCP clients (Claude Code and others). off: every client sees every tool. "
        "connect: a client may ask for the tools of one stage when it connects (profile planner, placer "
        "or assembly; all is every tool). dynamic: as connect, and a client that asks for none sees the "
        "tools of the board's current flow stage, switching as the flow moves on. Applies to new "
        "connections.",
    ),
    Setting(
        "chat.stage_tools",
        "chat_stage_tools",
        True,
        (),
        "Stage tool sets in the AI chat. On: each role is offered only the tools of its stage (the Flow "
        "role: those of the board's current stage), within what the role may do. Off: each role is "
        "offered every tool it may use. Applies to the next message.",
    ),
    Setting(
        "window.open_in",
        "window_open_in",
        "auto",
        OPEN_IN_MODES,
        "Where copperlint opens its window. auto: in the desktop app when it is installed, unless the KiCad "
        "plugin is chosen to run copperlint; else in the browser. app: in the desktop app (the browser when "
        "it is not installed). browser: always in the browser. Applies to the next window.",
    ),
    Setting(
        "window.language",
        "window_language",
        "auto",
        LANGUAGE_CHOICES,
        "The language of the copperlint window. auto: the system language when the window has it, else "
        "English. en: English. ko: Korean. The window reloads to apply it.",
    ),
    Setting(
        "chat.stage_models",
        "chat_stage_models",
        {},
        (),
        "The model of each flow stage in the AI chat: flow stage -> provider, endpoint, model (and num_ctx, "
        "think, allow_http, api_key_env). Flow and Ask chats follow the board's current stage; Planner, "
        "Placer and Assembler chats use the current stage when it is theirs, else their home stage (plan, "
        "place, assemble). A stage with no entry uses the chat's own model. No API key is saved: a stage "
        "on the chat's own service and endpoint shares the chat's key, others read api_key_env. Edited in "
        "the AI chat panel; applies from the next model request.",
        _stage_models,
    ),
)
BY_KEY: Final = {s.key: s for s in USER_SETTINGS}


def path(paths: Paths) -> Path:
    return paths.data_dir / FILE_NAME


def _check(s: Setting, value: Any) -> Any:
    if s.check is not None:
        return s.check(value)
    if s.choices:
        if not isinstance(value, str) or value not in s.choices:
            raise ServiceError("invalid_arguments", f"{s.key} must be one of {', '.join(s.choices)}")
        return value
    if not isinstance(value, bool):
        raise ServiceError("invalid_arguments", f"{s.key} must be true or false")
    return value


def _read(paths: Paths) -> dict[str, Any]:
    try:
        doc = json.loads(path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    vals = doc.get("values") if isinstance(doc, dict) else None
    return dict(vals) if isinstance(vals, dict) else {}  # pyright: ignore[reportUnknownArgumentType]


def apply_saved(paths: Paths, config: Config) -> None:
    """Put the window's saved choices into ``config`` (a bad or unknown value is skipped with a warning)."""
    for key, value in sorted(_read(paths).items()):
        s = BY_KEY.get(key)
        if s is None:
            config.warnings.append(f"{FILE_NAME}: unknown setting {key!r}")
            continue
        try:
            setattr(config, s.attr, _check(s, value))
        except ServiceError as exc:
            config.warnings.append(f"{FILE_NAME}: {exc.message}")


def view(paths: Paths, config: Config) -> dict[str, Any]:
    saved = _read(paths)
    return {
        "file": str(path(paths)),
        "settings": [
            {
                "key": s.key,
                "value": getattr(config, s.attr),
                "default": s.default,
                "choices": list(s.choices) or None,
                "kind": s.kind,
                "saved": s.key in saved,
                "description": s.description,
            }
            for s in USER_SETTINGS
        ],
    }


def update(paths: Paths, config: Config, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Check every change first (all or nothing), apply them to ``config``, save, and return the view."""
    if not changes:
        raise ServiceError("invalid_arguments", "no settings given")
    checked: dict[str, Any] = {}
    for key, value in changes.items():
        s = BY_KEY.get(key)
        if s is None:
            raise ServiceError("invalid_arguments", f"unknown setting {key!r}; settings: {', '.join(BY_KEY)}")
        checked[key] = _check(s, value)
    saved = _read(paths)
    saved.update(checked)
    _write(path(paths), {"schema": SETTINGS_SCHEMA, "values": dict(sorted(saved.items()))})
    for key, value in checked.items():
        setattr(config, BY_KEY[key].attr, value)
    return view(paths, config)


def _write(target: Path, doc: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, target)
    except OSError as exc:
        Path(tmp).unlink(missing_ok=True)
        raise ServiceError("internal", f"cannot save {target}: {exc}") from exc
