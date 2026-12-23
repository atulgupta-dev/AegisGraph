import json
from pathlib import Path

import pytest
from src.core.ml_engine import RiskMLEngine

API_DIR = Path(__file__).resolve().parent.parent
SAMPLES_PATH = API_DIR / "models" / "sample_test_txs.json"
GAT_CKPT_PATH = API_DIR / "models" / "gat_elliptic.pt"
ELLIPTIC_RAW_PATH = API_DIR / "data" / "elliptic" / "raw" / "elliptic_txs_features.csv"


@pytest.fixture
def ml_engine():
    return RiskMLEngine()


def test_extract_graph_features(ml_engine):
    feats = ml_engine.extract_graph_features("TR-90421073", "ibm_amlsim_500k")
    assert "in_degree" in feats
    assert "out_degree" in feats
    assert "flow_asymmetry" in feats
    assert feats["in_degree"] >= 1
    assert feats["out_degree"] >= 1


def test_calibrated_risk_score(ml_engine):
    res = ml_engine.score_entity("TR-90421073", "ibm_amlsim_500k")
    assert 0.0 <= res["calibrated_risk_score"] <= 1.0
    assert res["risk_level"] in ["High", "Medium", "Low"]
    assert 0.0 <= res["uncertainty_brier"] <= 1.0
    assert len(res["feature_drivers"]) >= 3
    assert len(res["risk_signals"]) >= 3


@pytest.mark.skipif(
    not (SAMPLES_PATH.exists() and GAT_CKPT_PATH.exists() and ELLIPTIC_RAW_PATH.exists()),
    reason="Local Elliptic dataset or trained GNN checkpoint not present in CI",
)
def test_real_elliptic_gnn_inference(ml_engine):
    samples = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
    flagged_tx = samples["top_flagged_test_txs"][0]["tx_id"]
    licit_tx = samples["sample_licit_test_txs"][0]["tx_id"]

    res_hi = ml_engine.score_entity(flagged_tx, "elliptic_plus_plus")
    res_lo = ml_engine.score_entity(licit_tx, "elliptic_plus_plus")

    assert res_hi["entity_id"] == flagged_tx
    assert res_hi["calibrated_risk_score"] > res_lo["calibrated_risk_score"]
    assert res_hi["risk_level"] == "High"
    assert res_hi["risk_signals"][0]["id"] == "SIG-GNN-01"
    assert len(res_hi["feature_drivers"]) == 5
