from typing import Any, Dict, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from src.core.graphrag_engine import graphrag_engine
from src.core.sql_store import sql_store

router = APIRouter(prefix="/graphrag", tags=["GraphRAG & Neo4j Intelligence"])


class TypologySearchRequest(BaseModel):
    query: str
    top_k: int = Field(3, ge=1, le=6)


class ReadonlySQLRequest(BaseModel):
    sql: str
    max_rows: int = Field(50, ge=1, le=200)


class HybridContextRequest(BaseModel):
    tx_id: str
    question: Optional[str] = None
    max_hops: int = Field(3, ge=1, le=4)


@router.get("/status", response_model=Dict[str, Any])
def get_graphrag_status():
    return graphrag_engine.get_status()


@router.get("/ring/{tx_id}", response_model=Dict[str, Any])
def get_fraud_ring(
    tx_id: str,
    max_hops: int = Query(3, ge=1, le=4),
    min_risk: float = Query(0.0, ge=0.0, le=1.0),
    limit: int = Query(60, ge=1, le=150),
):
    return graphrag_engine.query_fraud_ring(
        tx_id=tx_id, max_hops=max_hops, min_risk=min_risk, limit=limit
    )


@router.post("/typologies/search", response_model=Dict[str, Any])
def search_typologies(req: TypologySearchRequest):
    return graphrag_engine.retrieve_typologies(query=req.query, top_k=req.top_k)


@router.post("/context", response_model=Dict[str, Any])
def get_hybrid_context(req: HybridContextRequest):
    return graphrag_engine.hybrid_graphrag_context(
        tx_id=req.tx_id, question=req.question, max_hops=req.max_hops
    )


@router.get("/sql/schema", response_model=Dict[str, Any])
def get_sql_schema():
    return {"ready": sql_store.is_ready(), "schema": sql_store.get_schema_summary()}


@router.post("/sql/query", response_model=Dict[str, Any])
def run_readonly_sql(req: ReadonlySQLRequest):
    return sql_store.execute_readonly_query(sql=req.sql, max_rows=req.max_rows)
