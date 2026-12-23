"""Tests for the GitHub Actions CI workflow (.github/workflows/ci.yml).

PyYAML parses the bare YAML key ``on`` as the boolean ``True``, so the
triggers mapping is read as ``workflow[True]`` (and never via the string
"on").
"""

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"


def _load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # PyYAML turns the bare key ``on`` into boolean True.
    triggers = workflow.get(True, workflow.get("on"))
    assert isinstance(triggers, dict), "workflow has no triggers mapping"
    return triggers


def _jobs(workflow: dict) -> dict:
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict), "expected a jobs mapping"
    return jobs


def _job(workflow: dict) -> dict:
    return _jobs(workflow)["quality-gate"]


def _audit_job(workflow: dict) -> dict:
    jobs = _jobs(workflow)
    assert "audit" in jobs, "ci.yml has no 'audit' job"
    return jobs["audit"]


def _audit_runs(workflow: dict) -> list[str]:
    """Run commands of every step that has a ``run`` key, in order."""
    return [step.get("run", "") for step in _audit_job(workflow)["steps"] if "run" in step]


def _runs(workflow: dict) -> list[str]:
    """Run commands of every step that has a ``run`` key, in order."""
    return [step.get("run", "") for step in _job(workflow)["steps"] if "run" in step]


def test_ci_workflow_runs_on_pull_request_to_main() -> None:
    workflow = _load()
    triggers = _triggers(workflow)
    pull_request = triggers.get("pull_request")
    assert pull_request is not None, "missing pull_request trigger"
    assert pull_request.get("branches") == ["main"]
    assert pull_request.get("types") == ["opened", "synchronize", "reopened"]
    push = triggers.get("push")
    assert push is not None, "missing push trigger"
    assert push.get("branches") == ["main"]
    raw = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request_target" not in raw


def test_ci_workflow_runs_quality_gate_steps() -> None:
    workflow = _load()
    job = _job(workflow)
    actions = [step.get("uses", "") for step in job["steps"] if "uses" in step]
    assert any(action.startswith("actions/checkout@") for action in actions)
    runs = _runs(workflow)
    assert any("-e '.[dev]'" in run for run in runs), "no editable dev install"
    assert any("requirements-dev.txt" in run for run in runs)
    assert any("pip wheel" in run for run in runs), "no wheel build step"
    all_runs = "\n".join(runs)
    assert "ruff check ." in all_runs
    assert "ruff format --check ." in all_runs
    assert "pytest" in all_runs


def test_ci_workflow_uses_python_3_12() -> None:
    workflow = _load()
    job = _job(workflow)
    setups = [
        step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python@")
    ]
    assert setups, "no actions/setup-python step"
    for step in setups:
        assert step.get("with", {}).get("python-version") == "3.12"
        assert step.get("with", {}).get("cache") == "pip"
        assert "pyproject.toml" in step["with"].get("cache-dependency-path", "")
        assert "requirements-dev.txt" in step["with"].get("cache-dependency-path", "")


def test_ci_workflow_permissions_are_read_only() -> None:
    workflow = _load()
    permissions = workflow.get("permissions")
    assert permissions == {"contents": "read"}
    raw = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in raw, "workflow must not reference secrets"


def test_ci_workflow_enforces_80_percent_coverage() -> None:
    workflow = _load()
    runs = _runs(workflow)
    pytest_runs = [run for run in runs if "pytest" in run]
    assert pytest_runs, "no pytest step"
    assert any("--cov-fail-under=80" in run for run in pytest_runs)


def test_ci_runs_tracer_e2e() -> None:
    """The quality-gate job runs scripts/tracer_e2e.sh after the Tests step.

    The tracer starts the real server and kills it mid-rename, so a server
    that cannot start (or whose crash recovery is broken) fails the build
    instead of leaving CI green (organize_music-5rk).
    """
    workflow = _load()
    steps = _job(workflow)["steps"]
    runs = [step.get("run", "") for step in steps]
    tracer_idx = [i for i, run in enumerate(runs) if "scripts/tracer_e2e.sh" in run]
    assert tracer_idx, "no step runs scripts/tracer_e2e.sh"
    tests_idx = [i for i, run in enumerate(runs) if "pytest" in run]
    assert tests_idx, "no pytest (Tests) step"
    assert tracer_idx[0] > tests_idx[0], "the Tracer E2E step must come after the Tests step"


def test_ci_has_audit_job_running_pip_audit_strict() -> None:
    workflow = _load()
    job = _audit_job(workflow)
    assert job.get("runs-on") == "ubuntu-latest"
    setups = [
        step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python@")
    ]
    assert setups, "audit job has no actions/setup-python step"
    assert all(step.get("with", {}).get("python-version") == "3.12" for step in setups)
    runs = _audit_runs(workflow)
    assert any("pip-audit --strict" in run for run in runs), (
        "audit job must run 'pip-audit --strict'"
    )


def test_audit_job_excludes_local_project_from_audit() -> None:
    workflow = _load()
    runs = _audit_runs(workflow)
    freeze_runs = [run for run in runs if "pip freeze --exclude-editable" in run]
    assert freeze_runs, (
        "audit job must freeze the installed environment, excluding editable installs"
    )
    audit_runs = [run for run in runs if "pip-audit --strict" in run]
    assert audit_runs, "audit job does not run pip-audit"
    freeze_idx = next(i for i, run in enumerate(runs) if "pip freeze --exclude-editable" in run)
    audit_idx = next(i for i, run in enumerate(runs) if "pip-audit --strict" in run)
    assert audit_idx >= freeze_idx, (
        "the pip-audit run must come after the pip freeze that excludes editable installs"
    )
    for run in audit_runs:
        assert "-r" in run and "audit-reqs.txt" in run, (
            "pip-audit must audit the frozen file, not the editable project"
        )


def test_audit_job_does_not_combine_strict_with_skip_editable() -> None:
    workflow = _load()
    for run in _audit_runs(workflow):
        assert not ("--strict" in run and "--skip-editable" in run), (
            "'pip-audit --strict --skip-editable' can never pass: --strict turns any "
            "skipped distribution into a failure"
        )


def test_audit_job_installs_project_before_auditing() -> None:
    workflow = _load()
    runs = _audit_runs(workflow)
    install_idx = [i for i, run in enumerate(runs) if "-e '.[dev]'" in run]
    audit_idx = [i for i, run in enumerate(runs) if "pip-audit --strict" in run]
    assert install_idx, "audit job does not install the project (editable dev install)"
    assert audit_idx, "audit job does not run pip-audit"
    assert min(install_idx) < min(audit_idx), (
        "the project install must come before the pip-audit run"
    )
    pip_audit_install_idx = [i for i, run in enumerate(runs) if "pip install pip-audit" in run]
    assert pip_audit_install_idx, "audit job does not install pip-audit"
    assert min(pip_audit_install_idx) < min(audit_idx), (
        "pip-audit must be installed before it is run"
    )
