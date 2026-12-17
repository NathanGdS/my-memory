"""Tests for frontmatter parsing, serialization, and helpers."""

from __future__ import annotations

import pytest

from my_memory.models import Note, parse_markdown_note, parse_ttl_days, slugify


def test_slugify_portuguese_accents() -> None:
    assert slugify("Erro de CORS: configuração rápida!") == "erro-de-cors-configuracao-rapida"
    assert slugify("   ???   ") == "note"


def test_parse_ttl_days() -> None:
    assert parse_ttl_days("7d") == 7
    assert parse_ttl_days("14D") == 14
    assert parse_ttl_days("30") == 30
    assert parse_ttl_days(10) == 10
    assert parse_ttl_days(None, default=7) == 7
    with pytest.raises(ValueError):
        parse_ttl_days("0d")


def test_roundtrip_markdown_frontmatter() -> None:
    note = Note(
        path="projects/demo/short/2026-12-17-bug-cors.md",
        id="2026-12-17-bug-cors",
        title="Erro de CORS no FastAPI",
        tier="short",
        kind="gotcha",
        project="demo",
        tags=["fastapi", "cors"],
        created_at="2026-12-17",
        last_accessed="2026-12-17",
        expires_at="2026-12-24",
        hits=2,
        pinned=False,
        supersedes=None,
        body="Usar allow_origins explícito quando allow_credentials=True.",
    )
    rendered = note.to_markdown()
    parsed = parse_markdown_note(rendered, note.path)

    assert parsed.id == note.id
    assert parsed.title == note.title
    assert parsed.tier == "short"
    assert parsed.kind == "gotcha"
    assert parsed.project == "demo"
    assert parsed.tags == ["fastapi", "cors"]
    assert parsed.expires_at == "2026-12-24"
    assert parsed.hits == 2
    assert "allow_origins" in parsed.body


def test_parse_obsidian_note_without_frontmatter() -> None:
    raw = "# Minha Nota Manual\n\nEscrita direto no Obsidian sem frontmatter.\n"
    parsed = parse_markdown_note(raw, "projects/app-x/long/decisions/minha-nota.md")
    assert parsed.title == "Minha Nota Manual"
    assert parsed.tier == "long"
    assert parsed.project == "app-x"
    assert parsed.expires_at is None
    assert parsed.hits == 0
