"""Tests for my-memory how-it-works guide (HTML, terminal text, JSON, CLI, and SVG asset)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from my_memory.cli import main
from my_memory.config import FRICTION_CATEGORIES, GLOBAL_DEFAULT_FRICTION_CATEGORIES
from my_memory.how_it_works import (
    build_how_it_works_data,
    render_how_it_works_html,
    render_how_it_works_text,
    write_how_it_works_html,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SVG_ASSET_PATH = REPO_ROOT / "docs" / "assets" / "how-it-works.svg"
README_PATH = REPO_ROOT / "README.md"

FORBIDDEN_GREEN_TOKENS = ("#34d399", "#10b981", "#22c55e", "#4ade80", "emerald")


def test_build_how_it_works_data_covers_lifecycle_layers_and_all_frictions() -> None:
    data = build_how_it_works_data()

    assert data["title"]
    assert data["version"]
    assert len(data["stages"]) == 5
    stage_ids = [s["id"] for s in data["stages"]]
    assert stage_ids == ["wake-up", "work-reinforce", "frustration-learning", "sleep-consolidate", "handoff-sync"]

    assert len(data["layers"]) >= 4
    layer_paths = {layer["path"] for layer in data["layers"]}
    assert "profile/" in layer_paths
    assert "tech/<stack>/" in layer_paths
    assert "projects/<project>/long/" in layer_paths
    assert "projects/<project>/short/" in layer_paths

    # Every configured friction category must be documented with accurate default routing
    routing_by_cat = {row["category"]: row for row in data["friction_routing"]}
    assert set(routing_by_cat.keys()) == set(FRICTION_CATEGORIES)
    for cat in GLOBAL_DEFAULT_FRICTION_CATEGORIES:
        assert routing_by_cat[cat]["scope"] == "global"
        assert "profile/frictions/" in routing_by_cat[cat]["destination"]
    assert routing_by_cat["tech"]["scope"] == "tech"
    assert "tech/<stack>/" in routing_by_cat["tech"]["destination"]
    assert routing_by_cat["planning"]["scope"] == "project"


def test_render_how_it_works_text_contains_ascii_flow_and_stages() -> None:
    text = render_how_it_works_text()

    assert "my-memory" in text
    assert "SessionStart" in text
    assert "SessionEnd" in text
    assert "SQLite FTS5" in text
    assert "profile/" in text
    assert "tech/<stack>/" in text
    assert "hits >= 3" in text
    assert "memory_record_friction" in text


def test_render_how_it_works_html_is_standalone_dark_and_zero_green() -> None:
    html = render_how_it_works_html()

    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "How my-memory Works" in html
    assert "<svg" in html
    assert "wake-up" in html
    assert "frustration-learning" in html
    assert "sleep-consolidate" in html

    lower = html.lower()
    for token in FORBIDDEN_GREEN_TOKENS:
        assert token not in lower, f"Unexpected green token {token!r} found in HTML"


def test_write_how_it_works_html_default_and_custom_output(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    out_default = write_how_it_works_html(vault)
    assert out_default == (vault / ".index" / "how-it-works.html").resolve()
    assert out_default.is_file()
    assert "<!DOCTYPE html>" in out_default.read_text(encoding="utf-8")

    custom = tmp_path / "exports" / "guide.html"
    out_custom = write_how_it_works_html(vault, output_path=custom)
    assert out_custom == custom.resolve()
    assert out_custom.is_file()


def test_cli_how_it_works_html_opens_browser_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = tmp_path / "vault"
    opened: list[str] = []
    monkeypatch.setattr("my_memory.cli.open_in_browser", lambda target: opened.append(target) or True)

    rc = main(["how-it-works", "--vault", str(vault)])
    assert rc == 0
    out = capsys.readouterr().out
    expected = (vault / ".index" / "how-it-works.html").resolve()
    assert expected.is_file()
    assert opened == [expected.as_uri()]
    assert str(expected) in out


def test_cli_how_it_works_no_open_and_output_and_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = tmp_path / "vault"
    custom = tmp_path / "custom-guide.html"
    opened: list[str] = []
    monkeypatch.setattr("my_memory.cli.open_in_browser", lambda target: opened.append(target) or True)

    rc = main(["how-it-works", "--vault", str(vault), "--output", str(custom), "--no-open", "--json"])
    assert rc == 0
    assert opened == []
    assert custom.is_file()
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "html"
    assert payload["html_path"] == str(custom.resolve())
    assert len(payload["guide"]["stages"]) == 5


def test_cli_how_it_works_text_mode_does_not_open_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = tmp_path / "vault"
    opened: list[str] = []
    monkeypatch.setattr("my_memory.cli.open_in_browser", lambda target: opened.append(target) or True)

    rc = main(["how-it-works", "--vault", str(vault), "--text"])
    assert rc == 0
    assert opened == []
    assert not (vault / ".index" / "how-it-works.html").exists()
    out = capsys.readouterr().out
    assert "SessionStart" in out
    assert "SQLite FTS5" in out


def test_svg_asset_is_valid_xml_zero_green_and_linked_in_readme() -> None:
    assert SVG_ASSET_PATH.is_file()
    raw_svg = SVG_ASSET_PATH.read_text(encoding="utf-8")
    root = ET.fromstring(raw_svg)
    assert root.tag.endswith("svg")

    lower = raw_svg.lower()
    for token in FORBIDDEN_GREEN_TOKENS:
        assert token not in lower, f"Unexpected green token {token!r} found in SVG"

    readme = README_PATH.read_text(encoding="utf-8")
    assert "docs/assets/how-it-works.svg" in readme
    assert "my-memory how-it-works" in readme
