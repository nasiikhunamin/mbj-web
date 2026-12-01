#!/usr/bin/env python3
"""Paired analysis of the Tier-2 reranker ablation (E17-E24 vs E01-E16).

The 4x4 ART ANOVA is intentionally NOT extended with E17-E24: adding those rows
would make it unbalanced. Instead this script isolates the *pure* reranker
effect with within-item paired tests on the same questions:

    dense        (E01/E05/E09/E13)  vs  dense_rerank   (E17/E19/E21/E23)
    sparse_bm25  (E02/E06/E10/E14)  vs  sparse_rerank  (E18/E20/E22/E24)

For every chunking strategy it reports, per metric:

* the baseline and treatment means,
* the mean paired delta and its 95% CI,
* a paired t-test p-value and a Wilcoxon signed-rank p-value (robustness),
* the number of complete pairs used.

Metrics: faithfulness, hit@5, mrr@5, ndcg@5, latency_ms. For faithfulness the
pair is only used when both answers have a judge score (in-domain, non-refusal).

Usage:
    .venv310/bin/python scripts/analyze_rerank_ablation.py
    .venv310/bin/python scripts/analyze_rerank_ablation.py --details data/analysis/evaluation_details.json

Outputs:
    data/analysis/rerank_ablation.csv
    data/analysis/rerank_ablation.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rag_service.config import (  # noqa: E402
    expected_ablation_matrix,
    expected_experiment_matrix,
)

try:
    from scipy import stats

    HAS_SCIPY = True
except ImportError:  # pragma: no cover - scipy is a project dependency
    stats = None  # type: ignore
    HAS_SCIPY = False

METRICS = ("faithfulness", "hit_at_5", "mrr_at_5", "ndcg_at_5", "latency_ms")
PAIRS = (
    ("dense", "dense_rerank", "vs dense"),
    ("sparse_bm25", "sparse_rerank", "vs sparse BM25"),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Paired reranker-ablation analysis (E17-E24 vs E01-E16)."
    )
    parser.add_argument(
        "--details",
        default=str(PROJECT_ROOT / "data" / "analysis" / "evaluation_details.json"),
        help="Per-item details JSON produced by a full scripts/evaluate.py run.",
    )
    parser.add_argument(
        "--csv",
        default=str(PROJECT_ROOT / "data" / "analysis" / "rerank_ablation.csv"),
        help="Where to write the long-form CSV table.",
    )
    parser.add_argument(
        "--json",
        default=str(PROJECT_ROOT / "data" / "analysis" / "rerank_ablation.json"),
        help="Where to write the structured JSON report.",
    )
    parser.add_argument(
        "--alpha", type=float, default=0.05, help="Significance level (default 0.05)."
    )
    return parser.parse_args()


def _reverse_lookup(matrix: Dict[str, Tuple[str, str]]) -> Dict[Tuple[str, str], str]:
    return {value: code for code, value in matrix.items()}


def _load_items(details_path: Path) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Return ``{experiment_code: {item_id: item}}`` for in-domain items."""
    payload = json.loads(Path(details_path).read_text(encoding="utf-8"))
    experiments = payload.get("experiments") if isinstance(payload, dict) else None
    if not isinstance(experiments, list) or not experiments:
        raise SystemExit(f"{details_path}: no 'experiments' found")

    items: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for experiment in experiments:
        code = str(experiment.get("experiment_code") or "")
        indexed: Dict[str, Dict[str, Any]] = {}
        for item in experiment.get("items") or []:
            if item.get("is_out_of_scope"):
                continue
            item_id = str(item.get("id") or "")
            if item_id:
                indexed[item_id] = item
        items[code] = indexed
    return items


def _score(item: Dict[str, Any], metric: str) -> Optional[float]:
    if metric == "faithfulness" and item.get("is_refusal"):
        return None
    value = item.get(metric)
    if isinstance(value, (int, float)) and not math.isnan(float(value)):
        return float(value)
    return None


