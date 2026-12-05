"""S3 -> Snowflake loader Lambda for Registry Pulse.

Triggered by S3 ObjectCreated notifications on events/ and products/ in the raw bucket.
For each new file it runs the same COPY INTO as infra/snowflake/05_copy_into.sql, limited
to that one file with FILES = (...). Snowflake's load history (kept 64 days per table)
skips files that were already loaded, so retries and duplicate notifications are safe.

Snowflake auth: key-pair, as the service user REGISTRY_PULSE_SVC. The private key is read
from SSM Parameter Store (SecureString) at cold start and kept in memory; it is never in
the code, the package or an environment variable.

Environment variables (none are secrets):
  SNOWFLAKE_ACCOUNT      required, e.g. ORGNAME-ACCOUNTNAME
  PRIVATE_KEY_PARAM      SSM parameter name   (default /registry-pulse/snowflake/private_key)
  RAW_BUCKET             bucket the stage reads (default registry-pulse-raw-nicole)
  SNOWFLAKE_USER / _ROLE / _WAREHOUSE / _DATABASE / _SCHEMA   (defaults below)
"""

import json
import logging
import os
import re
import urllib.parse

# Lambda's filesystem is read-only except /tmp: point the connector's caches there.
# Only on Lambda, so local runs keep using ~/.snowflake.
if os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
    os.makedirs("/tmp/snowflake", exist_ok=True)
    os.environ.setdefault("SNOWFLAKE_HOME", "/tmp/snowflake")
    os.environ.setdefault("SF_OCSP_RESPONSE_CACHE_DIR", "/tmp/snowflake")

import boto3  # noqa: E402
import snowflake.connector  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

log = logging.getLogger()
log.setLevel(logging.INFO)
logging.getLogger("snowflake.connector").setLevel(logging.WARNING)  # very chatty at INFO
logging.getLogger("botocore").setLevel(logging.WARNING)

RAW_BUCKET = os.getenv("RAW_BUCKET", "registry-pulse-raw-nicole")
STAGE = "S3_RAW_STAGE"

# S3 key -> (target table, stage sub-path). The capture group is the path relative to
# that sub-path, which is what FILES = (...) expects. Matching the whole key against a
# strict pattern is also what makes it safe to put the name into the SQL text below:
# only dates, letters and fixed punctuation can get through.
TARGETS = [
    (re.compile(r"events/(dt=\d{4}-\d{2}-\d{2}/events\.jsonl)"), "RAW_EVENTS", "events/"),
    (re.compile(r"products/(products\.json)"), "RAW_PRODUCTS", "products/"),
]

# Same statement as 05_copy_into.sql, with FILES in place of PATTERN.
COPY_SQL = """
COPY INTO {table} (payload, file_name, file_row_number, loaded_at)
FROM (
  SELECT $1, METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, CURRENT_TIMESTAMP()
  FROM @{stage}/{prefix}
)
FILES    = ('{file}')
ON_ERROR = ABORT_STATEMENT
"""

_private_key = None  # cached across warm invocations


def parse_record(record):
    """Return (bucket, key) from one S3 notification record. Keys arrive URL-encoded
    (dt=2026-12-01 comes in as dt%3D2026-12-01), with spaces as '+'."""
    bucket = record["s3"]["bucket"]["name"]
    key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
    return bucket, key


def plan_copy(bucket, key):
    """Return the COPY statement for this file, or None if the file is not one we load."""
    if bucket != RAW_BUCKET:
        return None
    for pattern, table, prefix in TARGETS:
        m = pattern.fullmatch(key)
        if m:
            return COPY_SQL.format(table=table, stage=STAGE, prefix=prefix, file=m.group(1))
    return None


def summarize(key, cursor):
    """Turn COPY's result set into one log-friendly dict.

    COPY returns one row per file (file, status, rows_parsed, rows_loaded, ...). With
    FILES = (...), a file already in the load history comes back as status LOAD_SKIPPED
    with 0 rows (seen in testing). With PATTERN, Snowflake instead returns a single
    'status' column, 'Copy executed with 0 files processed.'; handled too, in case.
    """
    cols = [c[0].lower() for c in cursor.description]
    rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
    if "rows_loaded" not in cols:
        return {"file": key, "status": "SKIPPED_ALREADY_LOADED", "rows_loaded": 0,
                "detail": rows[0].get("status") if rows else None}
    loaded = sum(r["rows_loaded"] for r in rows)
    parsed = sum(r["rows_parsed"] for r in rows)
    status = ",".join(sorted({r["status"] for r in rows}))
    return {"file": key, "status": status, "rows_parsed": parsed, "rows_loaded": loaded}


def load_private_key():
    """Fetch the PKCS#8 PEM private key from SSM once per container."""
    global _private_key
    if _private_key is None:
        name = os.getenv("PRIVATE_KEY_PARAM", "/registry-pulse/snowflake/private_key")
        pem = boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)
        _private_key = serialization.load_pem_private_key(
            pem["Parameter"]["Value"].encode(), password=None
        )
    return _private_key


def connect():
    return snowflake.connector.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        user=os.getenv("SNOWFLAKE_USER", "REGISTRY_PULSE_SVC"),
        private_key=load_private_key(),
        role=os.getenv("SNOWFLAKE_ROLE", "REGISTRY_PULSE_ROLE"),
        warehouse=os.getenv("SNOWFLAKE_WAREHOUSE", "REGISTRY_PULSE_WH"),
        database=os.getenv("SNOWFLAKE_DATABASE", "REGISTRY_PULSE"),
        schema=os.getenv("SNOWFLAKE_SCHEMA", "RAW"),
        login_timeout=30,
        network_timeout=120,
        session_parameters={"QUERY_TAG": "registry-pulse-s3-loader"},
    )


def lambda_handler(event, context):
    jobs = []
    for record in event.get("Records", []):
        bucket, key = parse_record(record)
        sql = plan_copy(bucket, key)
        if sql is None:
            log.warning(json.dumps({"file": f"s3://{bucket}/{key}", "status": "IGNORED",
                                    "reason": "not a file this loader handles"}))
        else:
            jobs.append((key, sql))

    results = []
    if jobs:
        # One short-lived session per invocation: no idle session to expire between files.
        with connect() as conn:
            for key, sql in jobs:
                cur = conn.cursor()
                cur.execute(sql)
                result = summarize(key, cur)
                result["query_id"] = cur.sfqid
                log.info(json.dumps(result))
                results.append(result)
    # Any exception above propagates: the invocation is marked failed, CloudWatch counts
    # an error, and Lambda retries the async event (safe, thanks to load history).
    return {"results": results}
