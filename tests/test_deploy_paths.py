"""The rule that decides whether a tested commit is deployed.

The Deploy workflow runs after every Tests run on main, and Tests runs
for any change outside its documentation list, so without a rule a
merge that changed only a workflow or a test built a new image and
rolled out a new revision with the same app code. scripts/deploy_paths.py
holds the rule; the workflow's changes job runs it.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy_paths.py"
sys.path.insert(0, str(ROOT / "scripts"))

import deploy_paths  # noqa: E402


@pytest.mark.parametrize(
    "path",
    [
        "app/main.py",
        "app/services/grocery_files.py",
        "app/data/store_daily_metrics.parquet",
        "Dockerfile",
        "requirements.txt",
        "requirements-dev.txt",
        "openapi.json",
        ".github/workflows/deploy.yml",
    ],
)
def test_a_change_to_what_the_service_runs_is_deployed(path):
    assert deploy_paths.needs_deploy([path])


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/test.yml",
        ".github/audit-allowlist.txt",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "README.md",
        "docs/deploy.md",
        "tests/test_health.py",
        "scripts/export_openapi.py",
        "scripts/deploy_paths.py",
        "mypy.ini",
        "ruff.toml",
        "docker-compose.smoke.yml",
        # Near misses: the rule matches whole names, not prefixes.
        "application/main.py",
        "docs/Dockerfile",
        "tests/app/main.py",
        "openapi.json.bak",
        ".github/workflows/deploy.yml.disabled",
    ],
)
def test_a_change_to_anything_else_is_not_deployed(path):
    assert not deploy_paths.needs_deploy([path])


def test_one_deployed_file_among_others_is_enough():
    assert deploy_paths.needs_deploy(["CHANGELOG.md", "tests/test_health.py", "app/main.py"])


def test_the_merge_that_changed_only_ci_and_docs_is_not_deployed():
    """Pull request 45 changed these three files and started a deploy."""
    changed = [".github/workflows/test.yml", "CHANGELOG.md", "CONTRIBUTING.md"]
    assert not deploy_paths.needs_deploy(changed)


def test_no_changed_files_is_not_deployed():
    assert not deploy_paths.needs_deploy([])
    assert not deploy_paths.needs_deploy(["", "  "])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


def _commit(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"change {path}")


def _run(repo: Path, event: str) -> str:
    output = repo.parent / "github_output.txt"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=repo, capture_output=True, text=True,
        env={"PATH": os.environ["PATH"], "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
             "EVENT_NAME": event, "GITHUB_OUTPUT": str(output)},
    )
    assert result.returncode == 0, result.stderr
    return output.read_text(encoding="utf-8").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "-q")
    _commit(folder, "app/main.py", "first\n")
    return folder


def test_the_script_reads_the_last_commit_of_a_tested_push(repo):
    _commit(repo, "tests/test_health.py", "a test\n")
    assert _run(repo, "workflow_run") == "deploy=false"
    _commit(repo, "app/main.py", "second\n")
    assert _run(repo, "workflow_run") == "deploy=true"


def test_a_manual_run_always_deploys(repo):
    _commit(repo, "CHANGELOG.md", "notes\n")
    assert _run(repo, "workflow_dispatch") == "deploy=true"


def test_a_commit_with_no_parent_to_compare_is_deployed(repo):
    """Nothing says what changed, so the safe answer is to deploy."""
    assert _run(repo, "workflow_run") == "deploy=true"