def _paired_stats(
    baseline_items: Dict[str, Dict[str, Any]],
    treatment_items: Dict[str, Dict[str, Any]],
    metric: str,
    alpha: float,
) -> Dict[str, Any]:
    """Compute paired deltas on the intersection of items with a value."""
    shared = sorted(set(baseline_items) & set(treatment_items))
    pairs: List[Tuple[float, float]] = []
    for item_id in shared:
        base = _score(baseline_items[item_id], metric)
        treat = _score(treatment_items[item_id], metric)
        if base is None or treat is None:
            continue
        pairs.append((base, treat))

    result: Dict[str, Any] = {
        "metric": metric,
        "n_pairs": len(pairs),
        "baseline_mean": None,
        "treatment_mean": None,
        "delta": None,
        "delta_ci95": None,
        "delta_ci95_low": None,
        "delta_ci95_high": None,
        "t_stat": None,
        "p_value": None,
        "p_wilcoxon": None,
        "significant": None,
        "note": "",
    }
    if len(pairs) < 2:
        result["note"] = "insufficient_pairs"
        return result

    base_values = [pair[0] for pair in pairs]
    treat_values = [pair[1] for pair in pairs]
    diffs = [pair[1] - pair[0] for pair in pairs]
    n = len(diffs)
    mean_base = sum(base_values) / n
    mean_treat = sum(treat_values) / n
    mean_delta = sum(diffs) / n

    result["baseline_mean"] = mean_base
    result["treatment_mean"] = mean_treat
    result["delta"] = mean_delta

    all_equal = all(diff == 0 for diff in diffs)
    if all_equal:
        # Ceiling effect (e.g. Hit@5 = 1.0 in both arms): every paired
        # difference is zero, so a paired test is undefined, not "p = 0".
        result["delta_ci95"] = [0.0, 0.0]
        result["delta_ci95_low"] = 0.0
        result["delta_ci95_high"] = 0.0
        result["note"] = "all_pairs_equal"

    if HAS_SCIPY:
        # Paired t-test + t-based 95% CI for the mean difference.
        t_stat, p_value = stats.ttest_rel(treat_values, base_values)
        dof = n - 1
        standard_error = (sum((d - mean_delta) ** 2 for d in diffs) / dof / n) ** 0.5
        t_critical = stats.t.ppf(1 - alpha / 2, dof)
        result["t_stat"] = None if math.isnan(t_stat) else float(t_stat)
        result["p_value"] = None if math.isnan(p_value) else float(p_value)
        result["delta_ci95"] = [
            mean_delta - t_critical * standard_error,
            mean_delta + t_critical * standard_error,
        ]
        result["delta_ci95_low"] = result["delta_ci95"][0]
        result["delta_ci95_high"] = result["delta_ci95"][1]

        # Wilcoxon signed-rank is undefined when every difference is zero.
        if any(diff != 0 for diff in diffs):
            try:
                _, p_wilcoxon = stats.wilcoxon(treat_values, base_values)
                result["p_wilcoxon"] = float(p_wilcoxon)
            except ValueError:  # pragma: no cover - tiny/degenerate samples
                result["p_wilcoxon"] = None

    if result["p_value"] is not None:
        result["significant"] = bool(result["p_value"] < alpha)
    return result


def _build_rows(
    items: Dict[str, Dict[str, Dict[str, Any]]],
    alpha: float,
) -> List[Dict[str, Any]]:
    base_codes = _reverse_lookup(expected_experiment_matrix())
    ablation_codes = _reverse_lookup(expected_ablation_matrix())

    chunkings = sorted({chunking for chunking, _ in base_codes})
    rows: List[Dict[str, Any]] = []
    for chunking in chunkings:
        for baseline_method, treatment_method, label in PAIRS:
            baseline_code = base_codes.get((chunking, baseline_method))
            treatment_code = ablation_codes.get((chunking, treatment_method))
            if not baseline_code or not treatment_code:
                continue
            if baseline_code not in items or treatment_code not in items:
                continue
            for metric in METRICS:
                stats_row = _paired_stats(
                    items[baseline_code], items[treatment_code], metric, alpha
                )
                rows.append(
                    {
                        "chunking": chunking,
                        "comparison": label,
                        "baseline_code": baseline_code,
                        "treatment_code": treatment_code,
                        **stats_row,
                    }
                )
    return rows


def _format_report(rows: List[Dict[str, Any]]) -> str:
    lines = [
        "Reranker ablation — paired tests (identical questions)",
        "Baseline: E01-E16 base retrievers. Treatment: E17-E24 pure rerank.",
        "dense vs dense_rerank; sparse_bm25 vs sparse_rerank.",
        "n = complete pairs per metric; faithfulness drops items where either arm refused.",
        "all_pairs_equal = every paired difference is 0 (ceiling effect): the paired test is",
        "undefined, so p is n/a — it does NOT mean p = 0.",
        "p(t) = paired t-test; p(W) = Wilcoxon signed-rank (robustness check).",
        "",
    ]
    header = (
        f"{'chunking':<16}{'comparison':<18}{'metric':<14}"
        f"{'n':>4}{'baseline':>10}{'treatment':>11}{'delta':>10}"
        f"{'p(t)':>10}{'p(W)':>10}  {'sig':<4}note"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for row in rows:
        def fmt(value: Any, digits: int = 3) -> str:
            if value is None:
                return "n/a"
            return f"{value:.{digits}f}"

        if row["significant"] is None:
            sig = "n/a"
        else:
            sig = "yes" if row["significant"] else "no"
        lines.append(
            f"{row['chunking']:<16}{row['comparison']:<18}{row['metric']:<14}"
            f"{row['n_pairs']:>4}{fmt(row['baseline_mean']):>10}"
            f"{fmt(row['treatment_mean']):>11}{fmt(row['delta']):>10}"
            f"{fmt(row['p_value']):>10}{fmt(row['p_wilcoxon']):>10}"
            f"  {sig:<4}{row.get('note') or ''}"
        )
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    items = _load_items(Path(args.details))
    rows = _build_rows(items, args.alpha)

    if not rows:
        print(
            json.dumps(
                {
                    "status": "empty",
                    "message": "no E17-E24 results found beside the E01-E16 base runs",
                    "hint": "Run scripts/run_experiments.py --codes E17 ... E24, then a FULL scripts/evaluate.py.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    frame = pd.DataFrame(rows)
    csv_path = Path(args.csv)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(csv_path, index=False)

    report = {
        "generated_from": str(Path(args.details)),
        "alpha": args.alpha,
        "note": (
            "Paired tests only; E17-E24 are not part of the balanced 4x4 ART ANOVA."
        ),
        "comparisons": rows,
    }
    json_path = Path(args.json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(_format_report(rows))
    print(f"\nCSV : {csv_path}")
    print(f"JSON: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())