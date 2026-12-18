"""Portable MCP, lifecycle hook, and global trigger setup for Claude Code, Codex, and Antigravity."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from my_memory.profile_sync import apply_profile_to_file

MCP_SERVER_NAME = "my-memory"
MCP_COMMAND = "my-memory"
MCP_ARGS = ["mcp"]

SUPPORTED_AGENTS = ("claude", "codex", "antigravity")

_CODEX_SECTION_RE = re.compile(
    r"(?ms)^\[mcp_servers\.my-memory\]\r?\n.*?(?=^\[|\Z)"
)


@dataclass
class AgentSetupResult:
    agent: str
    config_path: str
    status: str  # configured | skipped
    hooks_path: str | None = None
    rules_path: str | None = None


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    loaded = json.loads(raw)
    return loaded if isinstance(loaded, dict) else {}


def _write_json_dict(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _upsert_json_mcp_server(config_path: Path) -> None:
    data = _read_json_dict(config_path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    servers[MCP_SERVER_NAME] = {
        "command": MCP_COMMAND,
        "args": list(MCP_ARGS),
    }
    _write_json_dict(config_path, data)


def _upsert_codex_toml_mcp_server(config_path: Path) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    block = (
        f"[mcp_servers.{MCP_SERVER_NAME}]\n"
        f'command = "{MCP_COMMAND}"\n'
        f'args = ["{MCP_ARGS[0]}"]\n'
    )
    if config_path.is_file():
        existing = config_path.read_text(encoding="utf-8")
        if _CODEX_SECTION_RE.search(existing):
            updated = _CODEX_SECTION_RE.sub(lambda _: block + "\n", existing, count=1).rstrip() + "\n"
        else:
            sep = "\n\n" if existing.strip() else ""
            updated = existing.rstrip() + sep + block
    else:
        updated = block

    config_path.write_text(updated, encoding="utf-8")


def _is_my_memory_hook_group(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    inner = entry.get("hooks")
    if not isinstance(inner, list):
        return False
    for h in inner:
        if isinstance(h, dict) and str(h.get("command") or "").strip().startswith("my-memory hook "):
            return True
    return False


def _upsert_grouped_hooks_json(
    hooks_file: Path,
    *,
    agent: str,
    end_event_name: str,
) -> None:
    """Upsert SessionStart and SessionEnd/Stop hooks into Claude settings.json or Codex hooks.json."""
    data = _read_json_dict(hooks_file)
    hooks_map = data.get("hooks")
    if not isinstance(hooks_map, dict):
        hooks_map = {}
        data["hooks"] = hooks_map

    event_specs = [
        ("SessionStart", f"my-memory hook session-start --agent {agent}", 5),
        (end_event_name, f"my-memory hook session-end --agent {agent}", 10),
    ]
    for event_name, cmd, timeout_sec in event_specs:
        existing_list = hooks_map.get(event_name)
        if not isinstance(existing_list, list):
            existing_list = []
        filtered = [item for item in existing_list if not _is_my_memory_hook_group(item)]
        filtered.append(
            {
                "matcher": "",
                "hooks": [
                    {
                        "type": "command",
                        "command": cmd,
                        "timeout": timeout_sec,
                    }
                ],
            }
        )
        hooks_map[event_name] = filtered

    _write_json_dict(hooks_file, data)


def _upsert_antigravity_hooks_json(hooks_file: Path) -> None:
    """Upsert named `my-memory` SessionStart and Stop hooks using Antigravity's hooks.json schema."""
    data = _read_json_dict(hooks_file)
    data[MCP_SERVER_NAME] = {
        "SessionStart": [
            {
                "type": "command",
                "command": "my-memory hook session-start --agent antigravity",
                "timeout": 5,
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": "my-memory hook session-end --agent antigravity",
                "timeout": 10,
            }
        ],
    }
    _write_json_dict(hooks_file, data)


def _detect_agent_installed(agent: str, home: Path) -> bool:
    if agent == "claude":
        return (home / ".claude.json").exists() or (home / ".claude").exists() or shutil.which("claude") is not None
    if agent == "codex":
        return (home / ".codex").exists() or shutil.which("codex") is not None
    if agent == "antigravity":
        return (
            (home / ".gemini" / "config").exists()
            or (home / ".gemini" / "antigravity").exists()
            or (home / ".antigravity").exists()
            or (home / ".config" / "antigravity").exists()
            or shutil.which("antigravity") is not None
            or shutil.which("agy") is not None
        )
    return False


