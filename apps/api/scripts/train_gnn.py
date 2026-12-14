"""
FraudGraph AI — Phase 1 Real ML & GNN Training Pipeline
Dataset: Elliptic Bitcoin Transaction Graph (PyTorch Geometric EllipticBitcoinDataset)

Trains and compares 3 models on an identical STRICT TEMPORAL split:
  - Train:      time steps 1–30  (labeled licit/illicit only)
  - Validation: time steps 31–34 (early stopping, threshold tuning, isotonic calibration)
  - Test:       time steps 35–49 (held-out future transactions, zero leakage)

Models:
  1. Tabular Baseline (HistGradientBoostingClassifier on node features only)
  2. GraphSAGE (2-layer SAGEConv + LayerNorm + Residual Skip, class-weighted BCE)
  3. GAT (2-layer 4-head GATConv + LayerNorm + Residual Skip, class-weighted BCE)

Outputs saved to apps/api/models/:
  - graphsage_elliptic.pt
  - gat_elliptic.pt
  - metrics.json (real evaluated metrics, feature stats, split metadata)
  - calibration.json (isotonic calibration curve knots, zero pickle risk)
  - tx_id_index.json (sample high/medium/low risk test txIds + mapping metadata)
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Tuple

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from torch_geometric.datasets import EllipticBitcoinDataset
from torch_geometric.utils import to_undirected
import joblib

# Ensure apps/api is importable
SCRIPT_DIR = Path(__file__).resolve().parent
API_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(API_DIR))

from src.core.gnn_models import GraphSAGEFraudNet, GATFraudNet  # noqa: E402

DATA_DIR = API_DIR / "data" / "elliptic"
MODELS_DIR = API_DIR / "models"


def seed_everything(seed: int = 42) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def compute_metrics(
    y_true: np.ndarray,
    probs: np.ndarray,
    threshold: float = 0.5,
    k: int = 100,
) -> Dict[str, Any]:
    y_pred = (probs >= threshold).astype(int)
    pr_auc = float(average_precision_score(y_true, probs))
    roc_auc = float(roc_auc_score(y_true, probs))
    brier = float(brier_score_loss(y_true, probs))
    f1 = float(f1_score(y_true, y_pred, zero_division=0))
    prec = float(precision_score(y_true, y_pred, zero_division=0))
    rec = float(recall_score(y_true, y_pred, zero_division=0))

    # Top-K ranking metrics (critical for fraud analyst queue triage)
    k_eff = min(k, len(y_true))
    top_k_idx = np.argsort(-probs)[:k_eff]
    prec_at_k = float(y_true[top_k_idx].mean())
    total_pos = max(int(y_true.sum()), 1)
    rec_at_k = float(y_true[top_k_idx].sum() / total_pos)

    return {
        "pr_auc": round(pr_auc, 4),
        "roc_auc": round(roc_auc, 4),
        "f1": round(f1, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "precision_at_100": round(prec_at_k, 4),
        "recall_at_100": round(rec_at_k, 4),
        "brier_score": round(brier, 4),
        "threshold": round(float(threshold), 4),
    }


def tune_best_f1_threshold(y_true: np.ndarray, probs: np.ndarray) -> float:
    best_t, best_f1 = 0.5, -1.0
    for t in np.linspace(0.05, 0.95, 91):
        score = f1_score(y_true, (probs >= t).astype(int), zero_division=0)
        if score > best_f1:
            best_f1 = score
            best_t = float(t)
    return best_t


def fit_isotonic_knots(val_probs: np.ndarray, val_y: np.ndarray) -> Dict[str, Any]:
    """Fits IsotonicRegression on validation set and exports JSON-safe knots."""
    iso = IsotonicRegression(y_min=0.001, y_max=0.999, out_of_bounds="clip")
    iso.fit(val_probs, val_y)
    return {
        "method": "isotonic_regression",
        "x_thresholds": [round(float(v), 6) for v in iso.X_thresholds_],
        "y_thresholds": [round(float(v), 6) for v in iso.y_thresholds_],
    }


def apply_isotonic_knots(probs: np.ndarray, knots: Dict[str, Any]) -> np.ndarray:
    xs = np.array(knots["x_thresholds"], dtype=np.float64)
    ys = np.array(knots["y_thresholds"], dtype=np.float64)
    return np.interp(probs, xs, ys)


def load_elliptic_with_metadata() -> Tuple[Any, np.ndarray, np.ndarray]:
    """
    Loads EllipticBitcoinDataset via PyTorch Geometric (downloads automatically
    from https://data.pyg.org/datasets/elliptic if not cached) and extracts
    exact transaction IDs and temporal time_step (1..49) per node.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[1/5] Loading EllipticBitcoinDataset from {DATA_DIR} ...")
    dataset = EllipticBitcoinDataset(root=str(DATA_DIR))
    data = dataset[0]

    raw_features_path = DATA_DIR / "raw" / "elliptic_txs_features.csv"
    df_meta = pd.read_csv(raw_features_path, header=None, usecols=[0, 1], names=["tx_id", "time_step"])
    tx_ids = df_meta["tx_id"].astype(str).to_numpy()
    time_steps = df_meta["time_step"].astype(np.int64).to_numpy()

    assert len(tx_ids) == data.num_nodes, (
        f"Metadata length mismatch: {len(tx_ids)} vs {data.num_nodes}"
    )

    # Confirm zero cross-timestep edges (temporal integrity check)
    src = data.edge_index[0].numpy()
    dst = data.edge_index[1].numpy()
    cross_edges = int((time_steps[src] != time_steps[dst]).sum())
    print(
        f"    Nodes: {data.num_nodes:,} | Edges: {data.num_edges:,} | "
        f"Features: {data.x.shape[1]} | Cross-timestep edges: {cross_edges}"
    )

    # Label distribution check
    unique, counts = np.unique(data.y.numpy(), return_counts=True)
    print(f"    Raw labels (0=licit, 1=illicit, 2=unknown): {dict(zip(unique.tolist(), counts.tolist()))}")
    return data, tx_ids, time_steps


def standardize_features(
    x: torch.Tensor,
    train_mask: torch.Tensor,
) -> Tuple[torch.Tensor, np.ndarray, np.ndarray]:
    """Fits mean/std strictly on training nodes to prevent feature distribution leakage."""
    x_np = x.numpy().astype(np.float32)
    mean = x_np[train_mask.numpy()].mean(axis=0)
    std = x_np[train_mask.numpy()].std(axis=0)
    std = np.where(std < 1e-6, 1.0, std)
    x_norm = np.clip((x_np - mean) / std, -10.0, 10.0)
    return torch.tensor(x_norm, dtype=torch.float32), mean, std


def train_gnn(
    model_type: str,
    model: nn.Module,
    x: torch.Tensor,
    edge_index: torch.Tensor,
    y: torch.Tensor,
    train_mask: torch.Tensor,
    val_mask: torch.Tensor,
    test_mask: torch.Tensor,
    device: torch.device,
    epochs: int = 180,
    lr: float = 3e-3,
    weight_decay: float = 5e-4,
    patience: int = 30,
) -> Tuple[nn.Module, Dict[str, Any], np.ndarray, np.ndarray, float]:
    """Trains a PyG GNN with class-weighted BCEWithLogitsLoss and val PR-AUC early stopping."""
    model = model.to(device)
    x_d = x.to(device)
    edge_index_d = edge_index.to(device)
    y_float = y.float().to(device)

    train_y = y[train_mask].numpy()
    num_pos = max(int((train_y == 1).sum()), 1)
    num_neg = int((train_y == 0).sum())
    # Dampened class weight balances recall vs precision without destabilizing gradients
    pos_weight_val = float(np.sqrt(num_neg / num_pos))
    criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight_val], device=device))

    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)

    val_y_np = y[val_mask].numpy()
    test_y_np = y[test_mask].numpy()

    best_val_prauc = -1.0
    best_state = None
    best_epoch = 0
    epochs_no_improve = 0

    t0 = time.perf_counter()
    for epoch in range(1, epochs + 1):
        model.train()
        optimizer.zero_grad()
        logits = model(x_d, edge_index_d)
        loss = criterion(logits[train_mask], y_float[train_mask])
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
        optimizer.step()
        scheduler.step()

        if epoch % 5 == 0 or epoch == 1:
            model.eval()
            with torch.no_grad():
                val_logits = model(x_d, edge_index_d)[val_mask]
                val_probs = torch.sigmoid(val_logits).cpu().numpy()
                val_prauc = float(average_precision_score(val_y_np, val_probs))

            if val_prauc > best_val_prauc + 1e-4:
                best_val_prauc = val_prauc
                best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
                best_epoch = epoch
                epochs_no_improve = 0
            else:
                epochs_no_improve += 5

            if epoch % 25 == 0 or epoch == 1:
                print(
                    f"    [{model_type.upper():9s}] Epoch {epoch:3d}/{epochs} | "
                    f"loss={loss.item():.4f} | val_PR-AUC={val_prauc:.4f} | best={best_val_prauc:.4f}"
                )

            if epochs_no_improve >= patience:
                print(f"    [{model_type.upper():9s}] Early stopping at epoch {epoch} (best={best_epoch})")
                break

    train_seconds = round(time.perf_counter() - t0, 2)
    assert best_state is not None
    model.load_state_dict(best_state)
    model.eval()

    # Measure inference latency across full graph
    if device.type == "cuda":
        torch.cuda.synchronize()
    t_inf = time.perf_counter()
    with torch.no_grad():
        all_logits = model(x_d, edge_index_d)
        if device.type == "cuda":
            torch.cuda.synchronize()
        inf_ms = round((time.perf_counter() - t_inf) * 1000.0, 2)
        val_probs_raw = torch.sigmoid(all_logits[val_mask]).cpu().numpy()
        test_probs_raw = torch.sigmoid(all_logits[test_mask]).cpu().numpy()

    knots = fit_isotonic_knots(val_probs_raw, val_y_np)
    val_probs_cal = apply_isotonic_knots(val_probs_raw, knots)
    test_probs_cal = apply_isotonic_knots(test_probs_raw, knots)

    best_thr = tune_best_f1_threshold(val_y_np, val_probs_cal)
    raw_test_metrics = compute_metrics(test_y_np, test_probs_raw, threshold=0.5)
    cal_test_metrics = compute_metrics(test_y_np, test_probs_cal, threshold=best_thr)

    summary = {
        "model_type": model_type,
        "best_epoch": best_epoch,
        "pos_weight": round(pos_weight_val, 3),
        "train_seconds": train_seconds,
        "full_graph_inference_ms": inf_ms,
        "val_pr_auc": round(best_val_prauc, 4),
        "test_raw": raw_test_metrics,
        "test_calibrated": cal_test_metrics,
        "calibration_knots": knots,
    }
    return model.cpu(), summary, test_probs_cal, val_probs_cal, best_thr


