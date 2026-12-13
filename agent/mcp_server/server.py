"""Registry Pulse MCP server: the tools the schema-drift agent uses.

Four tools, all bounded:
  list_sources    dbt sources and staging models (from dbt ls, no warehouse queries)
  describe_table  columns and types; for RAW tables, the JSON keys per batch date
  sample_rows     at most 20 rows
  run_dbt         dbt build of one model (and its parents) into AGENT_DEV

There is deliberately no tool that takes SQL.

Run: .venv/bin/python -m agent.mcp_server   (stdio; Claude Code starts it from .mcp.json)
"""

import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import dbt_runner, safety, warehouse

mcp = MCPServer(
    "registry-pulse",
    log_level="WARNING",
    instructions=(
        "Read-only tools over the Registry Pulse warehouse (Snowflake) and dbt project. "
        "Use describe_table on RAW.RAW_EVENTS to see which JSON keys the source sends per "
        "batch date: that is where schema drift shows up. run_dbt builds into the AGENT_DEV "
        "sandbox only, never STAGING or MARTS."
    ),
)

# The Snowflake connector logs every login and request at INFO, including the AWS access
# key id it finds in ~/.aws. The client (Claude Code) keeps server stderr in its logs.
for noisy in ("snowflake", "snowflake.connector", "botocore", "boto3", "urllib3"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)


def _checked(fn, *args):
    """Turn refused input into a ToolError, so the model sees why and can correct itself."""
    try:
        return fn(*args)
    except safety.UnsafeInput as e:
        raise ToolError(str(e)) from e


@mcp.tool(annotations=READ_ONLY)
def list_sources() -> dict:
    """List the dbt sources (RAW tables) and staging models, with descriptions, plus the
    table names describe_table and sample_rows accept."""
    nodes = dbt_runner.list_nodes()
    sources = [
        {"name": f"{n['source_name']}.{n['name']}", "table": f"RAW.{n['name'].upper()}",
         "description": n.get("description") or ""}
        for n in nodes if n["resource_type"] == "source"
    ]
    staging = [
        {"name": n["name"], "table": f"STAGING.{n['name'].upper()}",
         "materialized": n.get("config", {}).get("materialized"),
         "description": n.get("description") or ""}
        for n in nodes if n["resource_type"] == "model" and "staging" in n.get("fqn", [])
    ]
    return {"sources": sources, "staging_models": staging,
            "queryable_tables": safety.allowed_names()}


@mcp.tool(annotations=READ_ONLY)
def describe_table(table: str) -> dict:
    """Columns and types of an allowed table (e.g. RAW.RAW_EVENTS, stg_events).
    For RAW tables, also the top-level JSON keys in the payload per batch date (the dt= of
    the file): per key the first and last batch it appeared in, and a list of the batches
    where keys appeared or were last seen. That list is where schema drift shows up."""
    schema, name = _checked(safety.resolve_table, table)
    result = {"table": safety.qualified(schema, name),
              "columns": warehouse.columns(schema, name)}
    if schema == "RAW":
        result["payload_keys"] = warehouse.json_keys_by_batch(schema, name)
    return result


@mcp.tool(annotations=READ_ONLY)
def sample_rows(table: str, n: int = 10) -> dict:
    """Up to n rows (max 20) from an allowed table. Long values are truncated."""
    schema, name = _checked(safety.resolve_table, table)
    limit = _checked(safety.row_limit, n)
    rows = warehouse.sample(schema, name, limit)
    note = f"capped at {safety.MAX_ROWS} rows" if n > safety.MAX_ROWS else None
    return {"table": safety.qualified(schema, name), "rows": rows, "note": note}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                      idempotentHint=True, openWorldHint=False))
def run_dbt(model: str) -> dict:
    """dbt build of one model and its parents, into the AGENT_DEV sandbox schema.
    Returns status pass or fail, each node's status, and error messages."""
    try:
        return dbt_runner.run_build(model)
    except safety.UnsafeInput as e:
        raise ToolError(str(e)) from e
