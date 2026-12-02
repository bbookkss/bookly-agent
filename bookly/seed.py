"""The mock data, one section per system, and the SQL that loads it into Supabase.

bookly/data/seed.json is the single source of truth. The local backend reads it directly; the
Supabase backend is loaded from supabase/seed.sql, which `render_sql` generates from the same file.
A test fails if the two drift apart.
"""

from __future__ import annotations

import json
from pathlib import Path

from bookly.config import DATA_PATH

SEED_SQL_PATH = Path(__file__).resolve().parent.parent / "supabase" / "seed.sql"

# Systems (Postgres schemas) and their tables, in insert order.
SYSTEMS = ("accounts", "orders", "shipping", "returns", "support")


def load(path: Path = DATA_PATH) -> dict:
    return json.loads(path.read_text())


def tables(data: dict) -> list[tuple[str, list[dict]]]:
    """[("accounts.customers", rows), ...] in insert order. Keys starting with _ are notes, not columns."""
    out = []
    for system in SYSTEMS:
        for table, rows in data[system].items():
            clean = [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]
            out.append((f"{system}.{table}", clean))
    return out


def _literal(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(value)
    return "'" + str(value).replace("'", "''") + "'"


def render_sql(data: dict) -> str:
    all_tables = tables(data)
    lines = [
        "-- GENERATED from bookly/data/seed.json by scripts/build_seed_sql.py. Do not edit by hand.",
        "-- Resets every Bookly system to the demo data. Safe to re-run.",
        "",
        "begin;",
        "",
        "truncate " + ", ".join(name for name, _ in all_tables) + " restart identity cascade;",
    ]
    for name, rows in all_tables:
        if not rows:
            continue
        columns = list(rows[0])
        lines += ["", f"insert into {name} ({', '.join(columns)}) values"]
        values = [f"  ({', '.join(_literal(row.get(c)) for c in columns)})" for row in rows]
        lines.append(",\n".join(values) + ";")
    lines += ["", "commit;", ""]
    return "\n".join(lines)
