"""Export every /summary/* response the portal needs as snapshot files.

Usage, from the repository root with requirements.txt and
requirements-dev.txt installed:

    python scripts/export_summary_snapshots.py --out <folder>
    python scripts/export_summary_snapshots.py --out <folder> --check
    python scripts/export_summary_snapshots.py --out <folder> --base-url http://localhost:8000

Without --base-url the app runs in this process on its bundled files
(the frozen window 2024-01-01 to 2025-12-31): DATABASE_URL and the
*_PATH settings are ignored, so the result never depends on a .env file
or a database. With --base-url the same requests go to a running API.

Requests: /summary/dashboard, /summary/stores, /summary/stores/{id} for
every store in /summary/stores, /summary/departments,
/summary/departments/{id} for every department in /summary/departments,
and /summary/exceptions, all with their default parameters (what the
portal asks for).

Each response is written without its envelope, the ``freshness`` block,
``served_from`` and ``data_through``: those say which source answered,
how far it reaches and when, so a
snapshot taken from the files and one taken from a database holding the
same data are byte-identical. Files are UTF-8 JSON with sorted keys,
two-space indents, floats as the API writes them and a final newline.
<folder>/manifest.json lists every file with its request, size and
SHA-256, and the store and department ids. The script owns
<folder>/summary/ and <folder>/manifest.json and replaces both on every
run; nothing else in <folder> is touched.

--check writes nothing: it exports to a temporary folder and exits 1 if
the manifest differs from <folder>/manifest.json, or if a file listed
there is missing or does not match its SHA-256.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FORMAT = 1
ENVELOPE = ("freshness", "served_from", "data_through")
MANIFEST = "manifest.json"
SUMMARY_DIR = "summary"

Fetch = Callable[[str], dict[str, Any]]


def in_process() -> Fetch:
    """Requests against the app on its bundled files."""
    from fastapi.testclient import TestClient

    from app.core.config import GROCERY_FILES, Settings, settings
    from app.main import app
    from app.services import grocery_source, response_cache

    settings.DATABASE_URL = None
    settings.GROCERY_FIXTURES_DIR = Settings.model_fields["GROCERY_FIXTURES_DIR"].default
    for spec in GROCERY_FILES.values():
        setattr(settings, spec.setting, None)
    grocery_source.reset()
    response_cache.clear()
    client = TestClient(app)

    def fetch(path: str) -> dict[str, Any]:
        resp = client.get(path)
        if resp.status_code != 200:
            raise SystemExit(f"{path}: status {resp.status_code}")
        body: dict[str, Any] = resp.json()
        return body

    return fetch


def over_http(base_url: str) -> Fetch:
    def fetch(path: str) -> dict[str, Any]:
        with urllib.request.urlopen(base_url.rstrip("/") + path, timeout=60) as resp:
            body: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
        return body

    return fetch


def render(body: dict[str, Any]) -> bytes:
    figures = {k: v for k, v in body.items() if k not in ENVELOPE}
    return (json.dumps(figures, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def export(fetch: Fetch, out: Path) -> dict[str, Any]:
    """Write the snapshot files and the manifest to ``out``; return the manifest."""
    responses: dict[str, dict[str, Any]] = {}

    def get(path: str) -> dict[str, Any]:
        responses[path] = fetch(path)
        return responses[path]

    get("/summary/dashboard")
    store_ids = sorted(s["store_id"] for s in get("/summary/stores")["stores"])
    for store_id in store_ids:
        get(f"/summary/stores/{store_id}")
    department_ids = sorted(
        d["department_id"] for d in get("/summary/departments")["departments"]
    )
    for department_id in department_ids:
        get(f"/summary/departments/{department_id}")
    get("/summary/exceptions")

    shutil.rmtree(out / SUMMARY_DIR, ignore_errors=True)
    files = []
    for request, body in sorted(responses.items()):
        relative = request.lstrip("/") + ".json"
        data = render(body)
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        files.append({
            "path": relative,
            "request": request,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    window = responses["/summary/dashboard"]["window"]
    manifest = {
        "format": FORMAT,
        "description": "Responses of the API's /summary/* endpoints without freshness and "
        "served_from, written by scripts/export_summary_snapshots.py in economic-data-api.",
        "data_window": window,
        "store_ids": store_ids,
        "department_ids": department_ids,
        "files": files,
    }
    (out / MANIFEST).write_bytes(render(manifest))
    return manifest


def check(fetch: Fetch, folder: Path) -> list[str]:
    """Problems with ``folder`` against a fresh export; empty when it matches."""
    problems: list[str] = []
    committed_path = folder / MANIFEST
    if not committed_path.is_file():
        return [f"{committed_path} is missing"]
    committed = json.loads(committed_path.read_text(encoding="utf-8"))
    for entry in committed.get("files", []):
        target = folder / entry["path"]
        if not target.is_file():
            problems.append(f"{entry['path']} is missing")
        elif hashlib.sha256(target.read_bytes()).hexdigest() != entry["sha256"]:
            problems.append(f"{entry['path']} does not match its SHA-256 in the manifest")
    with tempfile.TemporaryDirectory() as scratch:
        fresh = export(fetch, Path(scratch))
    if fresh != committed:
        fresh_files = {f["path"]: f["sha256"] for f in fresh["files"]}
        old_files = {f["path"]: f["sha256"] for f in committed.get("files", [])}
        changed = sorted(p for p in fresh_files.keys() | old_files.keys()
                         if fresh_files.get(p) != old_files.get(p))
        problems.append("the manifest differs from a fresh export"
                        + (f": {', '.join(changed)}" if changed else ""))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the /summary/* snapshots.")
    parser.add_argument("--out", type=Path, required=True, help="snapshot folder")
    parser.add_argument("--base-url", help="read from a running API instead of the bundled files")
    parser.add_argument("--check", action="store_true", help="compare instead of writing")
    args = parser.parse_args(argv)
    fetch = over_http(args.base_url) if args.base_url else in_process()
    if args.check:
        problems = check(fetch, args.out)
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(f"{args.out / MANIFEST} matches a fresh export")
        return 1 if problems else 0
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = export(fetch, args.out)
    print(f"wrote {len(manifest['files'])} files and {MANIFEST} to {args.out}")
    return 0


if __name__ == "__main__":
    # The app logs every request it answers; on the command line only
    # errors are wanted. Set before the app is imported, and only here, so
    # importing this module (the tests do) changes nothing.
    os.environ.setdefault("LOG_LEVEL", "ERROR")
    sys.exit(main())
