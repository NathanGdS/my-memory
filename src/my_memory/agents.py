"""Portable MCP setup for Claude Code, Codex, and Antigravity (zero hardcoded user paths)."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


def _upsert_json_mcp_server(config_path: Path) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if config_path.is_file():
        raw = config_path.read_text(encoding="utf-8").strip()
        if raw:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                data = loaded

    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    servers[MCP_SERVER_NAME] = {
        "command": MCP_COMMAND,
        "args": list(MCP_ARGS),
    }
    config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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


def _detect_agent_installed(agent: str, home: Path) -> bool:
    if agent == "claude":
        return (home / ".claude.json").exists() or (home / ".claude").exists() or shutil.which("claude") is not None
    if agent == "codex":
        return (home / ".codex").exists() or shutil.which("codex") is not None
    if agent == "antigravity":
        return (
            (home / ".gemini" / "antigravity").exists()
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
    agents: list[str] | None = None,
) -> list[AgentSetupResult]:
    """Configure `my-memory mcp` in detected (or explicitly requested) coding agents."""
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

        if agent == "codex":
            _upsert_codex_toml_mcp_server(cfg_path)
        else:
            _upsert_json_mcp_server(cfg_path)
        results.append(AgentSetupResult(agent=agent, config_path=str(cfg_path), status="configured"))

    return results
