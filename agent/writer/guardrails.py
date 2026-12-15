"""Checks on what the agent writes. Pure functions, no Snowflake, dbt or Claude, so they are
unit-tested on their own (test_guardrails.py).

The agent's draft is accepted only if all of these pass:
1. The schema yml parses and describes exactly the one model it was asked to change.
2. The SQL compiles with dbt (checked in sandbox_compile.py, on a copy of the project).
3. The compiled SQL reads only the source table it was given.
4. Every column it reads exists in that table, per describe_table.
5. Every JSON key it pulls out of `payload` is a key describe_table saw in the data.
6. Every column the yml documents or tests is a column the SQL outputs.

Check 5 matters most. In Snowflake, `payload:unit_pirce` on a VARIANT does not fail: it
returns NULL on every row. A made-up or misspelled key would compile, build, and pass a
not_null-free test suite while silently emptying a column. Only a check against the keys the
data actually has can catch it.
"""

import re
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

PAYLOAD = "payload"
_MODEL_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class DraftRejected(ValueError):
    """The draft failed a guardrail. The message goes back to the agent so it can fix it."""


def check_model_name(name):
    if not isinstance(name, str) or not _MODEL_NAME.fullmatch(name):
        raise ValueError(f"Not a model name: {name!r}")
    return name


def draft_file(run_dir, filename):
    """Path for a draft file. The agent never chooses a path: the harness passes fixed
    names, and this refuses anything that would land outside the run's draft folder."""
    run_dir = Path(run_dir).resolve()
    path = (run_dir / filename).resolve()
    if path.parent != run_dir:
        raise ValueError(f"Refusing to write outside the draft folder: {filename!r}")
    return path


# ---------------------------------------------------------------- yml


def check_schema_yml(text, model):
    """Parse the drafted yml. It must define exactly `model`, nothing else.
    Returns the model's entry."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise DraftRejected(f"schema_yml is not valid YAML: {e}") from e
    if not isinstance(doc, dict) or doc.get("version") != 2:
        raise DraftRejected("schema_yml must be a dbt properties file starting with `version: 2`")
    extra = sorted(set(doc) - {"version", "models"})
    if extra:
        raise DraftRejected(f"schema_yml may only contain `models`, found: {', '.join(extra)}")
    models = doc.get("models") or []
    names = [m.get("name") for m in models if isinstance(m, dict)]
    if names != [model]:
        raise DraftRejected(f"schema_yml must describe exactly one model, {model}; found {names}")
    return models[0]


def yml_columns(model_entry):
    return [c["name"].lower() for c in model_entry.get("columns") or []
            if isinstance(c, dict) and isinstance(c.get("name"), str)]


# ---------------------------------------------------------------- compiled SQL


def payload_keys_used(tree):
    """Top-level JSON keys the SQL reads from `payload`.

    Accepts `payload:key`, `payload:key.sub`, `payload:"Key"` and `payload['key']`. Any other
    use of payload (passed whole to a function, cast, selected as-is) is refused: the check
    could not tell which keys it reads, so it fails closed.
    """
    keys = set()
    for col in tree.find_all(exp.Column):
        if col.name.lower() != PAYLOAD:
            continue
        parent = col.parent
        if isinstance(parent, exp.JSONExtract) and parent.this is col:
            keys.add(_first_path_key(parent.expression))
        elif isinstance(parent, exp.Bracket) and parent.this is col \
                and len(parent.expressions) == 1 and parent.expressions[0].is_string:
            keys.add(parent.expressions[0].name)
        else:
            raise DraftRejected(
                f"Unsupported use of payload: `{parent.sql('snowflake')[:120]}`. "
                "Read JSON fields as payload:key::type so the keys can be checked.")
    return keys


def _first_path_key(path):
    if isinstance(path, exp.JSONPath):
        for part in path.expressions:
            if isinstance(part, exp.JSONPathKey):
                return str(part.this)
    raise DraftRejected(f"Could not read the JSON path {path.sql('snowflake')!r}")


def check_compiled_sql(sql, source_table, source_columns, allowed_keys):
    """Checks 3-5 on the SQL dbt compiled (Jinja already rendered).

    source_table:   'REGISTRY_PULSE.RAW.RAW_EVENTS'
    source_columns: column names from describe_table (PAYLOAD, FILE_NAME, ...)
    allowed_keys:   JSON keys describe_table saw in payload

    Returns the model's output column names, lowercased.
    """
    try:
        tree = sqlglot.parse_one(sql, read="snowflake")
    except sqlglot.errors.ParseError as e:
        raise DraftRejected(f"Could not parse the compiled SQL: {e}") from e

    # 3. Only the source table. CTE names are not tables.
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables = {".".join(p.name.upper() for p in t.parts) for t in tree.find_all(exp.Table)
              if t.name.lower() not in ctes}
    if tables != {source_table.upper()}:
        raise DraftRejected(f"The model may read only {source_table}; it reads {sorted(tables)}")

    # 5. JSON keys. Done before qualify, which rewrites the tree.
    unknown = sorted(payload_keys_used(tree) - set(allowed_keys))
    if unknown:
        raise DraftRejected(
            f"JSON keys not in {source_table}.payload: {unknown}. describe_table shows: "
            f"{sorted(allowed_keys)}")

    # 4. Physical columns. qualify resolves every column through the CTEs back to the source
    # and raises on one it cannot find.
    db, schema, table = source_table.upper().split(".")
    catalog = {db: {schema: {table: {c.upper(): "VARIANT" for c in source_columns}}}}
    try:
        qualified = qualify(tree, schema=catalog, dialect="snowflake",
                            validate_qualify_columns=True, identify=False)
    except sqlglot.errors.OptimizeError as e:
        raise DraftRejected(f"Column check failed: {e}. Columns in {source_table}: "
                            f"{sorted(c.lower() for c in source_columns)}") from e

    return [name.lower() for name in qualified.named_selects]


def check_yml_matches_sql(yml_cols, sql_cols):
    """6. A test on a column the model does not output only fails at `dbt build` time,
    and a description of one is wrong documentation. Catch both here."""
    missing = sorted(set(yml_cols) - set(sql_cols))
    if missing:
        raise DraftRejected(f"schema_yml documents columns the SQL does not output: {missing}. "
                            f"Output columns: {sql_cols}")
