#!/usr/bin/env python3
"""Second-annotator helper for a true inter-human Cohen's kappa (Tier 2).

The first annotator's file already contains 370 atomic claims with
``human_label`` and ``judge_label``. To compute a *real* inter-human agreement,
annotator 2 must label the **same claims** while blind to both label columns.

Two steps:

1. Prepare a blind sheet from annotator 1 (same sample, same claims, labels
   blanked). Annotator 2 fills only ``human_label`` (0/1) and ``notes``.

       .venv310/bin/python scripts/annotator2_agreement.py --prepare \
           --annotator1 data/analysis/cohen_kappa_annotations.csv \
           --output data/analysis/cohen_kappa_annotations_annotator2.csv

2. Merge the filled sheet back with annotator 1 and build the two comparisons:

       .venv310/bin/python scripts/annotator2_agreement.py --merge \
           --annotator1 data/analysis/cohen_kappa_annotations.csv \
           --annotator2 data/analysis/cohen_kappa_annotations_annotator2.csv \
           --output-dir data/analysis

   Writes:
   * ``cohen_kappa_annotations_interhuman.csv`` — human1 vs human2
   * ``cohen_kappa_annotations_annotator2_with_judge.csv`` — human2 vs judge

   Then run ``scripts/cohen_kappa.py --input <file> --output <json>`` twice.

Why this instead of a fresh ``--make-template`` sample: a new sample from the
post-Tier-2 results would not be the same 189 responses, and independent claim
segmentation would make claim-level kappa fragile. Fixing the claim list keeps
the comparison honest. The ``--make-template`` route remains available when an
independent segmentation is required; in that case align claims manually.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

REQUIRED = ("experiment_code", "item_id", "claim_id", "human_label")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare/merge a second-annotator sheet for inter-human kappa."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true", help="Write a blind copy of annotator 1.")
    mode.add_argument("--merge", action="store_true", help="Merge a filled annotator-2 sheet.")
    parser.add_argument(
        "--annotator1",
        default=str(PROJECT_ROOT / "data" / "analysis" / "cohen_kappa_annotations.csv"),
        help="Filled annotator-1 CSV (human_label + judge_label).",
    )
    parser.add_argument(
        "--annotator2",
        default=str(PROJECT_ROOT / "data" / "analysis" / "cohen_kappa_annotations_annotator2.csv"),
        help="Annotator-2 CSV (filled when --merge; output path when --prepare).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output path for --prepare (default: --annotator2).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "data" / "analysis"),
        help="Directory for the two merged CSVs (default: data/analysis).",
    )
    return parser.parse_args()


def read_rows(path: Path) -> List[Dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def write_rows(path: Path, rows: List[Dict[str, str]], fieldnames: List[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _key(row: Dict[str, str]) -> Tuple[str, str, str]:
    return (
        str(row.get("experiment_code") or ""),
        str(row.get("item_id") or ""),
        str(row.get("claim_id") or ""),
    )


def _check_unique(rows: List[Dict[str, str]], name: str) -> None:
    seen = set()
    duplicates = []
    for row in rows:
        key = _key(row)
        if key in seen:
            duplicates.append(key)
        seen.add(key)
    if duplicates:
        preview = ", ".join("|".join(key) for key in duplicates[:5])
        raise SystemExit(f"{name}: duplicate (experiment_code,item_id,claim_id): {preview}")


def prepare(annotator1: Path, output: Path) -> Dict[str, Any]:
    rows = read_rows(annotator1)
    if not rows:
        raise SystemExit(f"{annotator1}: empty annotator-1 sheet")

    fieldnames = list(rows[0].keys())
    for row in rows:
        row["human_label"] = ""
        row["judge_label"] = ""
        row["notes"] = ""
    write_rows(output, rows, fieldnames)
    return {
        "status": "ok",
        "mode": "prepare",
        "output": str(output),
        "claims": len(rows),
        "note": "Annotator 2 fills human_label (0/1) only; judge_label stays blank.",
    }


def merge(annotator1: Path, annotator2: Path, output_dir: Path) -> Dict[str, Any]:
    a1 = read_rows(annotator1)
    a2 = read_rows(annotator2)
    if not a1 or not a2:
        raise SystemExit("both annotator sheets must be non-empty")
    _check_unique(a1, "annotator1")
    _check_unique(a2, "annotator2")

    by_key = {_key(row): row for row in a1}
    keys2 = {_key(row) for row in a2}
    missing = sorted(set(by_key) - keys2)
    extra = sorted(keys2 - set(by_key))
    if missing or extra:
        raise SystemExit(
            "claim sets differ; annotator 2 must label the same claims. "
            f"missing={len(missing)} extra={len(extra)} "
            f"examples_missing={missing[:3]} examples_extra={extra[:3]}"
        )

    interhuman: List[Dict[str, str]] = []
    human2_vs_judge: List[Dict[str, str]] = []
    for row2 in a2:
        key = _key(row2)
        row1 = by_key[key]
        human2 = str(row2.get("human_label") or "").strip()
        if human2 not in ("0", "1"):
            raise SystemExit(
                f"annotator2 human_label must be 0/1 at {key}, got {human2!r}"
            )

        merged_inter = dict(row1)
        merged_inter["judge_label"] = human2  # human1 vs human2
        merged_inter["notes"] = (row1.get("notes") or "").strip()
        interhuman.append(merged_inter)

        merged_judge = dict(row2)
        merged_judge["judge_label"] = str(row1.get("judge_label") or "").strip()
        # Keep annotator 1's notes out of annotator 2's blind view.
        human2_vs_judge.append(merged_judge)

    fields = list(a1[0].keys())
    output_dir = Path(output_dir)
    inter_path = output_dir / "cohen_kappa_annotations_interhuman.csv"
    judge_path = output_dir / "cohen_kappa_annotations_annotator2_with_judge.csv"
    write_rows(inter_path, interhuman, fields)
    write_rows(judge_path, human2_vs_judge, fields)

    return {
        "status": "ok",
        "mode": "merge",
        "claims": len(interhuman),
        "interhuman_csv": str(inter_path),
        "human2_vs_judge_csv": str(judge_path),
        "next": [
            f".venv310/bin/python scripts/cohen_kappa.py --input {inter_path} "
            f"--output {output_dir / 'cohen_kappa_interhuman.json'}",
            f".venv310/bin/python scripts/cohen_kappa.py --input {judge_path} "
            f"--output {output_dir / 'cohen_kappa_annotator2_vs_judge.json'}",
        ],
    }


def main() -> int:
    args = parse_args()
    if args.prepare:
        output = Path(args.output) if args.output else Path(args.annotator2)
        result = prepare(Path(args.annotator1), output)
    else:
        result = merge(Path(args.annotator1), Path(args.annotator2), Path(args.output_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())