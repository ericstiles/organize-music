"""Tests for the shared mount-point predicates (``organize_music.mount``).

Both the web confirm gate and the ``serve`` startup recovery build on
``os.path.ismount``; the policy predicate (PLAN §6.4 "Startup") combines the
primitive with the config flag that declares ``library_mount`` the mount
point of a real filesystem — the distinguishing signal between "a configured
mount point that is currently unmounted" and "a dev layout, a plain
directory".
"""

from pathlib import Path

import pytest

from organize_music import mount


def test_is_mount_point_follows_os_ismount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "mounted"
    marker.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setattr("os.path.ismount", lambda path: str(path) == str(marker))
    assert mount.is_mount_point(marker) is True
    assert mount.is_mount_point(plain) is False


@pytest.mark.parametrize(
    ("declared", "mounted", "expected"),
    [
        # A configured mount point that is currently unmounted: gate.
        (True, False, True),
        # A declared mount point that is mounted: no gate.
        (True, True, False),
        # A dev layout (flag off, a plain directory): no gate.
        (False, False, False),
        # A real mount point the owner did not declare: no gate.
        (False, True, False),
    ],
)
def test_unmounted_mount_point(
    declared: bool, mounted: bool, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("os.path.ismount", lambda path: mounted)
    assert mount.unmounted_mount_point(Path("/media/x/Extreme"), declared) is expected
