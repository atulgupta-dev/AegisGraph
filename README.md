<div align="center">

# AegisGraph

### Autonomous GraphRAG & GNN Fraud Triage Agent

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](./LICENSE)
[![Python 3.10](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch Geometric](https://img.shields.io/badge/PyTorch_Geometric-2.8.1-EE4C2C?logo=pytorch&logoColor=white)](https://pytorch-geometric.readthedocs.io/)
[![Neo4j AuraDB](https://img.shields.io/badge/Neo4j-AuraDB_GraphRAG-008CC1?logo=neo4j&logoColor=white)](https://neo4j.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-1C3C3C)](https://www.langchain.com/langgraph)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18.3_&_Cytoscape-61DAFB?logo=react&logoColor=black)](https://reactjs.org/)
[![Tests](https://img.shields.io/badge/Tests-64%2F64_Passing-10B981)](./apps/api/tests)

**An end-to-end financial crime intelligence system combining temporal Graph Neural Networks (PyTorch Geometric), Neo4j AuraDB GraphRAG, Hugging Face semantic embeddings, read-only SQL analytics, and a LangGraph multi-step triage agent with adversarial critic verification.**

[Live Demo](https://aegisgraph-delta.vercel.app) · [API Docs](https://aegisgraph-api-l39w.onrender.com/docs) · [Architecture](#architecture) · [Verified Benchmarks](#verified-benchmarks) · [Quick Start](#quick-start) · [Live Agent Example](#live-agent-triage-example) · [API Endpoints](#key-api-endpoints)

---

## Live Deployment

| Service | URL | Hosting |
| :--- | :--- | :--- |
| **Web Workbench** | [aegisgraph-delta.vercel.app](https://aegisgraph-delta.vercel.app) | Vercel (Vite + React 18) |
| **FastAPI Backend** | [aegisgraph-api-l39w.onrender.com](https://aegisgraph-api-l39w.onrender.com) | Render Free (lightweight API + Neo4j AuraDB + LangGraph) |
| **OpenAPI Swagger Docs** | [aegisgraph-api-l39w.onrender.com/docs](https://aegisgraph-api-l39w.onrender.com/docs) | Render Free |

> *Note:* Render Free sleeps after 15 minutes of inactivity (first request wakes in ~30–50s) and omits heavy `torch`/`sentence-transformers` packages and the local SQLite file to stay within 512 MB RAM. Full GPU GNN training, `input x gradient` attribution, and the 203K-row SQLite store run locally via the Quick Start below.

</div>

---

## Why AegisGraph?

Opaque fraud scores (e.g., `risk = 0.99`) do not give compliance teams auditable proof. **AegisGraph** bridges graph machine learning and grounded multi-agent investigation:

1. **Temporal Graph ML Risk Scoring (`PyTorch Geometric`):** Trains and compares `GraphSAGE`, multi-head `GAT`, tabular `HistGradientBoostingClassifier`, and a calibrated **Hybrid Fusion** ensemble on the real **Elliptic Bitcoin** transaction graph (`203,769` nodes, strict temporal split, zero data leakage).
2. **GraphRAG Knowledge Layer (`Neo4j AuraDB` + `Hugging Face`):** Indexes high-signal transaction subgraphs in Neo4j AuraDB for multi-hop Cypher fraud-ring queries alongside `sentence-transformers/all-MiniLM-L6-v2` (384-dim) typology playbook embeddings in a native Neo4j vector index.
3. **Read-Only SQL Analytics (`SQLite`):** Persists all `203,769` scored transactions and `234,355` directed edges behind a validated read-only SQL guardrail (`SELECT`/`WITH` only; blocks mutating keywords and multi-statement queries).
4. **Autonomous LangGraph Triage Agent (`Gemini` + Tool Calling):** Runs a bounded `StateGraph` (`supervisor -> investigator <-> tools -> critic_verifier -> report_composer -> END`) that calls all four live engines, runs a Devil's Advocate counter-hypothesis + anti-hallucination citation check, and anchors the final dossier with a SHA-256 hash.
5. **Interactive Workbench (`React 18` + `Cytoscape.js`):** 12-module compliance UI with graph exploration, alert triage, live SSE investigation streaming, evidence vault, and regulatory export.

---

## Architecture

```mermaid
flowchart TD
    UI["React 18 + Cytoscape.js Workbench (:3000)"] --> API["FastAPI REST + SSE Backend (:8000)"]

    subgraph ML["1. Temporal Graph ML (PyTorch 2.6 + CUDA)"]
        Data["EllipticBitcoinDataset (203,769 nodes / 234,355 edges)"]
        GNN["GraphSAGE + 4-Head GAT (PyG)"]
        HGB["Tabular HistGradientBoosting + Isotonic Calibration"]
        Grad["Input x Gradient Feature Attribution"]
        Data --> GNN
        Data --> HGB
        GNN --> Grad
        HGB --> Grad
    end

    subgraph GRAG["2. GraphRAG & Analytics Stores"]
        Neo["Neo4j AuraDB (6,000 tx nodes / 6,972 :SENT_TO edges)"]
        Vec["HF all-MiniLM-L6-v2 (384-dim Vector Index)"]
        SQL["SQLite Read-Only Store (203,769 scored rows)"]
    end

    subgraph Agent["3. LangGraph Multi-Step Triage Agent"]
        Sup["A-01 Supervisor"]
        Inv["Investigator (Gemini Tool Calling)"]
        Tools["Live Tools: GNN / Cypher / SQL / Vector RAG"]
        Critic["E-26 Risk Critic & E-25 Evidence Verifier"]
        Rep["F-31 Composer -> SHA-256 Evidence Vault"]
        Sup --> Inv
        Inv <--> Tools
        Inv --> Critic
        Critic --> Rep
    end

    API --> Data
    API --> Neo
    API --> Sup
    Tools --> Grad
    Tools --> Neo
    Tools --> Vec
    Tools --> SQL
```

---

## Verified Benchmarks

Every metric below is **actually measured** on the held-out future test split of **`EllipticBitcoinDataset`** and saved in [`apps/api/models/metrics.json`](./apps/api/models/metrics.json).

### Dataset & Strict Temporal Split
- **Total graph:** `203,769` Bitcoin transactions, `234,355` directed edges (`468,710` bidirectional within-timestep message-passing edges), `165` node features (`93` local + `72` 1-hop aggregated neighbor features).
- **Zero temporal leakage verified:** `0` cross-timestep edges.
- **Labels:** `42,019` licit (`0`), `4,545` illicit (`1`), `157,205` unknown (`2`, kept for message passing only).
- **Split:**
  - Train (steps `1–30`): `26,905` labeled (`2,954` illicit / `23,951` licit)
  - Validation (steps `31–34`): `2,989` labeled (`508` illicit / `2,481` licit) — used for early stopping, isotonic calibration, threshold tuning, and fusion weight selection
  - Test (steps `35–49`): `16,670` labeled (`1,083` illicit / `15,587` licit)

### Held-Out Test Results (steps `35–49`, NVIDIA GeForce RTX 2050)

**Calibrated (Isotonic Regression fitted strictly on val steps `31–34`):**

| Model | Val PR-AUC | Test PR-AUC | ROC-AUC | F1 | Precision | Recall | P@100 | R@100 | Brier | Threshold |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Tabular HGB** (features only) | — | `0.7725` | `0.8950` | **`0.7570`** | **`0.7888`** | `0.7276` | **`1.0000`** | `0.0923` | `0.0251` | `0.34` |
| **GraphSAGE 2-Layer (PyG)** | `0.9194` | `0.6052` | `0.9061` | `0.5589` | `0.4978` | `0.6371` | `0.9900` | `0.0914` | `0.0443` | `0.34` |
| **GAT 2-Layer, 4-Head (PyG)** | `0.9222` | `0.6099` | `0.8998` | `0.6133` | `0.6744` | `0.5623` | `0.9800` | `0.0905` | `0.0408` | `0.41` |
| **Hybrid Fusion (`0.95*HGB + 0.05*GAT`)** | **`0.9930`** | **`0.7875`** | **`0.9241`** | `0.7565` | `0.7866` | **`0.7285`** | **`1.0000`** | **`0.0923`** | **`0.0246`** | `0.35` |

**Raw (Pre-Calibration, `threshold = 0.50`):**

| Model | Test PR-AUC | ROC-AUC | F1 | Precision | Recall | P@100 | Brier |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Tabular HGB** | `0.7905` | `0.9262` | `0.6393` | `0.5582` | `0.7479` | `1.0000` | `0.0423` |
| **GraphSAGE 2-Layer (PyG)** | `0.6348` | `0.9073` | `0.5427` | `0.4648` | `0.6519` | `1.0000` | `0.0582` |
| **GAT 2-Layer, 4-Head (PyG)** | `0.6243` | `0.9015` | `0.5485` | `0.4848` | `0.6316` | `0.9700` | `0.0534` |

> **Key engineering findings:**
> - **Isotonic calibration** sharply reduced Brier error across all three models (HGB `0.0423 -> 0.0251`, GraphSAGE `0.0582 -> 0.0443`, GAT `0.0534 -> 0.0408`) and lifted thresholded F1 (HGB `+11.8 pts`, GAT `+6.5 pts`). Because isotonic regression is a step function, probability ties slightly lower calibrated PR-AUC relative to raw ranking scores while delivering much better probability calibration and F1.
> - **Distribution shift on Elliptic:** GNNs reach `0.9194–0.9222` val PR-AUC (steps `31–34`) and drop to `0.6052–0.6099` on future steps `35–49`, while the **Hybrid Fusion** model achieves the best overall **ROC-AUC (`0.9241`)**, **P@100 (`1.0000`)**, **calibrated PR-AUC (`0.7875`)**, and **Brier score (`0.0246`)**.

### Ablation: Directed vs Bidirectional Within-Timestep Edges

| Model | Directed Test PR-AUC | Bidirectional Test PR-AUC | Gain |
| :--- | :---: | :---: | :---: |
| **GraphSAGE (PyG)** | `0.5274` | **`0.6052`** | **`+7.78 pts`** |
| **GAT 4-Head (PyG)** | `0.5638` | **`0.6099`** | **`+4.61 pts`** |

### Training & Inference Speed (RTX 2050, 4 GB VRAM)

| Model | Train Time | Best Epoch | Inference Latency |
| :--- | :---: | :---: | :---: |
| **Tabular HGB** | `1.92 s` | — | `123.56 ms` (`16,670` test nodes) |
| **GraphSAGE (PyG)** | `21.33 s` | `95` | `73.30 ms` (all `203,769` nodes) |
| **GAT 4-Head (PyG)** | `87.78 s` | `195` | `108.45 ms` (all `203,769` nodes) |

---

## Live Agent Triage Example

Real end-to-end LangGraph execution on held-out test transaction **`115723284`** (time step `38/49`, ground-truth label: `illicit`):

1. **`score_entity_gnn`** -> GAT raw `0.9914`, calibrated hybrid **`0.999`**, Brier **`0.0246`**, top gradient drivers: 1-hop agg features `#49` & `#55`, local features `#53` & `#55`.
2. **`query_neo4j_fraud_ring`** (3-hop Cypher on Neo4j AuraDB) -> **`41` nodes, `42` edges, `16` high-risk neighbors, `15` known illicit neighbors** (at `limit=40`).
3. **`run_readonly_sql`** -> Agent issued `SELECT * FROM transactions WHERE tx_id = '115723284';` against the `203,769`-row SQLite database.
4. **`search_aml_typologies`** (Hugging Face `all-MiniLM-L6-v2` + Neo4j vector index) -> Matched **`TYP-05` (Darknet Market / Mixer Obfuscation)** and **`TYP-03` (Funnel-In / Fan-In Consolidation)**.
5. **`critic_verifier` (`E-26` / `E-25`)** -> Tested commercial wallet-batching counter-hypothesis, verified cited transaction IDs and metrics against tool outputs (`0` hallucinated citations), and recommended **`ESCALATE_SAR`**.
6. **`report_composer` (`F-31`)** -> Anchored forensic dossier to the SHA-256 evidence vault (human sign-off required before any regulatory filing).

---

## Tech Stack

- **Graph ML:** PyTorch `2.6.0+cu124`, PyTorch Geometric `2.8.1` (`SAGEConv`, `GATConv`), `scikit-learn` (`HistGradientBoostingClassifier`, `IsotonicRegression`), `pandas`, `numpy`
- **GraphRAG & Storage:** Neo4j AuraDB (`neo4j` driver, Cypher, native cosine vector index), Hugging Face `sentence-transformers/all-MiniLM-L6-v2` (384 dims), SQLite (read-only validated store)
- **Agent Orchestration:** LangGraph `1.2.25`, `langchain-core`, `langchain-google-genai` (`gemini-3.5-flash-lite` / `gemini-3.5-flash`)
- **Backend & API:** FastAPI, Uvicorn, Pydantic v2, NetworkX, Server-Sent Events (SSE)
- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS, Cytoscape.js, Lucide Icons
- **Testing:** `pytest` (`45/45` passing locally), `vitest` (`19/19` passing), Playwright E2E config

---

## Quick Start

### Prerequisites
- Python `3.10+` (CUDA GPU optional; CPU also works)
- Node.js `18+` & `npm`
- Optional for full live GraphRAG & LangGraph: Neo4j AuraDB Free credentials and a Gemini API key

### 1. Install Dependencies
```bash
# Backend virtualenv
python -m venv apps/api/.venv
source apps/api/.venv/bin/activate        # Windows PowerShell: .\apps\api\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r apps/api/requirements.txt

# PyTorch: default (macOS / Apple Silicon / CPU)
pip install torch
# Optional (NVIDIA CUDA 12.4 GPU on Linux/Windows):
# pip install torch --index-url https://download.pytorch.org/whl/cu124

pip install torch-geometric scikit-learn pandas numpy joblib neo4j sentence-transformers python-dotenv langgraph langchain-core langchain-google-genai

# Frontend
npm install
```

### 2. Configure Environment
```bash
cp .env.example .env
```
Fill in `.env` with your Neo4j AuraDB and LLM credentials (never commit `.env`):
```env
NEO4J_URI="neo4j+s://<your-instance>.databases.neo4j.io"
NEO4J_USER="neo4j"
NEO4J_PASSWORD="<your-password>"
NEO4J_DATABASE="<your-db>"
GEMINI_API_KEY="<your-gemini-api-key>"
```

### 3. Train GNN Models & Load GraphRAG Stores
```bash
# Downloads EllipticBitcoinDataset, trains HGB + GraphSAGE + GAT, saves checkpoints & metrics.json
python apps/api/scripts/train_gnn.py

# Scores all 203,769 nodes, seeds SQLite, embeds typologies with HF, and loads Neo4j AuraDB
python apps/api/scripts/load_stores.py
```

### 4. Run Backend & Frontend
```bash
# Terminal 1 — FastAPI (:8000)
PYTHONPATH=apps/api uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — React Workbench (:3000)
npm run dev
```
- **Workbench UI:** `http://localhost:3000`
- **OpenAPI Docs:** `http://localhost:8000/docs`

### 5. Run Tests
```bash
PYTHONPATH=apps/api pytest apps/api/tests/ -v   # 45/45 passing locally
npm test -- --run                               # 19/19 passing
npm run build                                   # TypeScript + Vite production build
```

---

## Key API Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/risk/score` | Real PyTorch GAT + HGB hybrid inference + `input x gradient` drivers |
| `GET` | `/api/v1/benchmarks/leaderboard` | Real held-out temporal Elliptic metrics from `metrics.json` |
| `GET` | `/api/v1/graphrag/status` | Live Neo4j AuraDB, SQLite, and embedding cache status |
| `GET` | `/api/v1/graphrag/ring/{tx_id}` | Multi-hop Cypher fraud-ring traversal (`max_hops=1..4`) |
| `POST` | `/api/v1/graphrag/typologies/search` | Hugging Face + Neo4j vector index semantic RAG search |
| `POST` | `/api/v1/graphrag/sql/query` | Validated read-only SQLite query (`SELECT`/`WITH` only) |
| `POST` | `/api/v1/investigations/run` | Runs live LangGraph + Gemini multi-step triage for Elliptic `tx_id`s |
| `GET` | `/api/v1/investigations/stream/{case_id}` | Live SSE event stream of agent, tool, critic, and score updates |
| `POST` | `/api/v1/evidence/deposit` | Deposits SHA-256 hashed proof into the evidence vault |

---

## Governance & Limitations

- **Human-in-the-loop only:** AegisGraph is a decision-support tool and never autonomously freezes accounts or files regulatory SARs.
- **Scope:** Real ML, Neo4j AuraDB, vector RAG, SQLite, and LangGraph execution run on the **Elliptic Bitcoin** dataset (`tx_id`s). Legacy synthetic AMLSim demo IDs (`TR-*`) remain supported via a structural NetworkX fallback so the original workbench UI views remain navigable.
- **Secrets & artifacts excluded:** `.env`, `Neo4j-*.txt`, raw datasets (`apps/api/data/`), and binary model weights (`*.pt`, `*.joblib`) are gitignored.

---

## License

Licensed under the **Apache License, Version 2.0**. See [`LICENSE`](./LICENSE) for full terms and copyright notices.
