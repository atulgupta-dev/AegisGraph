"""
FraudGraph AI — Phase 2 Data Store Loader
Seeds:
  1. SQLite (apps/api/data/fraudgraph.db): ALL 203,769 Elliptic transactions with
     REAL trained GAT + HGB + Hybrid scores, full 234,355 directed edge list,
     and AML/crypto fraud typology playbooks.
  2. Neo4j AuraDB (from .env): High-signal fraud subgraph (all illicit nodes in
     val/test + top flagged nodes + 1-2 hop neighborhood, capped cleanly for Aura Free)
     with constraints, indexes, and directed :SENT_TO relationships.
  3. Hugging Face embeddings (sentence-transformers/all-MiniLM-L6-v2, 384 dims):
     Encodes AML/crypto fraud typology playbooks into Neo4j Vector Index
     (`typology_embedding_idx`) + local JSON cache for offline test fallback.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import joblib
import numpy as np
import pandas as pd
import torch
from dotenv import load_dotenv
from neo4j import GraphDatabase
from sentence_transformers import SentenceTransformer
from torch_geometric.datasets import EllipticBitcoinDataset
from torch_geometric.utils import to_undirected

SCRIPT_DIR = Path(__file__).resolve().parent
API_DIR = SCRIPT_DIR.parent
REPO_ROOT = API_DIR.parent.parent
sys.path.insert(0, str(API_DIR))

from src.core.gnn_models import build_model  # noqa: E402

load_dotenv(REPO_ROOT / ".env")

DATA_DIR = API_DIR / "data" / "elliptic"
DB_PATH = API_DIR / "data" / "fraudgraph.db"
MODELS_DIR = API_DIR / "models"
TYPOLOGY_CACHE_PATH = API_DIR / "data" / "typology_embeddings.json"
EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

# Domain-grounded AML / Crypto Fraud Typology Playbooks for GraphRAG retrieval
TYPOLOGY_PLAYBOOKS: List[Dict[str, str]] = [
    {
        "id": "TYP-01",
        "name": "Bitcoin Peel Chain Layering",
        "category": "layering",
        "severity": "Critical",
        "fatf_ref": "FATF Virtual Assets Red Flags (2020) - Section 3.1",
        "description": (
            "A large illicit balance is repeatedly split through a long chain of sequential "
            "single-hop transactions, peeling off small amounts to cash-out wallets or "
            "exchanges while sending the remaining change forward to fresh intermediary addresses."
        ),
        "graph_indicators": (
            "High path depth with low branching factor, sequential outbound edges within "
            "the same temporal window, declining transferred value across hops."
        ),
        "mitigation": "Trace 3-5 hops downstream to exchange deposit clusters and file SAR/STR.",
    },
    {
        "id": "TYP-02",
        "name": "Fan-Out Structuring & Smurfing",
        "category": "structuring",
        "severity": "High",
        "fatf_ref": "FinCEN Advisory FIN-2021-A003 / FATF Rec. 20",
        "description": (
            "Funds originating from a single compromised or sanctioned cluster are rapidly "
            "dispersed to many mule or intermediary nodes in sub-threshold amounts to evade "
            "static monetary reporting limits."
        ),
        "graph_indicators": (
            "Sudden spike in out-degree relative to baseline, high flow asymmetry (high outflow "
            "ratio), burst of transactions occurring within one time step."
        ),
        "mitigation": "Aggregate total exposure across first-hop recipients and verify beneficial owners.",
    },
    {
        "id": "TYP-03",
        "name": "Funnel-In / Fan-In Consolidation",
        "category": "integration",
        "severity": "High",
        "fatf_ref": "FATF Money Laundering Typologies - Collection Stage",
        "description": (
            "Multiple low-risk or unknown-label intermediary wallets consolidate proceeds "
            "into a single high-centrality hub or exchange settlement wallet shortly after "
            "ransomware, phishing, or darknet market payouts."
        ),
        "graph_indicators": (
            "Elevated in-degree and PageRank centrality, converging 2-hop paths from disparate "
            "unknown addresses, rapid subsequent exit transfer."
        ),
        "mitigation": "Check upstream provenance of all contributing inputs and flag hub wallet.",
    },
    {
        "id": "TYP-04",
        "name": "Circular Flow & Wash Routing",
        "category": "layering",
        "severity": "Critical",
        "fatf_ref": "MASAK / FATF Circular Layering Indicator",
        "description": (
            "Coordinated entities cycle funds through 3 or more intermediate accounts or "
            "wallets returning to the originating cluster with minimal friction loss, "
            "obscuring true source of funds or fabricating transaction volume."
        ),
        "graph_indicators": (
            "Closed directed cycle of length 3-6, conserved value (>90% retention), "
            "compressed temporal interval between consecutive legs."
        ),
        "mitigation": "Extract full closed cycle proof snapshot, hash into evidence vault, escalate to MLRO.",
    },
    {
        "id": "TYP-05",
        "name": "Darknet Market / Mixer Obfuscation",
        "category": "obfuscation",
        "severity": "Critical",
        "fatf_ref": "OFAC Sanctions Compliance Guidance for Virtual Currency",
        "description": (
            "Illcit proceeds pass through CoinJoin pools, tumbling services, or darknet "
            "market escrow hubs to sever deterministic input-output linkage prior to "
            "off-ramping into fiat or regulated VASPs."
        ),
        "graph_indicators": (
            "High GNN neighbor-aggregated anomaly features, dense bipartite mixing cluster, "
            "high illicit probability propagated across 1-2 hop neighbors."
        ),
        "mitigation": "Apply enhanced due diligence, check OFAC/sanctions hits, block unverified off-ramp.",
    },
    {
        "id": "TYP-06",
        "name": "Legitimate Exchange Batching (Counter-Hypothesis)",
        "category": "benign_alternative",
        "severity": "Low",
        "fatf_ref": "FATF Risk-Based Approach - False Positive Guidance",
        "description": (
            "Regulated exchanges and payment processors routinely batch hundreds of customer "
            "withdrawals or internal hot-wallet sweeps, producing high degree and fan-out "
            "patterns that superficially resemble smurfing or peel chains."
        ),
        "graph_indicators": (
            "Consistent periodic batching intervals, stable low-risk counterparty neighborhood, "
            "low GNN attention weight on illicit neighbors, verified VASP entity attribution."
        ),
        "mitigation": "Verify counterparty VASP registration and historical baseline before escalating.",
    },
]


def _apply_isotonic(probs: np.ndarray, knots: Dict[str, Any]) -> np.ndarray:
    xs = np.array(knots["x_thresholds"], dtype=np.float64)
    ys = np.array(knots["y_thresholds"], dtype=np.float64)
    return np.interp(probs, xs, ys)


def score_all_elliptic_nodes() -> pd.DataFrame:
    """Runs fast batched GPU inference to score ALL 203,769 Elliptic nodes."""
    print("[1/4] Loading Elliptic dataset & scoring all 203,769 nodes with trained GNN + HGB ...")
    metrics = json.loads((MODELS_DIR / "metrics.json").read_text(encoding="utf-8"))
    cal = json.loads((MODELS_DIR / "calibration.json").read_text(encoding="utf-8"))
    champ = metrics["champion_gnn"]
    alpha = float(metrics["models"]["hybrid_fusion"]["gnn_weight"])

    dataset = EllipticBitcoinDataset(root=str(DATA_DIR))
    data = dataset[0]

    raw_features_path = DATA_DIR / "raw" / "elliptic_txs_features.csv"
    df_meta = pd.read_csv(raw_features_path, header=None, usecols=[0, 1], names=["tx_id", "time_step"])
    tx_ids = df_meta["tx_id"].astype(str).to_numpy()
    time_steps = df_meta["time_step"].astype(np.int64).to_numpy()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    ckpt = torch.load(MODELS_DIR / f"{champ}_elliptic.pt", map_location=device, weights_only=False)
    model = build_model(ckpt["model_type"], ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])
    model.to(device)
    model.eval()

    x_np = data.x.numpy().astype(np.float32)
    x_norm_np = np.clip((x_np - ckpt["feat_mean"]) / ckpt["feat_std"], -10.0, 10.0)
    x_t = torch.tensor(x_norm_np, dtype=torch.float32, device=device)
    edge_mp = to_undirected(data.edge_index).to(device)

    with torch.no_grad():
        gnn_raw = torch.sigmoid(model(x_t, edge_mp)).cpu().numpy()
    gnn_cal = _apply_isotonic(gnn_raw, cal[champ])

    hgb = joblib.load(MODELS_DIR / "hgb_elliptic.joblib")
    hgb_raw = hgb.predict_proba(x_norm_np)[:, 1]
    hgb_cal = _apply_isotonic(hgb_raw, cal["tabular_hgb"])

    hybrid_prob = np.clip(alpha * gnn_cal + (1.0 - alpha) * hgb_cal, 0.001, 0.999)

    # Directed degrees
    src = data.edge_index[0].numpy()
    dst = data.edge_index[1].numpy()
    in_deg = np.bincount(dst, minlength=data.num_nodes)
    out_deg = np.bincount(src, minlength=data.num_nodes)

    label_map = {0: "licit", 1: "illicit", 2: "unknown"}
    labels = [label_map[int(v)] for v in data.y.numpy()]
    splits = np.where(time_steps <= 30, "train", np.where(time_steps <= 34, "val", "test"))
    risk_levels = np.where(hybrid_prob >= 0.70, "High", np.where(hybrid_prob >= 0.35, "Medium", "Low"))

    df = pd.DataFrame(
        {
            "node_idx": np.arange(data.num_nodes, dtype=np.int64),
            "tx_id": tx_ids,
            "time_step": time_steps,
            "label": labels,
            "split": splits,
            "gnn_raw_prob": np.round(gnn_raw, 4),
            "gnn_prob": np.round(gnn_cal, 4),
            "hgb_prob": np.round(hgb_cal, 4),
            "hybrid_prob": np.round(hybrid_prob, 4),
            "risk_level": risk_levels,
            "in_degree": in_deg.astype(np.int64),
            "out_degree": out_deg.astype(np.int64),
        }
    )
    print(f"    Scored {len(df):,} nodes using {champ.upper()} (w={alpha:.2f}) + HGB (w={1-alpha:.2f}) on {device}")
    return df, src, dst


def seed_sqlite(df_nodes: pd.DataFrame, src: np.ndarray, dst: np.ndarray) -> None:
    print(f"[2/4] Seeding SQLite analytics store at {DB_PATH} ...")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE transactions (
                tx_id TEXT PRIMARY KEY,
                node_idx INTEGER NOT NULL,
                time_step INTEGER NOT NULL,
                label TEXT NOT NULL,
                split TEXT NOT NULL,
                gnn_raw_prob REAL NOT NULL,
                gnn_prob REAL NOT NULL,
                hgb_prob REAL NOT NULL,
                hybrid_prob REAL NOT NULL,
                risk_level TEXT NOT NULL,
                in_degree INTEGER NOT NULL,
                out_degree INTEGER NOT NULL
            );
            CREATE TABLE tx_edges (
                src_tx_id TEXT NOT NULL,
                dst_tx_id TEXT NOT NULL,
                time_step INTEGER NOT NULL
            );
            CREATE TABLE typology_playbooks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                severity TEXT NOT NULL,
                fatf_ref TEXT NOT NULL,
                description TEXT NOT NULL,
                graph_indicators TEXT NOT NULL,
                mitigation TEXT NOT NULL
            );
            """
        )

        df_nodes[
            [
                "tx_id", "node_idx", "time_step", "label", "split",
                "gnn_raw_prob", "gnn_prob", "hgb_prob", "hybrid_prob",
                "risk_level", "in_degree", "out_degree",
            ]
        ].to_sql("transactions", conn, if_exists="append", index=False, chunksize=10000)

        tx_id_arr = df_nodes["tx_id"].to_numpy()
        ts_arr = df_nodes["time_step"].to_numpy()
        df_edges = pd.DataFrame(
            {
                "src_tx_id": tx_id_arr[src],
                "dst_tx_id": tx_id_arr[dst],
                "time_step": ts_arr[src],
            }
        )
        df_edges.to_sql("tx_edges", conn, if_exists="append", index=False, chunksize=20000)

        cur.executemany(
            """
            INSERT INTO typology_playbooks (id, name, category, severity, fatf_ref, description, graph_indicators, mitigation)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    p["id"], p["name"], p["category"], p["severity"],
                    p["fatf_ref"], p["description"], p["graph_indicators"], p["mitigation"],
                )
                for p in TYPOLOGY_PLAYBOOKS
            ],
        )

        cur.executescript(
            """
            CREATE INDEX idx_tx_risk ON transactions(hybrid_prob DESC);
            CREATE INDEX idx_tx_step_label ON transactions(time_step, label);
            CREATE INDEX idx_edge_src ON tx_edges(src_tx_id);
            CREATE INDEX idx_edge_dst ON tx_edges(dst_tx_id);
            """
        )
        conn.commit()
        print(f"    SQLite ready: {len(df_nodes):,} transactions, {len(df_edges):,} edges, {len(TYPOLOGY_PLAYBOOKS)} playbooks")
    finally:
        conn.close()


def build_embeddings() -> List[Dict[str, Any]]:
    print(f"[3/4] Generating Hugging Face embeddings ({EMBEDDING_MODEL_NAME}) ...")
    embedder = SentenceTransformer(EMBEDDING_MODEL_NAME)
    texts = [
        f"{p['name']} ({p['category']}, {p['severity']}): {p['description']} Indicators: {p['graph_indicators']}"
        for p in TYPOLOGY_PLAYBOOKS
    ]
    vecs = embedder.encode(texts, normalize_embeddings=True).tolist()
    enriched = []
    for p, v in zip(TYPOLOGY_PLAYBOOKS, vecs):
        enriched.append({**p, "embedding": [round(float(x), 6) for x in v]})
    TYPOLOGY_CACHE_PATH.write_text(json.dumps(enriched, indent=2), encoding="utf-8")
    print(f"    Embedded {len(enriched)} playbooks (dim={len(vecs[0])}) -> {TYPOLOGY_CACHE_PATH.name}")
    return enriched


def select_neo4j_subgraph(
    df_nodes: pd.DataFrame,
    src: np.ndarray,
    dst: np.ndarray,
    max_nodes: int = 8000,
) -> tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """
    Selects a high-signal subgraph optimized for Neo4j AuraDB Free:
      - All held-out test illicit nodes + top 150 highest-risk test nodes
      - A sample of 200 low-risk licit test nodes for benign contrast
      - 2-hop neighborhood around those seeds (capped at max_nodes)
    """
    test_df = df_nodes[df_nodes["split"] == "test"]
    illicit_test = set(test_df[test_df["label"] == "illicit"]["node_idx"].tolist())
    top_risk = set(test_df.nlargest(150, "hybrid_prob")["node_idx"].tolist())
    licit_sample = set(
        test_df[(test_df["label"] == "licit") & (test_df["hybrid_prob"] < 0.05)]
        .head(200)["node_idx"]
        .tolist()
    )
    selected = set(illicit_test | top_risk | licit_sample)

    # Expand 1 hop along existing edges (undirected lookup for complete rings)
    adj: Dict[int, List[int]] = {}
    for u, v in zip(src.tolist(), dst.tolist()):
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)

    frontier = list(selected)
    for _ in range(2):
        next_frontier = []
        for n in frontier:
            for nb in adj.get(n, ()):
                if nb not in selected:
                    selected.add(nb)
                    next_frontier.append(nb)
                    if len(selected) >= max_nodes:
                        break
            if len(selected) >= max_nodes:
                break
        if len(selected) >= max_nodes:
            break
        frontier = next_frontier

    sub_df = df_nodes[df_nodes["node_idx"].isin(selected)].copy()
    tx_map = dict(zip(sub_df["node_idx"].tolist(), sub_df["tx_id"].tolist()))
    ts_map = dict(zip(sub_df["node_idx"].tolist(), sub_df["time_step"].tolist()))

    edges_out: List[Dict[str, Any]] = []
    for u, v in zip(src.tolist(), dst.tolist()):
        if u in tx_map and v in tx_map:
            edges_out.append(
                {
                    "src": tx_map[u],
                    "dst": tx_map[v],
                    "time_step": int(ts_map[u]),
                }
            )
    return sub_df, edges_out


def seed_neo4j(
    df_nodes: pd.DataFrame,
    src: np.ndarray,
    dst: np.ndarray,
    enriched_typologies: List[Dict[str, Any]],
) -> None:
    uri = os.getenv("NEO4J_URI", "")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD", "")
    database = os.getenv("NEO4J_DATABASE", "neo4j")

    if not uri or not password or "CHANGE_ME" in password:
        print("[4/4] SKIPPED Neo4j seeding (NEO4J_URI/PASSWORD not configured in .env).")
        return

    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    print(f"[4/4] Connecting to Neo4j AuraDB ({uri}, db={database}) ...")
    sub_df, edges = select_neo4j_subgraph(df_nodes, src, dst, max_nodes=6000)
    print(f"    Prepared high-signal subgraph: {len(sub_df):,} nodes, {len(edges):,} directed edges")

    driver = GraphDatabase.driver(uri, auth=(user, password))
    try:
        driver.verify_connectivity()
        with driver.session(database=database) as session:
            # Constraints & indexes
            session.run("CREATE CONSTRAINT tx_id_unique IF NOT EXISTS FOR (t:Transaction) REQUIRE t.tx_id IS UNIQUE")
            session.run("CREATE CONSTRAINT typ_id_unique IF NOT EXISTS FOR (p:Typology) REQUIRE p.id IS UNIQUE")
            session.run("CREATE INDEX tx_risk_idx IF NOT EXISTS FOR (t:Transaction) ON (t.hybrid_prob)")
            session.run("CREATE INDEX tx_step_idx IF NOT EXISTS FOR (t:Transaction) ON (t.time_step)")

            # Upsert Transaction nodes in batches
            records = sub_df[
                [
                    "tx_id", "time_step", "label", "split",
                    "gnn_prob", "hgb_prob", "hybrid_prob", "risk_level",
                    "in_degree", "out_degree",
                ]
            ].to_dict(orient="records")

            batch_size = 500
            for i in range(0, len(records), batch_size):
                batch = records[i : i + batch_size]
                session.run(
                    """
                    UNWIND $rows AS row
                    MERGE (t:Transaction {tx_id: row.tx_id})
                    SET t.time_step = row.time_step,
                        t.label = row.label,
                        t.split = row.split,
                        t.gnn_prob = row.gnn_prob,
                        t.hgb_prob = row.hgb_prob,
                        t.hybrid_prob = row.hybrid_prob,
                        t.risk_level = row.risk_level,
                        t.in_degree = row.in_degree,
                        t.out_degree = row.out_degree
                    """,
                    rows=batch,
                )

            # Upsert directed :SENT_TO edges in batches
            edge_batch = 1000
            for i in range(0, len(edges), edge_batch):
                batch = edges[i : i + edge_batch]
                session.run(
                    """
                    UNWIND $rows AS e
                    MATCH (a:Transaction {tx_id: e.src})
                    MATCH (b:Transaction {tx_id: e.dst})
                    MERGE (a)-[r:SENT_TO]->(b)
                    SET r.time_step = e.time_step
                    """,
                    rows=batch,
                )

            # Upsert Typology nodes with 384-dim Hugging Face embeddings
            session.run(
                """
                UNWIND $rows AS p
                MERGE (t:Typology {id: p.id})
                SET t.name = p.name,
                    t.category = p.category,
                    t.severity = p.severity,
                    t.fatf_ref = p.fatf_ref,
                    t.description = p.description,
                    t.graph_indicators = p.graph_indicators,
                    t.mitigation = p.mitigation,
                    t.embedding = p.embedding
                """,
                rows=enriched_typologies,
            )

            # Create native Neo4j vector index (384 dims, cosine)
            session.run(
                """
                CREATE VECTOR INDEX typology_embedding_idx IF NOT EXISTS
                FOR (p:Typology) ON (p.embedding)
                OPTIONS {indexConfig: {
                    `vector.dimensions`: 384,
                    `vector.similarity_function`: 'cosine'
                }}
                """
            )

            # Print live counts
            n_tx = session.run("MATCH (t:Transaction) RETURN count(t) AS c").single()["c"]
            n_rel = session.run("MATCH ()-[r:SENT_TO]->() RETURN count(r) AS c").single()["c"]
            n_typ = session.run("MATCH (p:Typology) RETURN count(p) AS c").single()["c"]
            print(f"    Neo4j AuraDB live: {n_tx:,} :Transaction | {n_rel:,} :SENT_TO | {n_typ} :Typology (vector indexed)")
    finally:
        driver.close()


def main() -> None:
    t0 = time.perf_counter()
    df_nodes, src, dst = score_all_elliptic_nodes()
    seed_sqlite(df_nodes, src, dst)
    enriched = build_embeddings()
    seed_neo4j(df_nodes, src, dst, enriched)
    print(f"=== Phase 2 store load finished in {time.perf_counter() - t0:.1f}s ===")


if __name__ == "__main__":
    main()
