"""scripts/export_summary_snapshots.py: every /summary/* response the
portal needs, without the envelope, in files that are the same on every
run, with a manifest of SHA-256s."""
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import response_cache

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "export_summary_snapshots.py"
SPEC = importlib.util.spec_from_file_location("export_summary_snapshots", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
snapshots = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(snapshots)


# Every response the export requests, computed once for this module. The
# tests here are about the export (which requests, what is written, the
# manifest, --check), not about the summaries, which the summary and
# parity tests cover; and the answers on the bundled files do not change
# between calls (the command-line test below runs the script twice in
# fresh processes and compares the bytes).
_ANSWERS: dict[str, dict] = {}


@pytest.fixture
def fetch(client):
    response_cache.clear()

    def get(path):
        if path not in _ANSWERS:
            resp = client.get(path)
            assert resp.status_code == 200, resp.text
            _ANSWERS[path] = resp.json()
        return _ANSWERS[path]

    return get


def test_every_portal_request_is_written_once_with_ids_from_the_data(fetch, tmp_path):
    manifest = snapshots.export(fetch, tmp_path)
    stores = fetch("/summary/stores")["stores"]
    departments = fetch("/summary/departments")["departments"]
    assert manifest["store_ids"] == [s["store_id"] for s in stores]
    assert manifest["department_ids"] == [d["department_id"] for d in departments]
    requests = sorted(f["request"] for f in manifest["files"])
    assert requests == sorted([
        "/summary/dashboard", "/summary/stores", "/summary/departments", "/summary/exceptions",
        *[f"/summary/stores/{s}" for s in manifest["store_ids"]],
        *[f"/summary/departments/{d}" for d in manifest["department_ids"]],
    ])
    assert manifest["data_window"] == fetch("/summary/dashboard")["window"]


def test_each_file_is_the_response_without_its_envelope(fetch, tmp_path):
    manifest = snapshots.export(fetch, tmp_path)
    for entry in manifest["files"]:
        data = (tmp_path / entry["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
        assert len(data) == entry["bytes"]
        body = fetch(entry["request"])
        envelope = {"freshness", "served_from", "data_through"}
        assert set(body) - set(json.loads(data)) == envelope
        assert json.loads(data) == {k: v for k, v in body.items() if k not in envelope}
        assert data.endswith(b"\n") and b"\r\n" not in data


def test_the_export_owns_only_its_files(fetch, tmp_path):
    (tmp_path / "keep.txt").write_text("not ours", encoding="utf-8")
    stale = tmp_path / "summary" / "stores" / "999.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")
    snapshots.export(fetch, tmp_path)
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "not ours"
    assert not stale.exists()


def test_check_passes_on_a_fresh_export_and_names_a_changed_file(fetch, tmp_path):
    manifest = snapshots.export(fetch, tmp_path)
    assert snapshots.check(fetch, tmp_path) == []
    first = tmp_path / manifest["files"][0]["path"]
    first.write_bytes(first.read_bytes().replace(b"\n", b" \n", 1))
    changed = manifest["files"][0]["path"]
    assert snapshots.check(fetch, tmp_path) == [
        f"{changed} does not match its SHA-256 in the manifest"
    ]


def test_two_runs_of_the_command_write_identical_folders(tmp_path):
    """The command line, end to end, on the bundled files."""
    outputs = []
    for name in ("first", "second"):
        out = tmp_path / name
        subprocess.run(
            [sys.executable, str(SCRIPT), "--out", str(out)],
            cwd=ROOT, check=True, capture_output=True, env={"PATH": "", "SYSTEMROOT": ""},
        )
        outputs.append({p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()})
    assert outputs[0] == outputs[1]
    assert len(outputs[0]) == len(json.loads(outputs[0][Path("manifest.json")])["files"]) + 1
    check = subprocess.run(
        [sys.executable, str(SCRIPT), "--out", str(tmp_path / "first"), "--check"],
        cwd=ROOT, capture_output=True, text=True, env={"PATH": "", "SYSTEMROOT": ""},
    )
    assert check.returncode == 0, check.stderr
