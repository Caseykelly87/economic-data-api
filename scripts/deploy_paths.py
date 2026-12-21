"""Say whether the tested commit should be deployed.

Usage, from the repository root, in the Deploy workflow's changes job:

    python3 scripts/deploy_paths.py

The Deploy workflow runs after every Tests run on main, and Tests runs
for every change outside its documentation list. A merge that changes
only a workflow, a test or a script would then build a new image and
roll out a new Cloud Run revision with the same app code. This script
lists the files the checked-out commit changed against its first parent
(for a merged pull request, everything the pull request changed) and
writes ``deploy=true`` to GITHUB_OUTPUT when one of them is part of
what the service runs or of how it is deployed, ``deploy=false``
otherwise.

A run started by hand (EVENT_NAME=workflow_dispatch) always deploys:
that is the way to deploy anything the rule leaves out. So does a
commit whose parent cannot be read, because nothing then says what
changed. A push of several commits is judged on its last commit only.

Only the standard library is used: the job installs nothing.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterable

# What a deploy ships or how it ships it: the app package, the image
# definition, the dependency pins, the published OpenAPI document and
# the Deploy workflow itself.
DEPLOYED_FOLDERS = ("app/",)
DEPLOYED_FILES = frozenset({
    "Dockerfile",
    "requirements.txt",
    "requirements-dev.txt",
    "openapi.json",
    ".github/workflows/deploy.yml",
})


def needs_deploy(paths: Iterable[str]) -> bool:
    """True when any changed path is one a deploy would ship."""
    for raw in paths:
        path = raw.strip()
        if path in DEPLOYED_FILES or path.startswith(DEPLOYED_FOLDERS):
            return True
    return False


def changed_paths() -> list[str] | None:
    """The files HEAD changed against its first parent, or None when the
    parent cannot be read (a first commit, or a checkout of one commit)."""
    result = subprocess.run(
        ["git", "diff", "--name-only", "HEAD^1", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line.strip()]


def decide(event: str) -> bool:
    if event == "workflow_dispatch":
        print("Started by hand: deploying whatever changed.")
        return True
    paths = changed_paths()
    if paths is None:
        print("The commit's parent cannot be read: deploying.")
        return True
    print("Changed files:")
    for path in paths:
        print(f"  {path}")
    deploy = needs_deploy(paths)
    if not deploy:
        print("None of them is part of what a deploy ships. To deploy anyway, "
              "run the Deploy workflow by hand on main.")
    return deploy


def main() -> int:
    deploy = decide(os.environ.get("EVENT_NAME", ""))
    line = f"deploy={'true' if deploy else 'false'}"
    print(line)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
