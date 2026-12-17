"""End-to-end CLI tests for my-memory Passo 1 (MVP)."""

from __future__ import annotations

import json
from pathlib import Path

from my_memory.cli import main


def test_cli_full_mvp_flow(tmp_path: Path, capsys) -> None:
    vault = tmp_path / "vault"

    # 1. init
    rc = main(["init", "--vault", str(vault), "--no-git", "--json"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["indexed_notes"] == 3

    # 2. add
    rc = main(
        [
            "add",
            "Erro CORS FastAPI",
            "--vault",
            str(vault),
            "--project",
            "meu-app",
            "--tier",
            "short",
            "--kind",
            "gotcha",
            "--tags",
            "fastapi,cors",
            "--ttl",
            "7d",
            "--body",
            "Não usar wildcard com allow_credentials=True.",
            "--json",
        ]
    )
    assert rc == 0
    added = json.loads(capsys.readouterr().out)
    note_path = added["path"]
    assert note_path.startswith("projects/meu-app/short/")

    # 3. search (reinforces hits -> 1)
    rc = main(["search", "wildcard allow_credentials", "--vault", str(vault), "--project", "meu-app", "--json"])
    assert rc == 0
    results = json.loads(capsys.readouterr().out)
    assert len(results) == 1
    assert results[0]["path"] == note_path
    assert results[0]["hits"] == 1

    # 4. read (reinforces hits -> 2)
    rc = main(["read", note_path, "--vault", str(vault), "--json"])
    assert rc == 0
    read_out = json.loads(capsys.readouterr().out)
    assert read_out["hits"] == 2
    assert "wildcard" in read_out["body"]

    # 5. reindex
    rc = main(["reindex", "--vault", str(vault), "--json"])
    assert rc == 0
    reidx_out = json.loads(capsys.readouterr().out)
    assert reidx_out["indexed_notes"] == 4

    # 6. handoff write -> read -> briefing -> claim
    rc = main(
        [
            "handoff",
            "meu-app",
            "--vault",
            str(vault),
            "--action",
            "write",
            "--summary",
            "CLI MVP pronto.",
            "--next-steps",
            "Rodar consolidate.",
            "--from-agent",
            "claude",
            "--json",
        ]
    )
    assert rc == 0
    h_written = json.loads(capsys.readouterr().out)
    assert h_written["status"] == "open"

    rc = main(["briefing", "--vault", str(vault), "--project", "meu-app", "--json"])
    assert rc == 0
    brief = json.loads(capsys.readouterr().out)["briefing"]
    assert "CLI MVP pronto." in brief
    assert "Erro CORS FastAPI" in brief

    # 7. read once more (hits -> 3) and consolidate -> promotes to long/gotchas/
    rc = main(["read", note_path, "--vault", str(vault), "--json"])
    assert rc == 0
    capsys.readouterr()

    rc = main(["consolidate", "--vault", str(vault), "--project", "meu-app", "--no-commit", "--json"])
    assert rc == 0
    cons = json.loads(capsys.readouterr().out)
    assert len(cons["promoted_to_long"]) == 1
    assert cons["promoted_to_long"][0]["new_path"] == "projects/meu-app/long/gotchas/erro-cors-fastapi.md"

    # 8. profile apply
    target_md = tmp_path / ".claude" / "CLAUDE.md"
    rc = main(["profile", "apply", "--vault", str(vault), "--target", str(target_md), "--json"])
    assert rc == 0
    prof_out = json.loads(capsys.readouterr().out)
    assert prof_out["action"] == "created"
    assert target_md.is_file()
