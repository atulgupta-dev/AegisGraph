"""
FraudGraph AI — Phase 3 Real LangGraph Multi-Step Fraud Triage Agent
Graph topology:
    supervisor -> investigator <-> tools -> critic_verifier -> report_composer -> END

Real Tools (bound to Gemini via LangChain tool calling):
  1. score_entity_gnn       — PyTorch Geometric GAT + HGB hybrid inference + gradient attribution
  2. query_neo4j_fraud_ring — Parameterized multi-hop Cypher traversal on Neo4j AuraDB
  3. run_readonly_sql       — Validated read-only SQLite query over 203,769 Elliptic transactions
  4. search_aml_typologies  — Hugging Face all-MiniLM-L6-v2 + Neo4j native vector index RAG
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Dict, Iterator, List, Literal, TypedDict

import certifi
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from src.core.evidence_vault import evidence_vault
from src.core.graphrag_engine import graphrag_engine
from src.core.ml_engine import risk_ml_engine
from src.core.sql_store import sql_store

API_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = API_DIR.parent.parent

# Ensure Gemini HTTPS & Neo4j TLS both see certifi root bundle on Windows
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
load_dotenv(REPO_ROOT / ".env")

DEFAULT_GEMINI_MODELS = [
    os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    "gemini-3.5-flash",
    "gemini-flash-latest",
]


# ---------------------------------------------------------------------------
# 1. Real LangChain Tools wired to our Phase 1 & Phase 2 engines
# ---------------------------------------------------------------------------

@tool
def score_entity_gnn(tx_id: str) -> str:
    """
    Runs real PyTorch Geometric GAT + Tabular HGB hybrid risk scoring and
    input x gradient feature attribution on an Elliptic Bitcoin transaction ID.
    Returns calibrated risk probability, Brier uncertainty, top 5 driving features,
    and structural risk signals.
    """
    res = risk_ml_engine.score_entity(entity_id=str(tx_id), dataset="elliptic_plus_plus")
    return json.dumps(res)


@tool
def query_neo4j_fraud_ring(tx_id: str, max_hops: int = 3) -> str:
    """
    Executes a multi-hop Cypher traversal in Neo4j AuraDB around tx_id (1-4 hops)
    to detect connected fraud rings, high-risk neighbors, and known illicit nodes.
    """
    ring = graphrag_engine.query_fraud_ring(
        tx_id=str(tx_id), max_hops=int(max_hops), min_risk=0.0, limit=40
    )
    # Trim node list so LLM context stays crisp & grounded
    compact = {
        "source": ring.get("source"),
        "center_tx_id": ring.get("center_tx_id"),
        "max_hops": ring.get("max_hops"),
        "node_count": ring.get("node_count"),
        "edge_count": ring.get("edge_count"),
        "high_risk_neighbors": ring.get("high_risk_neighbors"),
        "known_illicit_neighbors": ring.get("known_illicit_neighbors"),
        "top_neighbors": sorted(
            [n for n in ring.get("nodes", []) if n.get("tx_id") != str(tx_id)],
            key=lambda x: float(x.get("hybrid_prob") or 0.0),
            reverse=True,
        )[:10],
    }
    return json.dumps(compact)


@tool
def run_readonly_sql(sql: str) -> str:
    """
    Runs a READ-ONLY SELECT/WITH SQLite query across the Elliptic database
    (tables: transactions [203,769 rows], tx_edges [234,355 rows], typology_playbooks [6 rows]).
    Columns in `transactions`: tx_id, node_idx, time_step, label, split,
    gnn_raw_prob, gnn_prob, hgb_prob, hybrid_prob, risk_level, in_degree, out_degree.
    Columns in `tx_edges`: src_tx_id, dst_tx_id, time_step.
    """
    res = sql_store.execute_readonly_query(sql=sql, max_rows=20)
    return json.dumps(res)


@tool
def search_aml_typologies(query: str, top_k: int = 3) -> str:
    """
    Semantic RAG search over AML/crypto fraud typology playbooks using Hugging Face
    all-MiniLM-L6-v2 embeddings and Neo4j native vector index cosine similarity.
    """
    res = graphrag_engine.retrieve_typologies(query=query, top_k=int(top_k))
    return json.dumps(res)


TRIAGE_TOOLS = [
    score_entity_gnn,
    query_neo4j_fraud_ring,
    run_readonly_sql,
    search_aml_typologies,
]


# ---------------------------------------------------------------------------
# 2. LangGraph State Definition
# ---------------------------------------------------------------------------

class FraudTriageState(TypedDict):
    case_id: str
    tx_id: str
    dataset: str
    priority: str
    messages: Annotated[List[BaseMessage], add_messages]
    tool_rounds: int
    max_tool_rounds: int
    tool_calls_log: List[Dict[str, Any]]
    collected_tx_ids: List[str]
    risk_score: float
    gnn_raw_score: float
    critic_verdict: str
    critic_summary: str
    final_synthesis: str
    recommended_action: str
    evidence_sha256: str


# ---------------------------------------------------------------------------
# 3. Helpers
# ---------------------------------------------------------------------------

def _get_llm(model_name: str | None = None, temperature: float = 0.1) -> ChatGoogleGenerativeAI:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing in .env")
    chosen = model_name or DEFAULT_GEMINI_MODELS[0]
    return ChatGoogleGenerativeAI(
        model=chosen,
        google_api_key=api_key,
        temperature=temperature,
        max_retries=2,
        timeout=45,
    )


def _invoke_with_fallback(messages: List[BaseMessage], tools=None, temperature: float = 0.1):
    """Tries configured Gemini Flash model and falls back across Flash variants if unavailable."""
    last_err: Exception | None = None
    seen = set()
    for name in DEFAULT_GEMINI_MODELS:
        if not name or name in seen:
            continue
        seen.add(name)
        try:
            llm = _get_llm(model_name=name, temperature=temperature)
            runnable = llm.bind_tools(tools) if tools else llm
            return runnable.invoke(messages), name
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")


def _extract_numeric_ids(text: str) -> List[str]:
    return sorted(set(re.findall(r"\b\d{6,12}\b", text)))


def _now_hms() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "\n".join(parts)
    return str(content)


# ---------------------------------------------------------------------------
# 4. LangGraph Nodes
# ---------------------------------------------------------------------------

def _supervisor_node(state: FraudTriageState) -> Dict[str, Any]:
    tx_id = state["tx_id"]
    case_id = state["case_id"]
    sys_msg = SystemMessage(
        content=(
            "You are A-01 Master Fraud Investigation Supervisor inside FraudGraph AI, "
            "an institutional AML & crypto financial crime platform.\n"
            "You have 4 REAL tools:\n"
            "1. score_entity_gnn(tx_id) — PyTorch Geometric GAT + HGB risk scorer with gradient drivers\n"
            "2. query_neo4j_fraud_ring(tx_id, max_hops) — live Neo4j AuraDB multi-hop Cypher ring detector\n"
            "3. run_readonly_sql(sql) — live SQLite query over 203,769 Elliptic transactions & 234,355 edges\n"
            "4. search_aml_typologies(query, top_k) — Hugging Face vector RAG over FATF/FinCEN playbooks\n\n"
            "PROTOCOL:\n"
            "- Call score_entity_gnn, query_neo4j_fraud_ring, run_readonly_sql (to inspect degree/time_step/"
            "split/label stats around this tx_id), and search_aml_typologies BEFORE writing findings.\n"
            "- Never invent transaction IDs, amounts, or scores. Cite ONLY exact numbers from tool outputs.\n"
            "- Keep your final investigator brief concise (under 200 words), structured, and evidence-cited."
        )
    )
    user_msg = HumanMessage(
        content=(
            f"Case {case_id} (Priority: {state['priority']}). "
            f"Investigate Bitcoin transaction tx_id='{tx_id}' in the Elliptic dataset. "
            "Gather GNN risk score, Neo4j multi-hop neighborhood, SQL statistics, and matching AML typologies."
        )
    )
    return {
        "messages": [sys_msg, user_msg],
        "tool_rounds": 0,
        "tool_calls_log": [],
        "collected_tx_ids": [tx_id],
    }


def _investigator_node(state: FraudTriageState) -> Dict[str, Any]:
    response, model_used = _invoke_with_fallback(state["messages"], tools=TRIAGE_TOOLS, temperature=0.1)
    # Record any tool call intent metadata
    tool_calls_log = list(state.get("tool_calls_log", []))
    if getattr(response, "tool_calls", None):
        for tc in response.tool_calls:
            tool_calls_log.append(
                {
                    "tool": tc["name"],
                    "args": tc.get("args", {}),
                    "model": model_used,
                    "timestamp": _now_hms(),
                }
            )
    return {
        "messages": [response],
        "tool_rounds": state.get("tool_rounds", 0) + (1 if getattr(response, "tool_calls", None) else 0),
        "tool_calls_log": tool_calls_log,
    }


def _route_after_investigator(state: FraudTriageState) -> Literal["tools", "critic_verifier"]:
    last = state["messages"][-1]
    if (
        getattr(last, "tool_calls", None)
        and state.get("tool_rounds", 0) <= state.get("max_tool_rounds", 3)
    ):
        return "tools"
    return "critic_verifier"


def _tools_wrapper_node(state: FraudTriageState) -> Dict[str, Any]:
    """Executes tool calls via LangGraph ToolNode and extracts verified numbers/IDs into state."""
    tool_node = ToolNode(TRIAGE_TOOLS)
    result = tool_node.invoke(state)
    new_msgs: List[BaseMessage] = result.get("messages", [])

    risk_score = state.get("risk_score", 0.0)
    gnn_raw = state.get("gnn_raw_score", 0.0)
    collected = set(state.get("collected_tx_ids", [state["tx_id"]]))
    logs = list(state.get("tool_calls_log", []))

    for msg in new_msgs:
        if isinstance(msg, ToolMessage):
            content_str = _extract_text(msg.content)
            for tid in _extract_numeric_ids(content_str):
                collected.add(tid)
            # Capture real calibrated score when GNN tool runs
            if msg.name == "score_entity_gnn":
                try:
                    payload = json.loads(content_str)
                    risk_score = float(payload.get("calibrated_risk_score", risk_score))
                    gnn_raw = float(payload.get("raw_model_score", gnn_raw))
                except Exception:
                    pass
            # Attach compact output preview to latest matching log entry
            for entry in reversed(logs):
                if entry.get("tool") == msg.name and "result_preview" not in entry:
                    entry["result_preview"] = content_str[:400]
                    break

    return {
        "messages": new_msgs,
        "risk_score": risk_score,
        "gnn_raw_score": gnn_raw,
        "collected_tx_ids": sorted(collected)[:60],
        "tool_calls_log": logs,
    }


def _critic_verifier_node(state: FraudTriageState) -> Dict[str, Any]:
    """
    Independent E-26 Risk Critic & E-25 Evidence Verifier pass:
      1. Evaluates a legitimate benign counter-hypothesis (e.g. exchange batching / VASP sweep)
      2. Cross-checks claims & cited IDs strictly against tool outputs recorded in state
      3. Outputs a structured verdict
    """
    tool_digest = []
    for msg in state["messages"]:
        if isinstance(msg, ToolMessage):
            tool_digest.append(f"[{msg.name}] {_extract_text(msg.content)[:900]}")

    investigator_text = ""
    for msg in reversed(state["messages"]):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            investigator_text = _extract_text(msg.content)
            break

    critic_prompt = [
        SystemMessage(
            content=(
                "You are E-26 Risk Critic & Devil's Advocate paired with E-25 Forensic Evidence Verifier.\n"
                "Your job is STRICT anti-hallucination verification and adversarial review.\n"
                "Given the REAL tool outputs and investigator summary below:\n"
                "1. Formulate one plausible legitimate counter-hypothesis (e.g., regulated exchange batching, "
                "commercial wallet consolidation, or false-positive graph cluster).\n"
                "2. Evaluate whether the real evidence refutes or supports that counter-hypothesis.\n"
                "3. Check whether every cited tx_id and metric in the investigator brief appears in the tool outputs.\n"
                "4. Respond in strict JSON with keys: "
                '{"verdict": "ESCALATE_SAR"|"ENHANCED_DUE_DILIGENCE"|"DISMISS_FALSE_POSITIVE", '
                '"counter_hypothesis": "...", "grounding_check": "...", "critic_summary": "..."}'
            )
        ),
        HumanMessage(
            content=(
                f"Target tx_id: {state['tx_id']}\n"
                f"Verified tool outputs:\n{chr(10).join(tool_digest)}\n\n"
                f"Investigator brief:\n{investigator_text}\n"
            )
        ),
    ]
    reply, _ = _invoke_with_fallback(critic_prompt, tools=None, temperature=0.1)
    raw = _extract_text(reply.content).strip()

    # Parse JSON safely even if wrapped in markdown fences
    verdict = "ENHANCED_DUE_DILIGENCE"
    critic_summary = raw
    try:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
        parsed = json.loads(cleaned)
        verdict = str(parsed.get("verdict", verdict))
        critic_summary = (
            f"Counter-hypothesis tested: {parsed.get('counter_hypothesis', '')} "
            f"Grounding check: {parsed.get('grounding_check', '')} "
            f"Conclusion: {parsed.get('critic_summary', '')}"
        ).strip()
    except Exception:
        pass

    return {
        "critic_verdict": verdict,
        "critic_summary": critic_summary,
        "final_synthesis": investigator_text or critic_summary,
    }


def _report_composer_node(state: FraudTriageState) -> Dict[str, Any]:
    """Anchors real investigation evidence into SHA-256 Evidence Vault and recommends action."""
    verdict = state.get("critic_verdict", "ENHANCED_DUE_DILIGENCE")
    action_map = {
        "ESCALATE_SAR": "Escalate to MLRO & Prepare Regulatory SAR Filing (Human Sign-Off Required)",
        "ENHANCED_DUE_DILIGENCE": "Place on Enhanced Due Diligence Watchlist & Request Counterparty KYC",
        "DISMISS_FALSE_POSITIVE": "Close Alert as Benign Activity (Archive Audit Proof)",
    }
    recommended = action_map.get(verdict, action_map["ENHANCED_DUE_DILIGENCE"])

    proof_payload = json.dumps(
        {
            "case_id": state["case_id"],
            "tx_id": state["tx_id"],
            "risk_score": state.get("risk_score", 0.0),
            "verdict": verdict,
            "tools_executed": [t["tool"] for t in state.get("tool_calls_log", [])],
            "critic_summary": state.get("critic_summary", "")[:500],
        },
        sort_keys=True,
    )
    ev = evidence_vault.deposit_evidence(
        case_id=state["case_id"],
        title=f"LangGraph Multi-Agent Triage Dossier ({state['tx_id']})",
        evidence_type="agent_triage_dossier",
        raw_content=proof_payload,
        deposited_by="LangGraph A-01/E-26 Agent Pipeline",
    )

    return {
        "recommended_action": recommended,
        "evidence_sha256": ev["sha256_hash"],
    }


# ---------------------------------------------------------------------------
# 5. Build Compiled LangGraph Workflow
# ---------------------------------------------------------------------------

def build_triage_graph():
    wf = StateGraph(FraudTriageState)
    wf.add_node("supervisor", _supervisor_node)
    wf.add_node("investigator", _investigator_node)
    wf.add_node("tools", _tools_wrapper_node)
    wf.add_node("critic_verifier", _critic_verifier_node)
    wf.add_node("report_composer", _report_composer_node)

    wf.set_entry_point("supervisor")
    wf.add_edge("supervisor", "investigator")
    wf.add_conditional_edges(
        "investigator",
        _route_after_investigator,
        {"tools": "tools", "critic_verifier": "critic_verifier"},
    )
    wf.add_edge("tools", "investigator")
    wf.add_edge("critic_verifier", "report_composer")
    wf.add_edge("report_composer", END)
    return wf.compile()


class LangGraphFraudAgent:
    def __init__(self):
        self._graph = None

    @property
    def is_configured(self) -> bool:
        key = os.getenv("GEMINI_API_KEY", "").strip()
        return bool(key and len(key) > 10)

    def _get_graph(self):
        if self._graph is None:
            self._graph = build_triage_graph()
        return self._graph

    def _initial_state(self, case_id: str, entity_id: str, dataset: str, priority: str) -> FraudTriageState:
        return {
            "case_id": case_id,
            "tx_id": str(entity_id),
            "dataset": dataset,
            "priority": priority,
            "messages": [],
            "tool_rounds": 0,
            "max_tool_rounds": 3,
            "tool_calls_log": [],
            "collected_tx_ids": [str(entity_id)],
            "risk_score": 0.0,
            "gnn_raw_score": 0.0,
            "critic_verdict": "ENHANCED_DUE_DILIGENCE",
            "critic_summary": "",
            "final_synthesis": "",
            "recommended_action": "",
            "evidence_sha256": "",
        }

    def run_triage(
        self,
        case_id: str,
        entity_id: str,
        dataset: str = "elliptic_plus_plus",
        priority: str = "High",
    ) -> Dict[str, Any]:
        """Executes the full compiled LangGraph workflow and formats as InvestigationResult."""
        t0 = time.perf_counter()
        graph = self._get_graph()
        state = graph.invoke(
            self._initial_state(case_id, entity_id, dataset, priority),
            config={"recursion_limit": 15},
        )
        total_sec = round(time.perf_counter() - t0, 2)

        steps: List[Dict[str, Any]] = [
            {
                "step_id": "STEP-01",
                "agent_role_id": "A-01",
                "agent_name": "Master Investigation Supervisor (LangGraph)",
                "agent_group": "Orchestration & Planning",
                "status": "completed",
                "finding_summary": (
                    f"Dispatched Gemini LangGraph triage for Elliptic tx {entity_id}. "
                    f"Executed {len(state['tool_calls_log'])} live tool calls across GNN, Neo4j AuraDB, SQLite, and HF Vector RAG."
                ),
                "citations": [str(entity_id)],
                "latency_ms": int(total_sec * 100),
                "timestamp": _now_hms(),
            }
        ]

        for idx, tc in enumerate(state.get("tool_calls_log", []), start=2):
            steps.append(
                {
                    "step_id": f"STEP-{idx:02d}",
                    "agent_role_id": "B-08" if "neo4j" in tc["tool"] else ("D-19" if "gnn" in tc["tool"] else "B-07"),
                    "agent_name": f"Tool: {tc['tool']}",
                    "agent_group": "Live Agentic Tool Calling",
                    "status": "completed",
                    "finding_summary": f"Args={json.dumps(tc.get('args', {}))} | Output={tc.get('result_preview', '')[:220]}",
                    "citations": [str(entity_id)],
                    "latency_ms": 250,
                    "timestamp": tc.get("timestamp", _now_hms()),
                }
            )

        critic_idx = len(steps) + 1
        steps.append(
            {
                "step_id": f"STEP-{critic_idx:02d}",
                "agent_role_id": "E-26",
                "agent_name": "Risk Critic & Devil's Advocate",
                "agent_group": "Evidence, Verification & Defense",
                "status": "completed",
                "finding_summary": state.get("critic_summary", ""),
                "citations": state.get("collected_tx_ids", [str(entity_id)])[:8],
                "latency_ms": 400,
                "timestamp": _now_hms(),
            }
        )

        comp_idx = len(steps) + 1
        steps.append(
            {
                "step_id": f"STEP-{comp_idx:02d}",
                "agent_role_id": "F-31",
                "agent_name": "Forensic Case File Composer",
                "agent_group": "Reporting & Case Management",
                "status": "completed",
                "finding_summary": (
                    f"Verdict: {state.get('critic_verdict')} | "
                    f"SHA-256 Proof: {state.get('evidence_sha256', '')[:20]}..."
                ),
                "citations": [case_id, str(entity_id), f"SHA256-{state.get('evidence_sha256', '')[:16]}"],
                "latency_ms": 150,
                "timestamp": _now_hms(),
            }
        )

        return {
            "case_id": case_id,
            "entity_id": str(entity_id),
            "status": f"Completed ({state.get('critic_verdict')})",
            "lead_analyst": "LangGraph Gemini Agent",
            "risk_score": round(float(state.get("risk_score", 0.0)), 4),
            "assigned_agents_count": len(steps),
            "execution_steps": steps,
            "forensic_synthesis": state.get("final_synthesis", ""),
            "recommended_action": state.get("recommended_action", ""),
            "total_latency_seconds": total_sec,
        }

    def stream_triage(
        self,
        case_id: str,
        entity_id: str,
        dataset: str = "elliptic_plus_plus",
        priority: str = "High",
    ) -> Iterator[Dict[str, Any]]:
        """Streams real SSE events as each LangGraph node executes."""
        t0 = time.perf_counter()
        exec_id = f"EXEC-LG-{case_id}"
        graph = self._get_graph()
        step_num = 0

        for update in graph.stream(
            self._initial_state(case_id, entity_id, dataset, priority),
            stream_mode="updates",
            config={"recursion_limit": 15},
        ):
            for node_name, node_out in update.items():
                step_num += 1
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

                if node_name == "supervisor":
                    yield {
                        "event": "AGENT_STARTED",
                        "case_id": case_id,
                        "execution_id": exec_id,
                        "agent_role_id": "A-01",
                        "agent_name": "LangGraph Supervisor (Gemini)",
                        "step": step_num,
                        "total_steps": 6,
                        "timestamp": ts,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "payload": {"target_entity": entity_id, "dataset": dataset, "engine": "langgraph_gemini"},
                    }
                elif node_name == "investigator":
                    msgs = node_out.get("messages", [])
                    last = msgs[-1] if msgs else None
                    tcs = getattr(last, "tool_calls", None)
                    if tcs:
                        yield {
                            "event": "TOOL_CALL",
                            "case_id": case_id,
                            "execution_id": exec_id,
                            "agent_role_id": "A-02",
                            "agent_name": "Gemini Tool Planner",
                            "step": step_num,
                            "total_steps": 6,
                            "timestamp": ts,
                            "latency_ms": int((time.perf_counter() - t0) * 1000),
                            "payload": {"tools": [{"name": tc["name"], "args": tc.get("args", {})} for tc in tcs]},
                        }
                elif node_name == "tools":
                    yield {
                        "event": "EVIDENCE_FOUND",
                        "case_id": case_id,
                        "execution_id": exec_id,
                        "agent_role_id": "B-08",
                        "agent_name": "Live Tool Executor (GNN / Neo4j / SQL / RAG)",
                        "step": step_num,
                        "total_steps": 6,
                        "timestamp": ts,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "payload": {
                            "risk_score": node_out.get("risk_score", 0.0),
                            "verified_tx_ids": node_out.get("collected_tx_ids", [])[:10],
                        },
                    }
                    if node_out.get("risk_score", 0.0) > 0:
                        yield {
                            "event": "SCORE_UPDATED",
                            "case_id": case_id,
                            "execution_id": exec_id,
                            "agent_role_id": "D-19",
                            "agent_name": "GAT + HGB Hybrid Risk Scorer",
                            "step": step_num,
                            "total_steps": 6,
                            "timestamp": ts,
                            "latency_ms": int((time.perf_counter() - t0) * 1000),
                            "payload": {
                                "gnn_raw_score": node_out.get("gnn_raw_score", 0.0),
                                "calibrated_risk_score": node_out.get("risk_score", 0.0),
                                "brier_uncertainty": risk_ml_engine.brier_score,
                            },
                        }
                elif node_name == "critic_verifier":
                    yield {
                        "event": "CRITIC_CHALLENGE",
                        "case_id": case_id,
                        "execution_id": exec_id,
                        "agent_role_id": "E-26",
                        "agent_name": "Risk Critic & Evidence Verifier",
                        "step": step_num,
                        "total_steps": 6,
                        "timestamp": ts,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "payload": {
                            "verdict": node_out.get("critic_verdict"),
                            "critic_summary": node_out.get("critic_summary", "")[:500],
                        },
                    }
                elif node_name == "report_composer":
                    yield {
                        "event": "AGENT_COMPLETED",
                        "case_id": case_id,
                        "execution_id": exec_id,
                        "agent_role_id": "F-31",
                        "agent_name": "Forensic Case File Composer",
                        "step": step_num,
                        "total_steps": 6,
                        "timestamp": ts,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "payload": {
                            "status": "COMPLETED",
                            "recommended_action": node_out.get("recommended_action"),
                            "evidence_sha256": node_out.get("evidence_sha256"),
                            "total_latency_seconds": round(time.perf_counter() - t0, 2),
                        },
                    }


langgraph_agent = LangGraphFraudAgent()
