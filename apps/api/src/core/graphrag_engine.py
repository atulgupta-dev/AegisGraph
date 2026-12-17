"""
FraudGraph AI — Real GraphRAG Engine (Neo4j AuraDB + Hugging Face Embeddings)
Combines:
  1. Multi-hop Cypher fraud ring / neighborhood traversal on Neo4j AuraDB
  2. Semantic typology playbook retrieval using Hugging Face all-MiniLM-L6-v2 (384 dims)
     via Neo4j native vector index (`typology_embedding_idx`) with offline cosine fallback
  3. Grounded hybrid context assembly (graph + SQL + GNN + RAG) for LangGraph agents
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from dotenv import load_dotenv

from src.core.sql_store import sql_store

API_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = API_DIR.parent.parent
TYPOLOGY_CACHE_PATH = API_DIR / "data" / "typology_embeddings.json"
EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

load_dotenv(REPO_ROOT / ".env")


class GraphRAGEngine:
    def __init__(self):
        self._driver = None
        self._embedder = None
        self._cached_typologies: Optional[List[Dict[str, Any]]] = None

    @property
    def neo4j_uri(self) -> str:
        return os.getenv("NEO4J_URI", "")

    @property
    def neo4j_user(self) -> str:
        return os.getenv("NEO4J_USER", "neo4j")

    @property
    def neo4j_password(self) -> str:
        return os.getenv("NEO4J_PASSWORD", "")

    @property
    def neo4j_database(self) -> str:
        return os.getenv("NEO4J_DATABASE", "neo4j")

    def _get_driver(self):
        if self._driver is not None:
            return self._driver
        if not self.neo4j_uri or not self.neo4j_password or "CHANGE_ME" in self.neo4j_password:
            return None
        try:
            import certifi
            from neo4j import GraphDatabase

            os.environ.setdefault("SSL_CERT_FILE", certifi.where())
            self._driver = GraphDatabase.driver(
                self.neo4j_uri, auth=(self.neo4j_user, self.neo4j_password)
            )
            return self._driver
        except Exception:
            return None

    def _get_embedder(self):
        if self._embedder is None:
            from sentence_transformers import SentenceTransformer

            self._embedder = SentenceTransformer(EMBEDDING_MODEL_NAME)
        return self._embedder

    def _load_cached_typologies(self) -> List[Dict[str, Any]]:
        if self._cached_typologies is not None:
            return self._cached_typologies
        if TYPOLOGY_CACHE_PATH.exists():
            self._cached_typologies = json.loads(TYPOLOGY_CACHE_PATH.read_text(encoding="utf-8"))
        else:
            self._cached_typologies = []
        return self._cached_typologies

    def get_status(self) -> Dict[str, Any]:
        """Checks live Neo4j AuraDB, SQLite, and embedding cache readiness."""
        status: Dict[str, Any] = {
            "neo4j_configured": bool(self.neo4j_uri and self.neo4j_password and "CHANGE_ME" not in self.neo4j_password),
            "neo4j_connected": False,
            "neo4j_counts": {},
            "sqlite_ready": sql_store.is_ready(),
            "embedding_model": EMBEDDING_MODEL_NAME,
            "typology_cache_count": len(self._load_cached_typologies()),
        }
        driver = self._get_driver()
        if driver is not None:
            try:
                with driver.session(database=self.neo4j_database) as session:
                    n_tx = session.run("MATCH (t:Transaction) RETURN count(t) AS c").single()["c"]
                    n_rel = session.run("MATCH ()-[r:SENT_TO]->() RETURN count(r) AS c").single()["c"]
                    n_typ = session.run("MATCH (p:Typology) RETURN count(p) AS c").single()["c"]
                    status["neo4j_connected"] = True
                    status["neo4j_counts"] = {
                        "transactions": int(n_tx),
                        "sent_to_edges": int(n_rel),
                        "typologies": int(n_typ),
                    }
            except Exception as exc:
                status["neo4j_error"] = str(exc)
        return status

    def query_fraud_ring(
        self,
        tx_id: str,
        max_hops: int = 3,
        min_risk: float = 0.0,
        limit: int = 60,
    ) -> Dict[str, Any]:
        """
        Executes a parameterized multi-hop Cypher query in Neo4j AuraDB to recover
        connected transaction rings/chains around tx_id.
        """
        max_hops = max(1, min(int(max_hops), 4))
        limit = max(1, min(int(limit), 150))
        driver = self._get_driver()

        if driver is not None:
            try:
                cypher = f"""
                MATCH (center:Transaction {{tx_id: $tx_id}})
                OPTIONAL MATCH p = (center)-[:SENT_TO*1..{max_hops}]-(nb:Transaction)
                WHERE nb.hybrid_prob >= $min_risk
                WITH center, collect(DISTINCT nb)[0..$limit] AS neighbors
                WITH [center] + neighbors AS sub_nodes
                UNWIND sub_nodes AS n
                WITH collect(DISTINCT n) AS uniq_nodes
                OPTIONAL MATCH (a:Transaction)-[r:SENT_TO]->(b:Transaction)
                WHERE a IN uniq_nodes AND b IN uniq_nodes
                RETURN
                    [x IN uniq_nodes | {{
                        tx_id: x.tx_id,
                        time_step: x.time_step,
                        label: x.label,
                        gnn_prob: x.gnn_prob,
                        hgb_prob: x.hgb_prob,
                        hybrid_prob: x.hybrid_prob,
                        risk_level: x.risk_level,
                        in_degree: x.in_degree,
                        out_degree: x.out_degree
                    }}] AS nodes,
                    collect(DISTINCT {{
                        source: a.tx_id,
                        target: b.tx_id,
                        time_step: r.time_step
                    }}) AS edges
                """
                with driver.session(database=self.neo4j_database) as session:
                    rec = session.run(
                        cypher, tx_id=str(tx_id), min_risk=float(min_risk), limit=limit
                    ).single()
                    if rec is not None:
                        nodes = rec["nodes"] or []
                        edges = [e for e in (rec["edges"] or []) if e["source"] and e["target"]]
                        high_risk_nbs = [
                            n for n in nodes if n["tx_id"] != str(tx_id) and (n.get("hybrid_prob") or 0) >= 0.70
                        ]
                        illicit_nbs = [
                            n for n in nodes if n["tx_id"] != str(tx_id) and n.get("label") == "illicit"
                        ]
                        return {
                            "source": "neo4j_aura",
                            "center_tx_id": str(tx_id),
                            "max_hops": max_hops,
                            "node_count": len(nodes),
                            "edge_count": len(edges),
                            "high_risk_neighbors": len(high_risk_nbs),
                            "known_illicit_neighbors": len(illicit_nbs),
                            "nodes": nodes,
                            "edges": edges,
                        }
            except Exception as exc:
                fallback = self._sql_neighborhood_fallback(tx_id, min_risk, limit)
                fallback["neo4j_error"] = str(exc)
                return fallback

        return self._sql_neighborhood_fallback(tx_id, min_risk, limit)

    def _sql_neighborhood_fallback(
        self, tx_id: str, min_risk: float = 0.0, limit: int = 60
    ) -> Dict[str, Any]:
        """1-hop SQLite fallback if Neo4j Aura is unreachable."""
        center = sql_store.get_transaction_summary(tx_id)
        if not center:
            return {
                "source": "not_found",
                "center_tx_id": str(tx_id),
                "node_count": 0,
                "edge_count": 0,
                "nodes": [],
                "edges": [],
            }
        safe_id = "".join(ch for ch in str(tx_id) if ch.isalnum() or ch in "_-")
        e_res = sql_store.execute_readonly_query(
            f"""
            SELECT src_tx_id AS source, dst_tx_id AS target, time_step
            FROM tx_edges
            WHERE src_tx_id = '{safe_id}' OR dst_tx_id = '{safe_id}'
            LIMIT {int(limit)}
            """
        )
        edges = e_res.get("rows", []) if e_res.get("ok") else []
        nb_ids = {safe_id}
        for e in edges:
            nb_ids.add(e["source"])
            nb_ids.add(e["target"])
        in_clause = ",".join(f"'{i}'" for i in sorted(nb_ids))
        n_res = sql_store.execute_readonly_query(
            f"""
            SELECT tx_id, time_step, label, gnn_prob, hgb_prob, hybrid_prob, risk_level, in_degree, out_degree
            FROM transactions
            WHERE tx_id IN ({in_clause}) AND hybrid_prob >= {float(min_risk)}
            """
        )
        nodes = n_res.get("rows", []) if n_res.get("ok") else [center]
        return {
            "source": "sqlite_fallback",
            "center_tx_id": str(tx_id),
            "max_hops": 1,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "high_risk_neighbors": sum(1 for n in nodes if n["tx_id"] != safe_id and n["hybrid_prob"] >= 0.70),
            "known_illicit_neighbors": sum(1 for n in nodes if n["tx_id"] != safe_id and n["label"] == "illicit"),
            "nodes": nodes,
            "edges": edges,
        }

    def retrieve_typologies(self, query: str, top_k: int = 3) -> Dict[str, Any]:
        """
        Embeds query with Hugging Face all-MiniLM-L6-v2 and runs cosine similarity
        search against Neo4j native vector index (`typology_embedding_idx`), with
        offline NumPy fallback.
        """
        top_k = max(1, min(int(top_k), 6))
        embedder = self._get_embedder()
        q_vec = embedder.encode([query], normalize_embeddings=True)[0].tolist()

        driver = self._get_driver()
        if driver is not None:
            try:
                with driver.session(database=self.neo4j_database) as session:
                    rows = session.run(
                        """
                        CALL db.index.vector.queryNodes('typology_embedding_idx', $k, $embedding)
                        YIELD node AS p, score
                        RETURN p.id AS id, p.name AS name, p.category AS category,
                               p.severity AS severity, p.fatf_ref AS fatf_ref,
                               p.description AS description, p.graph_indicators AS graph_indicators,
                               p.mitigation AS mitigation, score
                        ORDER BY score DESC
                        """,
                        k=top_k,
                        embedding=q_vec,
                    ).data()
                    if rows:
                        return {
                            "source": "neo4j_vector_index",
                            "embedding_model": EMBEDDING_MODEL_NAME,
                            "query": query,
                            "matches": [
                                {**r, "similarity": round(float(r.pop("score")), 4)} for r in rows
                            ],
                        }
            except Exception:
                pass

        # Offline cosine similarity fallback using cached HF embeddings
        cached = self._load_cached_typologies()
        q_arr = np.array(q_vec, dtype=np.float32)
        scored = []
        for item in cached:
            vec = np.array(item["embedding"], dtype=np.float32)
            sim = float(np.dot(q_arr, vec) / (np.linalg.norm(q_arr) * np.linalg.norm(vec) + 1e-8))
            clean = {k: v for k, v in item.items() if k != "embedding"}
            scored.append({**clean, "similarity": round(sim, 4)})
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return {
            "source": "local_cosine_fallback",
            "embedding_model": EMBEDDING_MODEL_NAME,
            "query": query,
            "matches": scored[:top_k],
        }

    def hybrid_graphrag_context(
        self, tx_id: str, question: Optional[str] = None, max_hops: int = 3
    ) -> Dict[str, Any]:
        """Builds a complete grounded context combining Neo4j ring + SQL record + HF RAG playbooks."""
        tx_summary = sql_store.get_transaction_summary(tx_id)
        ring = self.query_fraud_ring(tx_id=tx_id, max_hops=max_hops, min_risk=0.0, limit=50)

        rag_query = question or (
            f"Bitcoin transaction risk level {tx_summary.get('risk_level', 'Unknown')}, "
            f"in_degree={tx_summary.get('in_degree', 0)}, out_degree={tx_summary.get('out_degree', 0)}, "
            f"high_risk_neighbors={ring.get('high_risk_neighbors', 0)}, "
            f"known_illicit_neighbors={ring.get('known_illicit_neighbors', 0)}, "
            f"graph layering or consolidation typology"
        )
        typologies = self.retrieve_typologies(rag_query, top_k=3)

        return {
            "tx_id": str(tx_id),
            "transaction_record": tx_summary,
            "fraud_ring": ring,
            "retrieved_typologies": typologies,
        }


graphrag_engine = GraphRAGEngine()