def main() -> None:
    seed_everything(42)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    device_name = torch.cuda.get_device_name(0) if device.type == "cuda" else "CPU"
    print(f"=== FraudGraph AI GNN Training Pipeline ===")
    print(f"Device: {device} ({device_name}) | PyTorch: {torch.__version__}")

    data, tx_ids, time_steps = load_elliptic_with_metadata()

    # Build strict temporal masks (exclude unknown label == 2 from train/val/test)
    labeled_mask = (data.y == 0) | (data.y == 1)
    ts_tensor = torch.tensor(time_steps, dtype=torch.long)

    train_mask = labeled_mask & (ts_tensor <= 30)
    val_mask = labeled_mask & (ts_tensor >= 31) & (ts_tensor <= 34)
    test_mask = labeled_mask & (ts_tensor >= 35)

    split_stats = {
        "train": {
            "steps": "1-30",
            "nodes": int(train_mask.sum()),
            "illicit": int((data.y[train_mask] == 1).sum()),
            "licit": int((data.y[train_mask] == 0).sum()),
        },
        "val": {
            "steps": "31-34",
            "nodes": int(val_mask.sum()),
            "illicit": int((data.y[val_mask] == 1).sum()),
            "licit": int((data.y[val_mask] == 0).sum()),
        },
        "test": {
            "steps": "35-49",
            "nodes": int(test_mask.sum()),
            "illicit": int((data.y[test_mask] == 1).sum()),
            "licit": int((data.y[test_mask] == 0).sum()),
        },
    }
    print(f"[2/5] Strict temporal splits: {json.dumps(split_stats)}")

    # Standardize features strictly using training distribution
    x_norm, feat_mean, feat_std = standardize_features(data.x, train_mask)
    y_np_test = data.y[test_mask].numpy()
    y_np_val = data.y[val_mask].numpy()

    # --- Model 1: Tabular Baseline (HistGradientBoosting, NO graph edges) ---
    print("\n[3/5] Training Tabular Baseline (HistGradientBoostingClassifier) ...")
    t_gb = time.perf_counter()
    X_train_np = x_norm[train_mask].numpy()
    y_train_np = data.y[train_mask].numpy()
    X_val_np = x_norm[val_mask].numpy()
    X_test_np = x_norm[test_mask].numpy()

    gb_clf = HistGradientBoostingClassifier(
        max_iter=250,
        max_depth=6,
        learning_rate=0.05,
        class_weight="balanced",
        random_state=42,
    )
    gb_clf.fit(X_train_np, y_train_np)
    gb_train_sec = round(time.perf_counter() - t_gb, 2)

    t_gb_inf = time.perf_counter()
    gb_val_probs = gb_clf.predict_proba(X_val_np)[:, 1]
    gb_test_probs = gb_clf.predict_proba(X_test_np)[:, 1]
    gb_inf_ms = round((time.perf_counter() - t_gb_inf) * 1000.0, 2)

    gb_knots = fit_isotonic_knots(gb_val_probs, y_np_val)
    gb_val_cal = apply_isotonic_knots(gb_val_probs, gb_knots)
    gb_test_cal = apply_isotonic_knots(gb_test_probs, gb_knots)
    gb_thr = tune_best_f1_threshold(y_np_val, gb_val_cal)
    gb_metrics = {
        "model_type": "tabular_hgb",
        "train_seconds": gb_train_sec,
        "test_inference_ms": gb_inf_ms,
        "test_raw": compute_metrics(y_np_test, gb_test_probs, threshold=0.5),
        "test_calibrated": compute_metrics(y_np_test, gb_test_cal, threshold=gb_thr),
    }
    print(f"    Tabular HGB Test (calibrated): {gb_metrics['test_calibrated']}")

    # Use bidirectional edges for message passing so nodes see both payers and payees
    # (still strictly within each time step — 0 cross-timestep edges)
    edge_index_mp = to_undirected(data.edge_index)
    src_mp = edge_index_mp[0].numpy()
    dst_mp = edge_index_mp[1].numpy()
    assert int((time_steps[src_mp] != time_steps[dst_mp]).sum()) == 0, "Temporal leakage in edges!"
    print(f"    Bidirectional message-passing edges: {edge_index_mp.shape[1]:,} (0 cross-timestep)")

    # --- Model 2: GraphSAGE ---
    print("\n[4/5] Training GraphSAGE (2-layer SAGEConv, bidirectional edges) ...")
    sage_cfg = {"in_channels": x_norm.shape[1], "hidden_channels": 128, "dropout": 0.4}
    sage_model = GraphSAGEFraudNet(**sage_cfg)
    sage_model, sage_summary, sage_test_probs, sage_val_probs, _ = train_gnn(
        model_type="graphsage",
        model=sage_model,
        x=x_norm,
        edge_index=edge_index_mp,
        y=data.y,
        train_mask=train_mask,
        val_mask=val_mask,
        test_mask=test_mask,
        device=device,
        epochs=200,
        lr=2e-3,
        weight_decay=1e-3,
        patience=35,
    )
    print(f"    GraphSAGE Test (calibrated): {sage_summary['test_calibrated']}")

    # --- Model 3: GAT (4-head attention) ---
    print("\n[5/5] Training GAT (2-layer 4-head GATConv, bidirectional edges) ...")
    gat_cfg = {"in_channels": x_norm.shape[1], "hidden_channels": 64, "heads": 4, "dropout": 0.4}
    gat_model = GATFraudNet(**gat_cfg)
    gat_model, gat_summary, gat_test_probs, gat_val_probs, _ = train_gnn(
        model_type="gat",
        model=gat_model,
        x=x_norm,
        edge_index=edge_index_mp,
        y=data.y,
        train_mask=train_mask,
        val_mask=val_mask,
        test_mask=test_mask,
        device=device,
        epochs=200,
        lr=2e-3,
        weight_decay=1e-3,
        patience=35,
    )
    print(f"    GAT Test (calibrated):       {gat_summary['test_calibrated']}")

    # Pick champion GNN strictly by val PR-AUC (proper protocol — don't peek at test set!)
    candidates = [
        ("graphsage", sage_summary, sage_val_probs, sage_test_probs),
        ("gat", gat_summary, gat_val_probs, gat_test_probs),
    ]
    champion_type, champion_summary, champ_val_probs, champ_probs = max(
        candidates, key=lambda item: item[1]["val_pr_auc"]
    )
    print(f"\n>>> Champion GNN (selected on Val PR-AUC): {champion_type.upper()} "
          f"(Val PR-AUC={champion_summary['val_pr_auc']}, "
          f"Test PR-AUC={champion_summary['test_calibrated']['pr_auc']}, "
          f"Brier={champion_summary['test_calibrated']['brier_score']})")

    # --- Model 4: Hybrid Fusion (Tabular HGB + Champion GNN, weight tuned strictly on Val set) ---
    best_alpha, best_mix_val = 0.5, -1.0
    for alpha in np.linspace(0.0, 1.0, 21):
        mix_val = alpha * champ_val_probs + (1.0 - alpha) * gb_val_cal
        score = float(average_precision_score(y_np_val, mix_val))
        if score > best_mix_val:
            best_mix_val = score
            best_alpha = float(alpha)

    hybrid_val_probs = best_alpha * champ_val_probs + (1.0 - best_alpha) * gb_val_cal
    hybrid_test_probs = best_alpha * champ_probs + (1.0 - best_alpha) * gb_test_cal
    hybrid_thr = tune_best_f1_threshold(y_np_val, hybrid_val_probs)
    hybrid_metrics = {
        "model_type": f"hybrid_hgb_{champion_type}",
        "gnn_weight": round(best_alpha, 2),
        "tabular_weight": round(1.0 - best_alpha, 2),
        "val_pr_auc": round(best_mix_val, 4),
        "test_calibrated": compute_metrics(y_np_test, hybrid_test_probs, threshold=hybrid_thr),
    }
    print(f">>> Hybrid Fusion (alpha={best_alpha:.2f}*{champion_type} + {1-best_alpha:.2f}*HGB) "
          f"Test: {hybrid_metrics['test_calibrated']}")

    # Save tabular baseline alongside GNN checkpoints for hybrid inference
    joblib.dump(gb_clf, MODELS_DIR / "hgb_elliptic.joblib")

    # Save checkpoints with config + normalization stats + edge direction metadata
    torch.save(
        {
            "model_type": "graphsage",
            "config": sage_cfg,
            "bidirectional": True,
            "state_dict": sage_model.state_dict(),
            "feat_mean": feat_mean,
            "feat_std": feat_std,
            "calibration_knots": sage_summary["calibration_knots"],
            "threshold": sage_summary["test_calibrated"]["threshold"],
        },
        MODELS_DIR / "graphsage_elliptic.pt",
    )
    torch.save(
        {
            "model_type": "gat",
            "config": gat_cfg,
            "bidirectional": True,
            "state_dict": gat_model.state_dict(),
            "feat_mean": feat_mean,
            "feat_std": feat_std,
            "calibration_knots": gat_summary["calibration_knots"],
            "threshold": gat_summary["test_calibrated"]["threshold"],
        },
        MODELS_DIR / "gat_elliptic.pt",
    )

    # Save calibration JSON for easy inspection
    cal_payload = {
        "champion_model": champion_type,
        "tabular_hgb": gb_knots,
        "graphsage": sage_summary.pop("calibration_knots"),
        "gat": gat_summary.pop("calibration_knots"),
        "hybrid_gnn_weight": round(best_alpha, 2),
    }
    (MODELS_DIR / "calibration.json").write_text(json.dumps(cal_payload, indent=2), encoding="utf-8")

    # Export curated sample test tx_ids (high-risk illicit + borderline + licit) for demos & UI
    test_indices = np.where(test_mask.numpy())[0]
    order_desc = np.argsort(-hybrid_test_probs)
    sample_tx_ids = {
        "top_flagged_test_txs": [
            {
                "tx_id": str(tx_ids[test_indices[i]]),
                "node_idx": int(test_indices[i]),
                "time_step": int(time_steps[test_indices[i]]),
                "true_label": "illicit" if int(data.y[test_indices[i]]) == 1 else "licit",
                "predicted_prob": round(float(hybrid_test_probs[i]), 4),
            }
            for i in order_desc[:15]
        ],
        "sample_licit_test_txs": [
            {
                "tx_id": str(tx_ids[test_indices[i]]),
                "node_idx": int(test_indices[i]),
                "time_step": int(time_steps[test_indices[i]]),
                "true_label": "illicit" if int(data.y[test_indices[i]]) == 1 else "licit",
                "predicted_prob": round(float(hybrid_test_probs[i]), 4),
            }
            for i in order_desc[-10:]
        ],
    }
    (MODELS_DIR / "sample_test_txs.json").write_text(json.dumps(sample_tx_ids, indent=2), encoding="utf-8")

    # Save real benchmark metrics
    metrics_payload = {
        "dataset": "EllipticBitcoinDataset (PyTorch Geometric)",
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "device": device_name,
        "torch_version": torch.__version__,
        "num_nodes": int(data.num_nodes),
        "num_edges": int(data.num_edges),
        "bidirectional_mp_edges": int(edge_index_mp.shape[1]),
        "num_features": int(data.x.shape[1]),
        "splits": split_stats,
        "champion_gnn": champion_type,
        "models": {
            "tabular_hgb": gb_metrics,
            "graphsage": sage_summary,
            "gat": gat_summary,
            "hybrid_fusion": hybrid_metrics,
        },
    }
    (MODELS_DIR / "metrics.json").write_text(json.dumps(metrics_payload, indent=2), encoding="utf-8")

    print("\n" + "=" * 82)
    print("REAL HELD-OUT TEMPORAL TEST RESULTS (Elliptic steps 35-49)")
    print("=" * 82)
    print(f"{'MODEL':<20} | {'PR-AUC':>7} | {'ROC-AUC':>7} | {'F1':>7} | {'P@100':>7} | {'R@100':>7} | {'BRIER':>7}")
    print("-" * 82)
    for label, m in [
        ("Tabular HGB", gb_metrics["test_calibrated"]),
        ("GraphSAGE (PyG)", sage_summary["test_calibrated"]),
        ("GAT 4-head (PyG)", gat_summary["test_calibrated"]),
        ("Hybrid HGB+GNN", hybrid_metrics["test_calibrated"]),
    ]:
        print(
            f"{label:<20} | {m['pr_auc']:>7.4f} | {m['roc_auc']:>7.4f} | "
            f"{m['f1']:>7.4f} | {m['precision_at_100']:>7.4f} | {m['recall_at_100']:>7.4f} | {m['brier_score']:>7.4f}"
        )
    print("=" * 82)
    print(f"Saved checkpoints & metrics to: {MODELS_DIR}")


if __name__ == "__main__":
    main()
