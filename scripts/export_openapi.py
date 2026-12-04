"""Write the API's OpenAPI document to openapi.json, or check it.

Usage, from the repository root:

    python scripts/export_openapi.py            # write openapi.json
    python scripts/export_openapi.py --check    # exit 1 if openapi.json differs

The committed openapi.json is what clients generate their types from
(the portal does), so it must match the app: tests/test_openapi.py and
a CI step run the check. The document is written with sorted keys, two
space indents and a final newline, and with the title and version the
settings declare as defaults, so the output does not depend on the
environment the command runs in.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "openapi.json"
sys.path.insert(0, str(ROOT))


def build() -> dict[str, Any]:
    """The app's OpenAPI document with the default title and version."""
    from app.core.config import Settings
    from app.main import app

    document = dict(app.openapi())
    info = dict(document["info"])
    info["title"] = Settings.model_fields["API_TITLE"].default
    info["version"] = Settings.model_fields["API_VERSION"].default
    document["info"] = info
    return document


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write or check openapi.json.")
    parser.add_argument("--check", action="store_true", help="compare instead of writing")
    args = parser.parse_args(argv)
    text = render(build())
    if args.check:
        committed = DOCUMENT.read_text(encoding="utf-8") if DOCUMENT.is_file() else ""
        if committed != text:
            print(
                "openapi.json does not match the app; run python scripts/export_openapi.py",
                file=sys.stderr,
            )
            return 1
        print("openapi.json matches the app")
        return 0
    DOCUMENT.write_bytes(text.encode("utf-8"))
    print(f"wrote {DOCUMENT.name}")
    return 0


if __name__ == "__main__":
    # The app logs every request it answers; on the command line only
    # errors are wanted. Set before the app is imported, and only here, so
    # importing this module (the tests do) changes nothing.
    os.environ.setdefault("LOG_LEVEL", "ERROR")
    sys.exit(main())
