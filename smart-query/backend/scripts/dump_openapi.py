"""CLI wrapper around :mod:`scripts.openapi_export`."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.openapi_export import check_artifacts, write_artifacts


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = check_artifacts()
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    for path in write_artifacts():
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
