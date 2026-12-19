import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.main import app

SAMPLES_PATH = Path(__file__).resolve().parent.parent / "models" / "sample_test_txs.json"


@pytest.fixture
def client():
    return TestClient(app)


def test_graphrag_status(client):
    res = client.get("/api/v1/graphrag/status")
    assert res.status_code == 200
    data = res.json()
    assert data["sqlite_ready"] is True
    assert data["typology_cache_count"] == 6
    if data["neo4j_configured"]:
        assert data["neo4j_connected"] is True
        assert data["neo4j_counts"]["transactions"] >= 1000
        assert data["neo4j_counts"]["typologies"] == 6


def test_sql_readonly_and_guardrails(client):
    schema = client.get("/api/v1/graphrag/sql/schema")
    assert schema.status_code == 200
    assert "transactions" in schema.json()["schema"]

    ok_res = client.post(
        "/api/v1/graphrag/sql/query",
        json={
            "sql": "SELECT split, label, COUNT(*) AS cnt FROM transactions GROUP BY split, label ORDER BY split, label"
        },
    )
    assert ok_res.status_code == 200
    body = ok_res.json()
    assert body["ok"] is True
    assert body["row_count"] >= 6

    # Verify mutating SQL is strictly blocked
    bad_res = client.post(
        "/api/v1/graphrag/sql/query",
        json={"sql": "DROP TABLE transactions"},
    )
    assert bad_res.status_code == 200
    assert bad_res.json()["ok"] is False


@pytest.mark.skipif(not SAMPLES_PATH.exists(), reason="sample_test_txs.json missing")
def test_fraud_ring_and_vector_rag(client):
    samples = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
    tx_id = samples["top_flagged_test_txs"][0]["tx_id"]

    ring_res = client.get(f"/api/v1/graphrag/ring/{tx_id}?max_hops=3")
    assert ring_res.status_code == 200
    ring = ring_res.json()
    assert ring["center_tx_id"] == tx_id
    assert ring["node_count"] >= 2
    assert ring["source"] in ("neo4j_aura", "sqlite_fallback")

    rag_res = client.post(
        "/api/v1/graphrag/typologies/search",
        json={"query": "sequential hops splitting bitcoin to fresh wallets peeling off small amounts", "top_k": 2},
    )
    assert rag_res.status_code == 200
    rag = rag_res.json()
    assert len(rag["matches"]) == 2
    assert "Peel Chain" in rag["matches"][0]["name"]
    assert rag["source"] in ("neo4j_vector_index", "local_cosine_fallback")
