"""Import boundary (P5-1): contain the low-level tag libraries to two modules.

``mediafile`` and ``mutagen`` reach into raw tag bytes.  The package's metadata
surface is deliberately narrow: ``tag_reader.py`` is the only place that reads
tags (read-only) and ``tags/writer.py`` is the only place that writes them.  No
other module may import either library, so that raw tag I/O cannot leak into the
rest of the tool.  This test parses every module under ``src/organize_music``
with :mod:`ast` and fails, listing ``file:lineno``, when the boundary is
violated.  (Test files import these libraries for setup and are not scanned.)
"""

from __future__ import annotations

import ast
from pathlib import Path

from organize_music import __file__ as package_file

SRC = Path(package_file).parent  # src/organize_music


def _node_modules(node: ast.AST) -> list[str]:
    """Top-level module names a single import statement pulls in."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module]
    return []


def _importers_of(package: str) -> list[tuple[str, int]]:
    """``(relpath, lineno)`` for every module under SRC importing ``package``."""
    out: list[tuple[str, int]] = []
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(SRC).as_posix()
        for node in ast.walk(tree):
            for name in _node_modules(node):
                if name == package or name.startswith(package + "."):
                    out.append((rel, node.lineno))
    return out


def test_mediafile_imported_only_by_tags_writer() -> None:
    importers = _importers_of("mediafile")
    rels = sorted({rel for rel, _ in importers})
    assert rels == ["tags/writer.py"], (
        "only tags/writer.py may import mediafile; found:\n"
        + "\n".join(f"{rel}:{line}" for rel, line in importers)
    )


def test_mutagen_imported_only_by_tag_reader_and_writer() -> None:
    importers = _importers_of("mutagen")
    rels = sorted({rel for rel, _ in importers})
    assert rels == ["tag_reader.py", "tags/writer.py"], (
        "only tag_reader.py and tags/writer.py may import mutagen; found:\n"
        + "\n".join(f"{rel}:{line}" for rel, line in importers)
    )
