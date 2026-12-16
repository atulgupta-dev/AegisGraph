"""
FraudGraph AI — Read-Only SQL Analytics Store (SQLite)
Backs Phase 2 data persistence and Phase 3 LangGraph SQL tool calling.
Enforces read-only queries (SELECT/WITH only) with row limits and safe errors.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

API_DIR = Path(__file__).resolve().parent.parent.parent
DB_PATH = API_DIR / "data" / "fraudgraph.db"

_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM)\b",
    re.IGNORECASE,
)


class FraudSQLStore:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path

    def is_ready(self) -> bool:
        return self.db_path.exists() and self.db_path.stat().st_size > 0

    def get_schema_summary(self) -> str:
        """Returns concise schema description for LLM SQL tool calling."""
        if not self.is_ready():
            return "Database not initialized."
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            cur = conn.cursor()
            tables = cur.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
            lines = []
            for name, ddl in tables:
                count = cur.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                lines.append(f"-- {name} ({count:,} rows)\n{ddl};")
            return "\n\n".join(lines)
        finally:
            conn.close()

    def execute_readonly_query(self, sql: str, max_rows: int = 50) -> Dict[str, Any]:
        """Executes a validated read-only SQL query and returns structured rows."""
        if not self.is_ready():
            return {"ok": False, "error": "SQLite store not initialized. Run scripts/load_stores.py."}

        cleaned = sql.strip().rstrip(";")
        if not cleaned:
            return {"ok": False, "error": "Empty SQL query."}
        if ";" in cleaned:
            return {"ok": False, "error": "Multiple SQL statements are not allowed."}
        if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
            return {"ok": False, "error": "Only SELECT / WITH read-only queries are allowed."}
        if _FORBIDDEN_SQL.search(cleaned):
            return {"ok": False, "error": "Forbidden mutating SQL keyword detected."}

        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.execute(cleaned)
            cols = [d[0] for d in (cur.description or [])]
            raw_rows = cur.fetchmany(max_rows + 1)
            truncated = len(raw_rows) > max_rows
            rows = [dict(r) for r in raw_rows[:max_rows]]
            return {
                "ok": True,
                "columns": cols,
                "row_count": len(rows),
                "truncated": truncated,
                "rows": rows,
            }
        except sqlite3.Error as exc:
            return {"ok": False, "error": f"SQLite error: {exc}"}
        finally:
            conn.close()

    def get_transaction_summary(self, tx_id: str) -> Dict[str, Any]:
        if not self.is_ready():
            return {}
        res = self.execute_readonly_query(
            f"""
            SELECT t.tx_id, t.time_step, t.label, t.gnn_prob, t.hgb_prob, t.hybrid_prob,
                   t.risk_level, t.in_degree, t.out_degree, t.split
            FROM transactions t
            WHERE t.tx_id = '{re.sub(r"[^0-9A-Za-z_-]", "", tx_id)}'
            LIMIT 1
            """
        )
        if res.get("ok") and res["rows"]:
            return res["rows"][0]
        return {}


sql_store = FraudSQLStore()
