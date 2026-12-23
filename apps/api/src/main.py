"""
AegisGraph — Autonomous GraphRAG & GNN Fraud Triage API
FastAPI Service for Temporal Graph ML, Neo4j AuraDB GraphRAG, and LangGraph Multi-Agent Orchestration.
"""

import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.api.v1.router import api_router

app = FastAPI(
    title="AegisGraph Intelligence API",
    description="Autonomous GraphRAG & GNN Fraud Triage Engine (PyG, Neo4j AuraDB, LangGraph, Gemini)",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS configuration for local dev and deployed Vercel frontend
default_origins = [
    "https://aegisgraph-delta.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
extra_origins = [
    o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(default_origins + extra_origins)),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", tags=["System Telemetry"])
def root():
    """Root landing endpoint with quick navigation links."""
    return {
        "service": "AegisGraph Intelligence API",
        "version": "1.0.0",
        "status": "ONLINE",
        "frontend": "https://aegisgraph-delta.vercel.app",
        "endpoints": {
            "docs": "/docs",
            "health": "/health",
            "benchmarks": "/api/v1/benchmarks/leaderboard",
            "graphrag_status": "/api/v1/graphrag/status",
        },
    }


@app.get("/health", tags=["System Telemetry"])
def healthcheck():
    """Liveness and readiness probe for Docker / Render / Kubernetes."""
    return {
        "status": "HEALTHY",
        "service": "aegisgraph-intelligence-api",
        "version": "1.0.0",
        "subsystems": {
            "graph_engine": "ONLINE",
            "detection_ml": "ONLINE",
            "multi_agent_supervisor": "ONLINE",
            "cryptographic_vault": "ONLINE",
        },
    }

# Mount API V1
app.include_router(api_router, prefix="/api")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("src.main:app", host="0.0.0.0", port=8000, reload=True)
