"""Enforce the repo's file-size limit: the ``cap`` from the File limit block
of ``AGENTS_LOCAL.md``, read via ``scripts/file_limit_config.py``."""

import importlib.util
import pathlib
import types

from organize_music import __file__ as package_file

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = pathlib.Path(package_file).parent

_spec = importlib.util.spec_from_file_location(
    "file_limit_config", REPO_ROOT / "scripts" / "file_limit_config.py"
)
assert _spec is not None and _spec.loader is not None
file_limit_config: types.ModuleType = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(file_limit_config)


def test_every_source_file_stays_under_the_line_limit() -> None:
    cap = file_limit_config.load(REPO_ROOT).cap
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > cap:
            offenders.append((path.relative_to(SRC.parent), lines))
    assert not offenders, (
        f"{len(offenders)} source file(s) exceed the {cap}-line limit:\n"
        + "\n".join(f"  {rel}: {lines} lines" for rel, lines in offenders)
    )