def _config_path_for_agent(agent: str, home: Path) -> Path:
    if agent == "claude":
        return home / ".claude.json"
    if agent == "codex":
        return home / ".codex" / "config.toml"
    if agent == "antigravity":
        ag_global = home / ".gemini" / "config"
        if ag_global.is_dir():
            return ag_global / "mcp_config.json"
        native_ag = home / ".gemini" / "antigravity"
        if native_ag.is_dir():
            return native_ag / "mcp_config.json"
        xdg = home / ".config" / "antigravity" / "mcp_config.json"
        if xdg.exists():
            return xdg
        return home / ".antigravity" / "mcp_config.json"
    raise ValueError(f"Unsupported agent: {agent}")


def setup_agents(
    *,
    home_dir: Path | None = None,
    vault_dir: Path | None = None,
    agents: list[str] | None = None,
    install_hooks: bool = True,
    sync_rules: bool = True,
) -> list[AgentSetupResult]:
    """Configure `my-memory mcp`, lifecycle hooks, and global trigger rules across detected agents."""
    home = (home_dir or Path.home()).expanduser().resolve()

    if agents:
        requested: list[str] = []
        for item in agents:
            for tok in item.split(","):
                name = tok.strip().lower()
                if not name:
                    continue
                if name == "all":
                    requested.extend(SUPPORTED_AGENTS)
                elif name in SUPPORTED_AGENTS:
                    requested.append(name)
                else:
                    raise ValueError(
                        f"Unknown agent '{name}'. Supported: {', '.join(SUPPORTED_AGENTS)}, all"
                    )
        targets = list(dict.fromkeys(requested))
        force = True
    else:
        targets = list(SUPPORTED_AGENTS)
        force = False

    results: list[AgentSetupResult] = []
    for agent in targets:
        cfg_path = _config_path_for_agent(agent, home)
        if not force and not _detect_agent_installed(agent, home):
            results.append(AgentSetupResult(agent=agent, config_path=str(cfg_path), status="skipped"))
            continue

        hooks_path_str: str | None = None
        rules_path_str: str | None = None

        if agent == "claude":
            _upsert_json_mcp_server(cfg_path)
            if install_hooks:
                h_path = home / ".claude" / "settings.json"
                _upsert_grouped_hooks_json(h_path, agent="claude", end_event_name="SessionEnd")
                hooks_path_str = str(h_path)
            if sync_rules and vault_dir is not None:
                r_path = home / ".claude" / "CLAUDE.md"
                apply_profile_to_file(vault_dir, r_path)
                rules_path_str = str(r_path)

        elif agent == "codex":
            _upsert_codex_toml_mcp_server(cfg_path)
            if install_hooks:
                h_path = home / ".codex" / "hooks.json"
                _upsert_grouped_hooks_json(h_path, agent="codex", end_event_name="Stop")
                hooks_path_str = str(h_path)
            if sync_rules and vault_dir is not None:
                r_path = home / ".codex" / "AGENTS.md"
                apply_profile_to_file(vault_dir, r_path)
                rules_path_str = str(r_path)

        elif agent == "antigravity":
            _upsert_json_mcp_server(cfg_path)
            # Keep legacy ~/.gemini/antigravity/mcp_config.json in sync if it also exists
            legacy_ag_mcp = home / ".gemini" / "antigravity" / "mcp_config.json"
            if legacy_ag_mcp != cfg_path and legacy_ag_mcp.is_file():
                _upsert_json_mcp_server(legacy_ag_mcp)
            if install_hooks:
                h_path = cfg_path.parent / "hooks.json"
                _upsert_antigravity_hooks_json(h_path)
                hooks_path_str = str(h_path)

        results.append(
            AgentSetupResult(
                agent=agent,
                config_path=str(cfg_path),
                status="configured",
                hooks_path=hooks_path_str,
                rules_path=rules_path_str,
            )
        )

    return results
