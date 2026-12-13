"""Read-only Snowflake access for describe_table and sample_rows.

Connects as REGISTRY_PULSE_AGENT_SVC with the REGISTRY_PULSE_AGENT_READER role, which has
USAGE and SELECT only. The role is the real guard: even if a bug here built bad SQL, the
session could not write anything. The code adds the second layer: fixed query shapes,
table names from the allow list, values passed as bind parameters.
"""

import atexit
import os

import snowflake.connector

from . import safety

CONNECTION = os.getenv("REGISTRY_PULSE_AGENT_CONNECTION", "registry_pulse_agent")
READER_ROLE = "REGISTRY_PULSE_AGENT_READER"
MAX_CELL_CHARS = 500   # a VARIANT payload can be large; the model does not need all of it

_conn = None


def connection():
    """One cached session per server process. The role is set here, not read from the
    connections.toml, so a wrong config cannot hand the server a stronger role."""
    global _conn
    if _conn is None or _conn.is_closed():
        _conn = snowflake.connector.connect(
            connection_name=CONNECTION,
            role=READER_ROLE,
            session_parameters={"QUERY_TAG": "registry_pulse_agent_mcp"},
        )
        # Belt and braces with the user's DEFAULT_SECONDARY_ROLES = (): no other role's
        # privileges in this session.
        _conn.cursor().execute("USE SECONDARY ROLES NONE")
        atexit.register(_conn.close)   # log the session out when the server stops
    return _conn


def _rows(conn, sql, params=None, max_rows=None):
    cur = conn.cursor()
    cur.execute(sql, params)
    cols = [c[0].lower() for c in cur.description]
    rows = cur.fetchmany(max_rows) if max_rows else cur.fetchall()
    return [dict(zip(cols, r)) for r in rows]


def _cell(v):
    if v is None or isinstance(v, (int, float, bool)):
        return v
    s = str(v)
    return s if len(s) <= MAX_CELL_CHARS else s[:MAX_CELL_CHARS] + "...(truncated)"


def columns(schema, table, conn=None):
    conn = conn or connection()
    return _rows(conn, f"""
        select column_name, data_type, is_nullable, comment
        from {safety.DATABASE}.information_schema.columns
        where table_schema = %s and table_name = %s
        order by ordinal_position""", (schema, table))


def sample(schema, table, n, conn=None):
    """At most safety.MAX_ROWS rows: capped in row_limit, in the SQL LIMIT, and in the fetch."""
    limit = safety.row_limit(n)
    conn = conn or connection()
    rows = _rows(conn, f"select * from {safety.qualified(schema, table)} limit {limit}",
                 max_rows=limit)
    return [{k: _cell(v) for k, v in r.items()} for r in rows[:safety.MAX_ROWS]]


def json_keys_by_batch(schema, table, conn=None):
    """Top-level keys in the VARIANT `payload` column, per batch (the dt= of the file)."""
    conn = conn or connection()
    rows = _rows(conn, f"""
        select coalesce(nullif(split_part(split_part(r.file_name, 'dt=', 2), '/', 1), ''),
                        r.file_name)  as batch,
               f.key                  as key,
               count(*)               as rows_with_key
        from {safety.qualified(schema, table)} r,
             lateral flatten(input => r.payload) f
        group by 1, 2
        order by 1, 2""")
    return summarize_keys(rows)


def summarize_keys(rows):
    """Turn (batch, key, rows_with_key) into a short drift report:
    - keys: per key, first and last batch seen, in how many batches, how many rows
    - changes: only the batches where a key appears for the first time, or is seen for the
      last time (keys still in the latest batch are not "last seen")
    A key that only some event types send (previous_due_date) shows up in few batches;
    batches_present makes that visible without reporting it as drift every day.
    """
    by_batch = {}
    for r in rows:
        by_batch.setdefault(r["batch"], {})[r["key"]] = r["rows_with_key"]
    batches = sorted(by_batch)
    if not batches:
        return {"batches": {"count": 0}, "keys": {}, "changes": []}

    keys = {}
    for batch in batches:
        for key, n in by_batch[batch].items():
            k = keys.setdefault(key, {"first_batch": batch, "last_batch": batch,
                                      "batches_present": 0, "rows": 0})
            k["last_batch"] = batch
            k["batches_present"] += 1
            k["rows"] += n

    latest = batches[-1]
    changes = {}
    for key, k in keys.items():
        if k["first_batch"] != batches[0]:
            changes.setdefault(k["first_batch"], {"appeared": [], "last_seen": []})["appeared"].append(key)
        if k["last_batch"] != latest:
            changes.setdefault(k["last_batch"], {"appeared": [], "last_seen": []})["last_seen"].append(key)
    return {
        "batches": {"first": batches[0], "last": latest, "count": len(batches)},
        "keys": dict(sorted(keys.items())),
        "changes": [{"batch": b, "appeared": sorted(c["appeared"]), "last_seen": sorted(c["last_seen"])}
                    for b, c in sorted(changes.items())],
    }
