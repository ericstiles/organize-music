"""Guard: no ``except`` clause in src/ that silently swallows the error.

docs/WEB_UI_PLAN.md §8 requires that no error is silently swallowed.  An
``except`` handler whose body is only ``pass`` or ``...`` (Ellipsis) does
exactly that: it catches an exception and acts on nothing.  This guard
AST-scans every ``*.py`` under ``src/organize_music`` and fails, listing
``file:line`` for each offender, when such a handler appears.

The scan reads source files only and never imports project modules, so it
stays a pure file read.  A handler whose body is ``pass`` plus a comment is
still flagged (comments are not AST nodes); a handler that does real work
(e.g. logs) before or after a ``pass`` is NOT flagged, because it is not
silent.  Nested ``try`` blocks are scanned too.
"""

from __future__ import annotations

import ast
from pathlib import Path

# Locate src/organize_music from this file's own path (tests/ -> repo root ->
# src/).  Deliberately NOT imported from the package: the scan never imports
# project modules (see the module docstring).
SRC = Path(__file__).resolve().parents[1] / "src" / "organize_music"


def _is_silent_handler(node: ast.ExceptHandler) -> bool:
    """True when an ``except`` handler's body is a single ``pass`` or ``...``."""
    stmts = node.body
    if len(stmts) != 1:
        return False
    stmt = stmts[0]
    if isinstance(stmt, ast.Pass):
        return True
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    )


def scan_silent_excepts(source: str, path: str | Path) -> list[str]:
    """Parse ``source`` and return 'path:line' for each silent ``except``.

    Scans a source string (not a file), so synthetic snippets need no files on
    disk.  ``ast.walk`` visits nested ``try`` blocks too, so handlers inside
    other handlers' bodies are found as well.
    """
    tree = ast.parse(source)
    label = str(path)
    return [
        f"{label}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler) and _is_silent_handler(node)
    ]


def scan_tree(root: Path) -> list[str]:
    """Scan every ``*.py`` under ``root``; return all silent-except 'path:line'."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        found.extend(
            scan_silent_excepts(
                path.read_text(encoding="utf-8"),
                path.relative_to(root).as_posix(),
            )
        )
    return found


def test_scan_flags_pass_only_handler() -> None:
    source = "def demo():\n    try:\n        do_work()\n    except ValueError:\n        pass\n"
    hits = scan_silent_excepts(source, "snippet.py")
    assert hits == ["snippet.py:4"], hits


def test_scan_flags_ellipsis_only_handler() -> None:
    source = "def demo():\n    try:\n        do_work()\n    except OSError:\n        ...\n"
    hits = scan_silent_excepts(source, "snippet.py")
    assert hits == ["snippet.py:4"], hits


def test_scan_ignores_handlers_with_real_work() -> None:
    # A handler that logs (real work) before a ``pass`` is not silent: it must
    # NOT be flagged.  This pins the precision of the scan against the two
    # flagging tests above.
    source = (
        "def demo():\n"
        "    try:\n"
        "        do_work()\n"
        "    except ValueError:\n"
        "        log.warning('swallowed')\n"
        "        pass\n"
    )
    hits = scan_silent_excepts(source, "snippet.py")
    assert hits == [], hits


def test_src_has_no_silent_except() -> None:
    violations = scan_tree(SRC)
    assert not violations, (
        "silent except handler(s) (body of only ``pass`` or ``...``) in "
        "src/organize_music (PLAN §8: no error is silently swallowed):\n" + "\n".join(violations)
    )
