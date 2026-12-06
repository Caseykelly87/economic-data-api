"""Compare the API's pinned copies of ETL definitions with an ETL checkout.

Usage: python scripts/check_etl_contract.py <path to economic-data-etl>
       [--contract <copy of tests/contracts/etl_contract.json>]

Four checks, one line printed per item, exit 1 if anything differs or
cannot be found:

- Constants: each constant in tests/contracts/etl_contract.json names
  the ETL source file it was copied from. The script reads those files
  with ``ast`` (no ETL imports or dependencies needed) and compares
  every value.
- Marts: section 2 of tests/contracts/etl_database_schema.md lists the
  columns and types of each mart the API reads. The script compares
  them, in order, with the enforced dbt contracts in the ETL's
  warehouse/models/marts/*.yml. The YAML is read line by line (dbt's
  layout: model ``- name`` at 2 spaces, column ``- name`` at 6,
  ``data_type`` at 8), so no YAML library is needed.
- Profiles: the contract's ``profiles`` lists the ETL's trade area
  profiles in display order (the dashboard's trade-area order); the
  script reads the ETL's profiles CSV and compares.
- Fixtures: the contract's ``fixtures`` names the chain the bundled
  files hold and the SHA-256 of the detection rules their flags came
  from, hashed with LF line endings so a Windows checkout gives the same
  value; a different hash means the ETL refitted the rules and the
  fixtures must be rebuilt.
"""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[1] / "tests" / "contracts"
CONTRACT_PATH = CONTRACTS / "etl_contract.json"
SCHEMA_DOC_PATH = CONTRACTS / "etl_database_schema.md"
MART_CONTRACT_FILES = ("warehouse/models/marts/_summaries.yml", "warehouse/models/marts/_marts.yml")

Columns = list[tuple[str, str]]

_MODEL = re.compile(r"^  - name: ([a-z_0-9]+)\s*$")
_COLUMN = re.compile(r"^      - name: ([a-z_0-9]+)\s*$")
_DATA_TYPE = re.compile(r"^        data_type: (.+?)\s*$")
_DOC_MART = re.compile(r"^`marts\.([a-z_0-9]+)`:", re.M)
_DOC_ROW = re.compile(r"^\| `([a-z_0-9]+)` \| ([^|]+?) \|")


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


def pinned_marts(doc: str) -> dict[str, Columns]:
    """Mart name -> [(column, type)] from section 2 of the schema document."""
    marts: dict[str, Columns] = {}
    for match in _DOC_MART.finditer(doc):
        table = doc[match.end():].split("\n\n", 2)[1]
        marts[match.group(1)] = [
            (m.group(1), m.group(2).strip()) for m in map(_DOC_ROW.match, table.splitlines()) if m
        ]
    return marts


def contract_columns(text: str) -> dict[str, Columns]:
    """Model name -> [(column, data_type)] from a dbt properties file."""
    models: dict[str, Columns] = {}
    model: str | None = None
    column: str | None = None
    for line in text.splitlines():
        if found := _MODEL.match(line):
            model, column = found.group(1), None
            models[model] = []
        elif model is not None and (found := _COLUMN.match(line)):
            column = found.group(1)
        elif model is not None and column is not None and (found := _DATA_TYPE.match(line)):
            models[model].append((column, found.group(1).strip("'\"")))
            column = None
    return models


def check_constants(etl_root: Path, contract: dict) -> int:
    constants = contract["constants"]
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
    return failures


def check_marts(etl_root: Path) -> int:
    pinned = pinned_marts(SCHEMA_DOC_PATH.read_text(encoding="utf-8"))
    contracts: dict[str, Columns] = {}
    for file in MART_CONTRACT_FILES:
        path = etl_root / file
        if path.is_file():
            contracts.update(contract_columns(path.read_text(encoding="utf-8")))
    failures = 0
    for name, columns in pinned.items():
        actual = contracts.get(name)
        if actual == columns:
            print(f"ok     marts.{name} ({len(columns)} columns)")
            continue
        failures += 1
        if actual is None:
            print(f"DRIFT  marts.{name}: no dbt contract found in {', '.join(MART_CONTRACT_FILES)}")
            continue
        differ = [
            f"{p} vs {a}" for p, a in zip(columns, actual, strict=False) if p != a
        ] or [f"{len(columns)} pinned columns, {len(actual)} in the ETL"]
        print(f"DRIFT  marts.{name}: {'; '.join(differ)}")
    return failures


def check_profiles(etl_root: Path, contract: dict) -> int:
    entry = contract["profiles"]
    path = etl_root / entry["file"]
    if not path.is_file():
        print(f"DRIFT  profiles: {entry['file']} not found")
        return 1
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    order = [r["trade_area_profile"] for r in sorted(rows, key=lambda r: int(r["display_order"]))]
    if order == entry["value"]:
        print(f"ok     profiles ({entry['file']})")
        return 0
    print(f"DRIFT  profiles ({entry['file']}): contract {entry['value']!r}, ETL {order!r}")
    return 1


def check_fixtures(etl_root: Path, contract: dict) -> int:
    entry = contract["fixtures"]
    rules = entry["detection_rules"]
    path = etl_root / rules["file"]
    if not path.is_file():
        print(f"DRIFT  fixtures ({entry['chain_id']}): {rules['file']} not found")
        return 1
    actual = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if actual == rules["sha256"]:
        print(f"ok     fixtures ({entry['chain_id']}: {rules['file']})")
        return 0
    print(f"DRIFT  fixtures ({entry['chain_id']}): {rules['file']} has SHA-256 {actual}, "
          f"the bundled flags came from {rules['sha256']}; rebuild the fixtures")
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("etl_root", type=Path, help="economic-data-etl checkout")
    parser.add_argument("--contract", type=Path, default=CONTRACT_PATH,
                        help="the contract to check (default: the pinned one)")
    args = parser.parse_args(argv[1:])
    contract = json.loads(args.contract.read_text(encoding="utf-8"))
    failures = (
        check_constants(args.etl_root, contract)
        + check_marts(args.etl_root)
        + check_profiles(args.etl_root, contract)
        + check_fixtures(args.etl_root, contract)
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
