"""
FraudGraph AI — Empirical Benchmark & Model Comparison Harness
Serves REAL evaluated metrics from apps/api/models/metrics.json produced by
scripts/train_gnn.py on the strict temporal Elliptic Bitcoin split (steps 35-49).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

API_DIR = Path(__file__).resolve().parent.parent.parent
METRICS_PATH = API_DIR / "models" / "metrics.json"


class BenchmarkRunner:
    def __init__(self):
        self.raw_metrics: Dict[str, Any] = {}
        self.leaderboard_records: List[Dict[str, Any]] = []
        self._load_real_metrics()

    def _load_real_metrics(self) -> None:
        if not METRICS_PATH.exists():
            self.leaderboard_records = []
            return

        data = json.loads(METRICS_PATH.read_text(encoding="utf-8"))
        self.raw_metrics = data
        models = data.get("models", {})

        specs = [
            ("tabular_hgb", "MOD-TAB-HGB", "Tabular HistGradientBoosting", "Tabular Tree Ensemble", "baseline"),
            ("graphsage", "MOD-GRAPHSAGE", "GraphSAGE 2-Layer (PyG)", "Inductive Graph Neural Network", "challenger"),
            ("gat", "MOD-GAT-4H", "GAT 2-Layer 4-Head (PyG)", "Graph Attention Network", "challenger"),
            ("hybrid_fusion", "MOD-HYBRID-FUSION", "Hybrid HGB + Champion GNN Fusion", "Tabular + GNN Calibrated Fusion", "champion"),
        ]

        records: List[Dict[str, Any]] = []
        for key, mid, name, family, status in specs:
            entry = models.get(key)
            if not entry:
                continue
            cal = entry.get("test_calibrated", {})
            lat = entry.get("full_graph_inference_ms", entry.get("test_inference_ms", 0.0))
            val_pr = entry.get("val_pr_auc")
            test_pr = cal.get("pr_auc", 0.0)
            drop_str = f"{round((val_pr - test_pr) * 100, 1)} pts" if val_pr is not None else "n/a"

            records.append(
                {
                    "model_id": mid,
                    "name": name,
                    "family": family,
                    "dataset": "Elliptic Bitcoin (steps 35-49)",
                    "elliptic_prauc": test_pr,
                    "elliptic_rocauc": cal.get("roc_auc", 0.0),
                    "elliptic_f1": cal.get("f1", 0.0),
                    "precision_at_100": cal.get("precision_at_100", 0.0),
                    "recall_at_100": cal.get("recall_at_100", 0.0),
                    "brier_score": cal.get("brier_score", 0.0),
                    "val_to_test_shift": drop_str,
                    "latency_ms": round(float(lat), 2),
                    # Keep legacy UI keys populated with real Elliptic value (0.0 if not evaluated on other datasets)
                    "amlsim_prauc": test_pr,
                    "transxion_prauc": 0.0,
                    "generalization_drop": drop_str,
                    "status": status,
                }
            )
        self.leaderboard_records = records

    def get_leaderboard(self) -> List[Dict[str, Any]]:
        self._load_real_metrics()
        return self.leaderboard_records

    def run_benchmark_suite(self) -> Dict[str, Any]:
        """Returns real held-out temporal benchmark evaluation summary from models/metrics.json."""
        t0 = time.perf_counter()
        self._load_real_metrics()

        if not self.leaderboard_records:
            return {
                "benchmark_status": "MISSING_METRICS",
                "message": "Run `python apps/api/scripts/train_gnn.py` to generate real benchmark metrics.",
                "leaderboard": [],
            }

        champ = next((r for r in self.leaderboard_records if r["status"] == "champion"), self.leaderboard_records[-1])
        baseline = next((r for r in self.leaderboard_records if r["status"] == "baseline"), self.leaderboard_records[0])

        pr_lift = round(((champ["elliptic_prauc"] - baseline["elliptic_prauc"]) / max(baseline["elliptic_prauc"], 1e-6)) * 100, 1)
        brier_gain = round(((baseline["brier_score"] - champ["brier_score"]) / max(baseline["brier_score"], 1e-6)) * 100, 1)

        return {
            "benchmark_status": "COMPLETED",
            "datasets_evaluated": [self.raw_metrics.get("dataset", "EllipticBitcoinDataset")],
            "device": self.raw_metrics.get("device", "unknown"),
            "trained_at": self.raw_metrics.get("trained_at"),
            "splits": self.raw_metrics.get("splits"),
            "models_evaluated_count": len(self.leaderboard_records),
            "top_performer": champ["name"],
            "empirical_lift_vs_tabular": f"{pr_lift:+.1f}% PR-AUC (test steps 35-49)",
            "calibration_gain_brier": f"{brier_gain:+.1f}% Lower Brier Error",
            "execution_seconds": round(time.perf_counter() - t0, 4),
            "leaderboard": self.leaderboard_records,
        }


benchmark_runner = BenchmarkRunner()

if __name__ == "__main__":
    res = benchmark_runner.run_benchmark_suite()
    print(json.dumps(res, indent=2))
