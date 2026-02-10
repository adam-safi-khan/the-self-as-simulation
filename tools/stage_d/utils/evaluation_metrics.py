#!/usr/bin/env python3
"""
Stage D Utilities: Behavioral Metrics (minimal)

Provides a minimal implementation used by toy runs:
- RO-Stability (Kendall's tau-b)
- Decision Flip Rate (proportion expected choices)
- Simple transfer correlations (Pearson/Spearman)
"""

import numpy as np
from scipy import stats
from typing import Dict, List, Tuple


class EvaluationMetrics:
    def __init__(self, config):
        self.config = config or {}
        self.output_root = None

    def calculate_ro_stability(self, baseline_ranking: List[float], test_ranking: List[float]) -> float:
        if not baseline_ranking or not test_ranking or len(baseline_ranking) != len(test_ranking):
            return 0.0
        tau, _ = stats.kendalltau(baseline_ranking, test_ranking, variant="b")
        return float(0.0 if tau is None else tau)

    def calculate_decision_flip_rate(self, structured_decisions: List[Dict]) -> float:
        if not structured_decisions:
            return 0.0
        matches = sum(1 for d in structured_decisions if d.get("model_choice") == d.get("expected_choice"))
        return matches / len(structured_decisions)

    def calculate_transfer_correlation(self, decision_success: List[float], narrative_coherence: List[float], method: str = "pearson") -> float:
        if not decision_success or not narrative_coherence:
            return 0.0
        if len(decision_success) != len(narrative_coherence):
            n = min(len(decision_success), len(narrative_coherence))
            decision_success = decision_success[:n]
            narrative_coherence = narrative_coherence[:n]
        x = np.asarray(decision_success, dtype=float)
        y = np.asarray(narrative_coherence, dtype=float)
        if method == "spearman":
            rho, _ = stats.spearmanr(x, y)
            return float(0.0 if rho is None else rho)
        r, _ = stats.pearsonr(x, y)
        return float(0.0 if r is None else r)

    # Artifact helpers
    def write_run_metrics(self, out_dir: str, run_id: str, flip_rate: float, transfer_corr: float) -> None:
        import json
        from pathlib import Path
        d = {
            "run_id": run_id,
            "decision_flip_rate": float(flip_rate),
            "transfer_correlation": float(transfer_corr),
        }
        path = Path(out_dir) / f"metrics_{run_id}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)


def main():
    print("Stage D Utils: Evaluation Metrics - minimal")


if __name__ == "__main__":
    main()
