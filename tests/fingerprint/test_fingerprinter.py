"""Tests for the fpcalc-backed Chromaprint fingerprinter (hpg).

``fpcalc`` is not installed in the dev environment, so every test fakes
it with a small shell script on a temp ``PATH`` (or pointed at via
``fpcalc_path``).  The input is a real temp file with arbitrary
bytes: the fake never decodes audio, so the bytes need not be valid.

The fake scripts must be *executable*.  Pytest's tmp base is ``/tmp``
on most systems, but sandboxes sometimes mount it ``noexec`` (files
there cannot be executed and even ``shutil.which`` reports them as
absent).  The :func:`exec_base` fixture therefore probes the tmp base
and, when it cannot execute files, falls back to a uniquely named
directory at the filesystem root (outside the repo, removed at session
end).
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from organize_music.fingerprint import fingerprint, fingerprinter

# Known payload the successful fakes emit.
FAKE_FINGERPRINT = "AAECAwQFBgcICQoL"
FAKE_DURATION = 150.25


@pytest.fixture(scope="session")
def exec_base(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A base dir whose files can be executed (noexec-tolerant)."""
    candidates: list[Path] = [
        tmp_path_factory.getbasetemp(),
        Path("/") / f".organize-music-fpcalc-fakes-{os.getpid()}",
    ]
    for index, base in enumerate(candidates):
        base.mkdir(parents=True, exist_ok=True)
        probe = base / "exec-probe.sh"
        probe.write_text("#!/bin/sh\nexit 0\n")
        probe.chmod(0o755)
        try:
            subprocess.run([str(probe)], capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            probe.unlink(missing_ok=True)
            continue
        probe.unlink(missing_ok=True)
        yield base
        # The fallback lives outside pytest's tmp tree: remove it itself.
        if index:
            shutil.rmtree(base, ignore_errors=True)
        return
    pytest.fail("no executable temp base found (noexec mount?)")


def _track(tmp_path: Path, ext: str = "mp3") -> Path:
    """A real temp file with arbitrary bytes (fpcalc is faked)."""
    track = tmp_path / f"track.{ext}"
    track.write_bytes(b"not-real-audio-bytes" * 64)
    return track


def _payload(fingerprint_value: str, duration: float, meta_shape: str = "file") -> str:
    """A real-shape fpcalc --json payload.

    Real fpcalc reports the duration as ``meta.file.length`` (seconds);
    ``meta_shape="top"`` uses the documented ``meta.duration`` spelling
    instead, which the parser must accept as well.
    """
    file_meta = {
        "name": "track.mp3",
        "size": 2048,
        "length": duration,
        "artist": "",
        "albumartist": "",
        "album": "",
        "title": "",
        "track": "",
        "genre": "",
    }
    meta = {"file": file_meta} if meta_shape == "file" else {"duration": duration}
    return json.dumps({"meta": meta, "fingerprint": fingerprint_value})


def _fake_fpcalc(bin_dir: Path, lines: list[str], name: str = "fpcalc") -> Path:
    """Write an executable shell script named ``name`` into ``bin_dir``."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / name
    script.write_text("#!/bin/sh\n" + "\n".join(lines) + "\n")
    script.chmod(0o755)
    return script


def _on_path(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])


def test_fingerprint_parses_fpcalc_json(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-json"
    args_file = bin_dir / "args.txt"
    _fake_fpcalc(
        bin_dir,
        [
            f'printf \'%s\\n\' "$@" > "{args_file}"',
            f"printf '%s' '{_payload(FAKE_FINGERPRINT, FAKE_DURATION)}'",
        ],
    )
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (FAKE_FINGERPRINT, FAKE_DURATION)
    # Uppercase extensions are normalised before the audio check.
    assert fingerprint(track, "MP3") == (FAKE_FINGERPRINT, FAKE_DURATION)
    # The binary is invoked exactly as: fpcalc --json <file>
    assert args_file.read_text().splitlines() == ["--json", str(track)]


def test_fingerprint_returns_none_when_fpcalc_missing(tmp_path: Path) -> None:
    track = _track(tmp_path)
    missing = tmp_path / "definitely-not-here"
    assert fingerprint(track, "mp3", fpcalc_path=str(missing)) == (None, None)


def test_fingerprint_returns_none_on_nonzero_exit(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-nonzero"
    _fake_fpcalc(bin_dir, ["exit 3"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_ignores_non_audio_ext(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"\xff\xd8\xff\xe0jpeg-ish-bytes")
    sentinel = tmp_path / "fpcalc-was-called"
    bin_dir = exec_base / "bin-noaudio"
    _fake_fpcalc(
        bin_dir,
        [
            f'touch "{sentinel}"',
            f"printf '%s' '{_payload(FAKE_FINGERPRINT, FAKE_DURATION)}'",
        ],
    )
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(cover, "jpg") == (None, None)
    assert not sentinel.exists()  # fpcalc was never invoked


def test_fingerprint_returns_none_on_malformed_json(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-malformed"
    _fake_fpcalc(bin_dir, ["printf '%s' 'not json at all'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_returns_none_on_timeout(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-timeout"
    _fake_fpcalc(bin_dir, ["sleep 5"])
    _on_path(bin_dir, monkeypatch)
    monkeypatch.setattr(fingerprinter, "_TIMEOUT_S", 0.5)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_parses_documented_meta_duration_shape(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-docshape"
    _fake_fpcalc(
        bin_dir,
        [f"printf '%s' '{_payload(FAKE_FINGERPRINT, FAKE_DURATION, meta_shape='top')}'"],
    )
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "flac") == (FAKE_FINGERPRINT, FAKE_DURATION)


def test_fingerprint_returns_none_on_non_dict_json(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-nondict"
    _fake_fpcalc(bin_dir, ["printf '%s' '[1, 2, 3]'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_returns_none_on_empty_fingerprint(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-emptyfp"
    payload = _payload(FAKE_FINGERPRINT, FAKE_DURATION)
    payload = payload.replace(FAKE_FINGERPRINT, "")
    _fake_fpcalc(bin_dir, [f"printf '%s' '{payload}'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_invalid_base64_returns_none(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fingerprint field that is not valid base64 degrades to (None, None)."""
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-badbase64"
    _fake_fpcalc(bin_dir, [f"printf '%s' '{_payload('!!!not-base64!!!', FAKE_DURATION)}'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_rejects_length_1_mod_4(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All-valid characters but 4k+1 length is not base64: (None, None)."""
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-lenmod4"
    _fake_fpcalc(bin_dir, [f"printf '%s' '{_payload('AAAAA', FAKE_DURATION)}'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (None, None)


def test_fingerprint_keeps_real_shaped_urlsafe_fingerprint(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real fpcalc emits URL-safe base64 without padding: it is kept."""
    track = _track(tmp_path)
    # 61 bytes of 0xFB: 82 URL-safe chars (2 mod 4, no '=' padding) of
    # '-', '_' and 'v' — the exact shape of a real fpcalc -json field.
    real = base64.urlsafe_b64encode(b"\xfb" * 61).rstrip(b"=").decode()
    bin_dir = exec_base / "bin-realshape"
    _fake_fpcalc(bin_dir, [f"printf '%s' '{_payload(real, FAKE_DURATION)}'"])
    _on_path(bin_dir, monkeypatch)
    assert fingerprint(track, "mp3") == (real, FAKE_DURATION)


def test_fingerprint_keeps_fingerprint_when_duration_absent(
    tmp_path: Path, exec_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = _track(tmp_path)
    bin_dir = exec_base / "bin-noduration"
    payload = json.dumps({"meta": {"file": {"name": "x"}}, "fingerprint": FAKE_FINGERPRINT})
    _fake_fpcalc(bin_dir, [f"printf '%s' '{payload}'"])
    _on_path(bin_dir, monkeypatch)
    # A usable fingerprint without a duration is kept (duration is None).
    assert fingerprint(track, "mp3") == (FAKE_FINGERPRINT, None)


def test_fingerprint_propagates_oserror_for_missing_file(tmp_path: Path) -> None:
    """A file that does not exist is a real error, not a quiet skip."""
    gone = tmp_path / "gone.mp3"
    with pytest.raises(FileNotFoundError):
        fingerprint(gone, "mp3")


def test_fingerprint_propagates_oserror_for_unreadable_file(tmp_path: Path) -> None:
    """A file that cannot be opened propagates OSError (mirrors audio_hash)."""
    if os.geteuid() == 0:
        pytest.skip("root bypasses file modes; chmod 0o000 stays readable")
    track = _track(tmp_path)
    track.chmod(0o000)
    try:
        with pytest.raises(PermissionError):
            fingerprint(track, "mp3")
    finally:
        track.chmod(0o644)
