"""Tests for the draft checks. No Snowflake, dbt or Claude needed.

Run: .venv/bin/python -m pytest agent -q
"""

import pytest

from agent.writer import guardrails as g
from agent.writer.agent import _same_table
from agent.writer.runlog import cost_usd

SOURCE = "REGISTRY_PULSE.RAW.RAW_EVENTS"
COLUMNS = ["PAYLOAD", "FILE_NAME", "FILE_ROW_NUMBER", "LOADED_AT"]
KEYS = ["event_id", "price", "unit_price", "channel"]


def model(select):
    """A compiled model in the shape dbt renders stg_events."""
    return f"""
with source as (select * from REGISTRY_PULSE.RAW.RAW_EVENTS),
parsed as (select {select}, file_name, loaded_at from source)
select * from parsed"""


# ---------------------------------------------------------------- JSON keys


def test_known_keys_pass_and_output_columns_are_returned():
    sql = model("payload:event_id::string as event_id, "
                "coalesce(payload:unit_price::number(10,2), payload:price::number(10,2)) as price")
    assert g.check_compiled_sql(sql, SOURCE, COLUMNS, KEYS) == \
        ["event_id", "price", "file_name", "loaded_at"]


@pytest.mark.parametrize("expr", [
    "payload:unit_pirce::number",          # typo: would be NULL on every row in Snowflake
    "payload:Unit_Price::number",          # JSON keys are case-sensitive
    "payload['discount']::number",         # bracket form
    'payload:"discount"::number',          # quoted form
    "payload:discount.amount::number",     # nested path: the top-level key is checked
])
def test_keys_not_in_the_source_are_rejected(expr):
    with pytest.raises(g.DraftRejected, match="JSON keys not in"):
        g.check_compiled_sql(model(f"{expr} as x"), SOURCE, COLUMNS, KEYS)


@pytest.mark.parametrize("expr", [
    "get(payload, 'discount')",            # function access the check cannot read
    "parse_json(payload::string):discount",
    "payload",                             # the whole VARIANT
])
def test_payload_used_any_other_way_is_rejected(expr):
    with pytest.raises(g.DraftRejected, match="Unsupported use of payload"):
        g.check_compiled_sql(model(f"{expr} as x"), SOURCE, COLUMNS, KEYS)


# ---------------------------------------------------------------- columns and tables


def test_unknown_physical_column_is_rejected():
    sql = model("payload:event_id::string as event_id, ingested_at")
    with pytest.raises(g.DraftRejected, match="Column check failed"):
        g.check_compiled_sql(sql, SOURCE, COLUMNS, KEYS)


@pytest.mark.parametrize("sql", [
    "select payload:event_id::string as event_id from REGISTRY_PULSE.STAGING.STG_EVENTS",
    model("payload:event_id::string as e") + " union all select * from REGISTRY_PULSE.RAW.RAW_PRODUCTS",
])
def test_reading_any_other_table_is_rejected(sql):
    with pytest.raises(g.DraftRejected, match="may read only"):
        g.check_compiled_sql(sql, SOURCE, COLUMNS, KEYS)


def test_yml_columns_must_be_sql_output_columns():
    g.check_yml_matches_sql(["event_id", "price"], ["event_id", "price", "channel"])
    with pytest.raises(g.DraftRejected, match="does not output"):
        g.check_yml_matches_sql(["event_id", "unit_price"], ["event_id", "price"])


# ---------------------------------------------------------------- yml


YML = """
version: 2
models:
  - name: stg_events
    columns:
      - name: event_id
"""


def test_yml_with_the_one_model_passes():
    assert g.yml_columns(g.check_schema_yml(YML, "stg_events")) == ["event_id"]


@pytest.mark.parametrize("text, match", [
    ("version: 2\nmodels: [{name: stg_products}]", "exactly one model"),
    ("version: 2\nmodels: [{name: stg_events}, {name: stg_products}]", "exactly one model"),
    ("version: 2\nmodels: [{name: stg_events}]\nsources: []", "may only contain"),
    ("models: [{name: stg_events}]", "version: 2"),
    ("version: 2\nmodels: [ {name: ", "not valid YAML"),
])
def test_bad_yml_is_rejected(text, match):
    with pytest.raises(g.DraftRejected, match=match):
        g.check_schema_yml(text, "stg_events")


# ---------------------------------------------------------------- paths and inputs


def test_draft_files_stay_in_the_draft_folder(tmp_path):
    assert g.draft_file(tmp_path, "stg_events.sql") == (tmp_path / "stg_events.sql").resolve()
    for name in ("../stg_events.sql", "../../dbt/models/staging/stg_events.sql", "/etc/passwd",
                 "sub/x.sql"):
        with pytest.raises(ValueError):
            g.draft_file(tmp_path, name)


@pytest.mark.parametrize("name", ["stg_events", "stg_events_v2"])
def test_model_names(name):
    assert g.check_model_name(name) == name


@pytest.mark.parametrize("name", ["../stg_events", "stg events", "Stg_Events", "", None])
def test_bad_model_names(name):
    with pytest.raises(ValueError):
        g.check_model_name(name)


@pytest.mark.parametrize("arg, ok", [
    ("RAW.RAW_EVENTS", True), ("raw_events", True), ("registry_pulse.raw.raw_events", True),
    ("STAGING.STG_EVENTS", False), ("stg_events", False), ("RAW.RAW_PRODUCTS", False),
    ("other.raw.raw_events", False), (None, False),
])
def test_agent_may_only_look_at_its_source(arg, ok):
    assert _same_table(arg, SOURCE) is ok


def test_cost():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000,
             "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 0}
    assert cost_usd("claude-opus-5-5", usage) == pytest.approx(4.00 + 2.00 + 0.20)
    assert cost_usd("some-unpriced-model", usage) is None
