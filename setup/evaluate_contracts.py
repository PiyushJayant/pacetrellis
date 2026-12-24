"""Validate the agent evaluation manifest and optional captured live results."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from productivity_intelligence.evaluation import (  # noqa: E402
    build_redacted_capture,
    load_evaluation_cases,
    read_evaluation_json,
    score_evaluation_results,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("tests/contract_eval_cases.json"),
    )
    parser.add_argument(
        "--results",
        type=Path,
        help="Optional JSON object keyed by evaluation case ID.",
    )
    parser.add_argument(
        "--redacted-out",
        type=Path,
        help="Optional path to write a redacted capture bundle for independent scoring.",
    )
    args = parser.parse_args()

    try:
        cases = load_evaluation_cases(args.manifest)
    except (OSError, ValueError):
        raise SystemExit("Invalid evaluation manifest.") from None
    if args.results is None:
        if args.redacted_out is not None:
            raise SystemExit("--redacted-out requires --results.")
        print(f"[OK] Validated {len(cases)} deterministic evaluation cases")
        return

    try:
        captured = read_evaluation_json(args.results)
        score = score_evaluation_results(cases, captured)
        if args.redacted_out is not None:
            redacted = build_redacted_capture(cases, captured, provenance="operator_supplied")
            args.redacted_out.write_text(
                json.dumps(redacted, sort_keys=True, indent=2) + "\n", encoding="utf-8"
            )
    except (OSError, ValueError):
        raise SystemExit("Invalid capture or case IDs differ from the manifest.") from None
    print(json.dumps(score, sort_keys=True))
    if score["passed"] != score["cases"]:
        raise SystemExit("Captured evaluation failed.")


if __name__ == "__main__":
    main()
