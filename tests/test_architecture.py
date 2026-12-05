"""Guard rails for the project structure."""

from __future__ import annotations

import ast
from pathlib import Path

from cinefold.appinfo import APP_NAME, APP_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src" / "cinefold"


def _is_docstring(node: ast.AST) -> bool:
    if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    return bool(
        node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    )


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if _is_docstring(node):
            ids.add(id(node.body[0].value))  # type: ignore[attr-defined]
    return ids


def test_app_name_is_not_hardcoded_in_strings() -> None:
    offenders: list[str] = []
    for path in SOURCE_ROOT.rglob("*.py"):
        if path.name == "appinfo.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and APP_NAME in node.value
            ):
                offenders.append(f"{path.relative_to(SOURCE_ROOT)}:{node.lineno}")
    assert offenders == [], f"Hardcoded app name found at: {offenders}"


def test_core_has_no_ui_imports() -> None:
    offenders = [
        path.name
        for path in (SOURCE_ROOT / "core").rglob("*.py")
        if "tkinter" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_version_is_read_from_appinfo() -> None:
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = { attr = "cinefold.appinfo.APP_VERSION" }' in pyproject
    assert APP_VERSION[0].isdigit()


def test_gitignore_covers_secrets() -> None:
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in ("config.json", ".env", "*.key"):
        assert pattern in gitignore


def test_gui_entry_point_is_registered() -> None:
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.gui-scripts]" in pyproject
    assert 'cinefold-gui = "cinefold.gui.app:main"' in pyproject
