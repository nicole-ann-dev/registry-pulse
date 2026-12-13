"""Input checks for every tool argument that reaches SQL or a dbt command.

Pure functions, no Snowflake or dbt, so they are unit-tested on their own.

The rule: no text from the model is ever pasted into SQL or a command line as-is.
A table name is looked up in ALLOWED_TABLES and the SQL uses the constant from that
table, not the caller's spelling. A row count is an int that is capped. A dbt model
name must match a plain identifier and exist in the project.
"""

import re

DATABASE = "REGISTRY_PULSE"

# The only relations the read tools can touch. Hard-coded on purpose: the agent edits the
# dbt project, so a list derived from dbt files would let it grant itself access.
ALLOWED_TABLES = {
    "RAW": ("RAW_EVENTS", "RAW_PRODUCTS"),
    "STAGING": ("STG_EVENTS", "STG_PRODUCTS"),
    "MARTS": ("FCT_REGISTRY_EVENTS", "DIM_REGISTRY", "DIM_PRODUCT", "REGISTRY_COMPLETION"),
}

MAX_ROWS = 20

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_TABLE_NAME = re.compile(rf"{_IDENT}(\.{_IDENT}){{0,2}}")
_MODEL_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class UnsafeInput(ValueError):
    """An argument was refused before it reached Snowflake or dbt."""


def allowed_names():
    return sorted(f"{schema}.{table}" for schema, tables in ALLOWED_TABLES.items() for table in tables)


def resolve_table(name):
    """Map what the caller typed to (schema, table) from the allow list.

    Accepts TABLE, SCHEMA.TABLE or REGISTRY_PULSE.SCHEMA.TABLE, any case. Anything else,
    including quotes, spaces, semicolons and comments, is refused before any lookup.
    """
    if not isinstance(name, str) or not _TABLE_NAME.fullmatch(name.strip()):
        raise UnsafeInput(f"Not a table name: {name!r}. Allowed: {', '.join(allowed_names())}")
    parts = name.strip().upper().split(".")
    if len(parts) == 3:
        if parts[0] != DATABASE:
            raise UnsafeInput(f"Only database {DATABASE} is allowed, got {parts[0]}")
        parts = parts[1:]

    if len(parts) == 2:
        schema, table = parts
        if table in ALLOWED_TABLES.get(schema, ()):
            return schema, table
    else:
        (table,) = parts
        matches = [(s, t) for s, tables in ALLOWED_TABLES.items() for t in tables if t == table]
        if len(matches) == 1:
            return matches[0]

    raise UnsafeInput(f"{name!r} is not on the allow list. Allowed: {', '.join(allowed_names())}")


def qualified(schema, table):
    """Fully qualified name. Only ever called with values returned by resolve_table."""
    if table not in ALLOWED_TABLES.get(schema, ()):
        raise UnsafeInput(f"{schema}.{table} is not on the allow list")
    return f"{DATABASE}.{schema}.{table}"


def row_limit(n):
    """Rows to return: at least 1, never more than MAX_ROWS. Larger requests are capped."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise UnsafeInput(f"n must be a whole number, got {n!r}")
    if n < 1:
        raise UnsafeInput(f"n must be at least 1, got {n}")
    return min(n, MAX_ROWS)


def check_model_name(name, known_models):
    """A dbt model name, used as `--select +name`. Refuses dbt selector syntax
    (+, @, *, tag:, path:, commas, spaces), so one call can only build one model and its parents."""
    if not isinstance(name, str) or not _MODEL_NAME.fullmatch(name):
        raise UnsafeInput(f"Not a model name: {name!r}. Use a plain name like stg_events")
    if name not in known_models:
        raise UnsafeInput(f"Unknown model {name!r}. Known: {', '.join(sorted(known_models))}")
    return name
