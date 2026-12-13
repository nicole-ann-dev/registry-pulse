"""Tests for the MCP server's guard rails. No Snowflake or dbt needed.

Run: .venv/bin/python -m pytest agent -q
"""

import pytest

from agent.mcp_server import dbt_runner, safety, warehouse
from agent.mcp_server.safety import UnsafeInput

# ---------------------------------------------------------------- allow list


@pytest.mark.parametrize("name, expected", [
    ("raw_events", ("RAW", "RAW_EVENTS")),
    ("RAW.RAW_EVENTS", ("RAW", "RAW_EVENTS")),
    ("raw.raw_events", ("RAW", "RAW_EVENTS")),
    ("registry_pulse.staging.stg_events", ("STAGING", "STG_EVENTS")),
    ("  fct_registry_events ", ("MARTS", "FCT_REGISTRY_EVENTS")),
])
def test_allowed_names_resolve(name, expected):
    assert safety.resolve_table(name) == expected


@pytest.mark.parametrize("name", [
    "raw_events; drop table raw.raw_events",     # statement injection
    "raw_events --",                             # comment
    "raw_events limit 1000000",                  # extra SQL
    '"RAW"."RAW_EVENTS"',                        # quoted identifiers
    "raw_events)",
    "raw.raw_events where 1=1",
    "",
    None,
    42,
])
def test_anything_but_a_plain_name_is_refused(name):
    with pytest.raises(UnsafeInput):
        safety.resolve_table(name)


@pytest.mark.parametrize("name", [
    "information_schema.tables",           # real table, not on the list
    "AGENT_DEV.STG_EVENTS",                # sandbox is for dbt, not the read tools
    "RAW.STG_EVENTS",                      # listed table, wrong schema
    "other_db.raw.raw_events",             # other database
    "snowflake.account_usage.query_history",
    "a.b.c.d",                             # too many parts
])
def test_names_not_on_the_list_are_refused(name):
    with pytest.raises(UnsafeInput):
        safety.resolve_table(name)


def test_qualified_rejects_values_not_from_the_list():
    assert safety.qualified("RAW", "RAW_EVENTS") == "REGISTRY_PULSE.RAW.RAW_EVENTS"
    with pytest.raises(UnsafeInput):
        safety.qualified("RAW", "RAW_EVENTS; drop table x")


# ---------------------------------------------------------------- row limit


@pytest.mark.parametrize("n, expected", [(1, 1), (10, 10), (20, 20), (21, 20), (10_000, 20)])
def test_row_limit_caps_at_20(n, expected):
    assert safety.row_limit(n) == expected


@pytest.mark.parametrize("n", [0, -5, 2.5, "20", "20; drop", True, None])
def test_row_limit_refuses_non_positive_or_non_int(n):
    with pytest.raises(UnsafeInput):
        safety.row_limit(n)


class FakeCursor:
    """Returns `available` rows no matter what the SQL says, like a buggy LIMIT would."""

    def __init__(self, log, available):
        self.log, self.available = log, available
        self.description = [("ID",), ("PAYLOAD",)]

    def execute(self, sql, params=None):
        self.log.append((sql, params))

    def fetchmany(self, size):
        return [(i, "x" * 1000) for i in range(min(size, self.available))]

    def fetchall(self):
        return [(i, "x") for i in range(self.available)]


class FakeConn:
    def __init__(self, available=500):
        self.log, self.available = [], available

    def cursor(self):
        return FakeCursor(self.log, self.available)


def test_sample_never_returns_more_than_20_rows():
    conn = FakeConn(available=500)
    rows = warehouse.sample("RAW", "RAW_EVENTS", 1000, conn=conn)
    assert len(rows) == 20
    sql, _ = conn.log[-1]
    assert sql == "select * from REGISTRY_PULSE.RAW.RAW_EVENTS limit 20"


def test_sample_truncates_long_values():
    rows = warehouse.sample("RAW", "RAW_EVENTS", 1, conn=FakeConn())
    assert rows[0]["payload"].endswith("...(truncated)")
    assert len(rows[0]["payload"]) < 600


def test_columns_passes_names_as_bind_parameters():
    conn = FakeConn(available=0)
    warehouse.columns("RAW", "RAW_EVENTS", conn=conn)
    sql, params = conn.log[-1]
    assert params == ("RAW", "RAW_EVENTS") and "RAW_EVENTS" not in sql


# ---------------------------------------------------------------- run_dbt

MODELS = {"stg_events", "stg_products", "fct_registry_events"}


@pytest.mark.parametrize("name", [
    "+stg_events", "stg_events+", "tag:nightly", "path:models", "stg_events,stg_products",
    "stg_events --target dev", "*", "@stg_events", "STG_EVENTS", "../stg_events", "",
])
def test_model_name_refuses_selector_syntax(name):
    with pytest.raises(UnsafeInput):
        safety.check_model_name(name, MODELS)


def test_model_name_must_exist():
    assert safety.check_model_name("stg_events", MODELS) == "stg_events"
    with pytest.raises(UnsafeInput):
        safety.check_model_name("stg_orders", MODELS)


def test_build_command_is_fixed_and_targets_the_sandbox(monkeypatch):
    calls = []
    monkeypatch.setattr(dbt_runner.subprocess, "run",
                        lambda args, **kw: calls.append((args, kw)))
    dbt_runner._run(dbt_runner.build_command("stg_events"))
    args, kw = calls[0]
    assert args[1:] == ["build", "--select", "+stg_events", "--indirect-selection", "cautious",
                        "--target-path", "target_agent", "--target", "agent"]
    assert kw.get("shell") in (None, False)


def test_build_refused_when_a_model_resolves_outside_the_sandbox():
    nodes = [{"resource_type": "model", "name": "stg_events", "schema": "AGENT_DEV"},
             {"resource_type": "model", "name": "fct_registry_events", "schema": "MARTS"}]
    with pytest.raises(UnsafeInput, match="fct_registry_events -> MARTS"):
        dbt_runner.check_sandbox(nodes)


def test_summary_flags_a_relation_outside_the_sandbox():
    results = {"results": [
        {"unique_id": "model.registry_pulse.stg_events", "status": "success",
         "relation_name": '"REGISTRY_PULSE"."STAGING"."STG_EVENTS"', "message": None},
    ]}
    out = dbt_runner.summarize(results, "stg_events", returncode=0)
    assert out["status"] == "fail" and "outside AGENT_DEV" in out["errors"][0]


# ---------------------------------------------------------------- drift summary


def test_key_changes_show_a_rename():
    def batch(b, keys):
        return [{"batch": b, "key": k, "rows_with_key": 1} for k in keys]
    rows = (batch("2026-11-01", ["event_id", "price"]) + batch("2026-11-02", ["event_id", "price"])
            + batch("2026-11-03", ["event_id", "unit_price", "channel"])
            + batch("2026-11-04", ["event_id", "unit_price", "channel"]))
    out = warehouse.summarize_keys(rows)
    assert out["changes"] == [
        {"batch": "2026-11-02", "appeared": [], "last_seen": ["price"]},
        {"batch": "2026-11-03", "appeared": ["channel", "unit_price"], "last_seen": []},
    ]
    assert out["keys"]["price"]["batches_present"] == 2
    assert out["batches"] == {"first": "2026-11-01", "last": "2026-11-04", "count": 4}
