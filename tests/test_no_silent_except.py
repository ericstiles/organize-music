"""Guard: no silent ``except`` handlers in src/ (PLAN §8, P2-2).

An ``except`` clause whose body is only ``pass`` or ``...`` swallows the
failure without a log line, a response or a re-raise; PLAN §8 requires every
error to be logged, so such a body is a regression.  This test AST-scans
``src/organize_music`` and fails, listing ``file:line`` for each, when one
appears.
"""

from __future__ import annotations

import ast
from pathlib import Path

from organize_music import __file__ as package_file

SRC = Path(package_file).parent  # src/organize_music


def _is_silent(stmt: ast.stmt) -> bool:
    """True for a bare ``pass`` or the ``...`` placeholder statement."""
    if isinstance(stmt, ast.Pass):
        return True
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is ...
    )


def _silent_violations(path: Path, root: Path = SRC) -> list[str]:
    """``file:line`` for every ``except`` handler whose body is only ``pass``/``...``."""
    rel = path.relative_to(root).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler) or not node.body:
            continue
        if all(_is_silent(stmt) for stmt in node.body):
            out.append(f"{rel}:{node.lineno}")
    return out


def _all_violations() -> list[str]:
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        found.extend(_silent_violations(path))
    return found


def test_no_silent_except_handlers_in_src() -> None:
    violations = _all_violations()
    assert not violations, (
        "silent except handler(s) (a body of only ``pass`` or ``...``) found:\n"
        + "\n".join(violations)
    )


def test_scanner_flags_a_pass_body(tmp_path: Path) -> None:
    snippet = tmp_path / "pass_body.py"
    snippet.write_text(
        "def f():\n    try:\n        return 1\n    except ValueError:\n        pass\n",
        encoding="utf-8",
    )
    assert _silent_violations(snippet, tmp_path) == ["pass_body.py:4"]


def test_scanner_flags_an_ellipsis_body(tmp_path: Path) -> None:
    snippet = tmp_path / "ellipsis_body.py"
    snippet.write_text(
        "async def f():\n    try:\n        await object()\n    except OSError:\n        ...\n",
        encoding="utf-8",
    )
    assert _silent_violations(snippet, tmp_path) == ["ellipsis_body.py:4"]


def test_scanner_ignores_a_re_raising_body(tmp_path: Path) -> None:
    snippet = tmp_path / "reraise.py"
    snippet.write_text(
        "def f():\n    try:\n        return 1\n    except ValueError:\n        raise\n",
        encoding="utf-8",
    )
    assert _silent_violations(snippet, tmp_path) == []


def test_scanner_ignores_a_logged_body(tmp_path: Path) -> None:
    snippet = tmp_path / "logged.py"
    snippet.write_text(
        "import logging\n"
        "log = logging.getLogger(__name__)\n"
        "\n"
        "\n"
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except ValueError:\n"
        '        log.exception("swallowed")\n',
        encoding="utf-8",
    )
    assert _silent_violations(snippet, tmp_path) == []


def test_scanner_ignores_a_body_with_any_real_statement(tmp_path: Path) -> None:
    snippet = tmp_path / "mixed.py"
    snippet.write_text(
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except ValueError:\n"
        "        pass\n"
        "        raise\n",
        encoding="utf-8",
    )
    assert _silent_violations(snippet, tmp_path) == []
