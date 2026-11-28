"""Compare tests/contracts/etl_contract.json with an ETL checkout.

Usage: python scripts/check_etl_contract.py <path to economic-data-etl>

Each constant in the contract file names the ETL source file it was
copied from. The script reads those files with ``ast`` (no ETL imports or
dependencies needed), compares every value, prints one line per
constant, and exits 1 if any differ or cannot be found.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "tests" / "contracts" / "etl_contract.json"


def _module_constants(path: Path) -> dict[str, object]:
    """Top-level NAME = <literal> and NAME: type = <literal> assignments."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name):
            try:
                found[target.id] = ast.literal_eval(value)
            except ValueError:
                continue
    return found


def _normalize(value: object) -> object:
    """Tuples become lists and dict values are normalized, to match JSON."""
    if isinstance(value, (tuple, list)):
        return [_normalize(v) for v in value]
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    return value


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    etl_root = Path(argv[1])
    constants = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["constants"]

    cache: dict[str, dict[str, object]] = {}
    failures = 0
    for name, entry in constants.items():
        source = etl_root / entry["file"]
        if entry["file"] not in cache:
            cache[entry["file"]] = _module_constants(source) if source.is_file() else {}
        actual = cache[entry["file"]].get(name, "<missing>")
        if _normalize(actual) == entry["value"]:
            print(f"ok     {name} ({entry['file']})")
        else:
            failures += 1
            print(f"DRIFT  {name} ({entry['file']}): contract {entry['value']!r}, ETL {actual!r}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
