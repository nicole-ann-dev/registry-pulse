"""Small Snowflake helper for Registry Pulse, using key-pair auth.

Connection settings come from ~/.snowflake/connections.toml (outside the repo),
section [registry_pulse] by default; see connections.toml.example.

Usage:
  python infra/snowflake/sf.py test                       # who am I, which role/warehouse
  python infra/snowflake/sf.py run infra/snowflake/03_file_format_and_tables.sql
  python infra/snowflake/sf.py verify --bucket registry-pulse-raw-nicole
"""

import argparse
import os
from pathlib import Path

import snowflake.connector

CONNECTION = os.getenv("SNOWFLAKE_CONNECTION", "registry_pulse")


def connect():
    # Short-lived scripts with no async queries: always log out on close.
    return snowflake.connector.connect(
        connection_name=CONNECTION,
        enable_server_session_keep_alive_auto_detection=False,
    )


def cmd_test(_args):
    with connect() as conn:
        row = conn.cursor().execute(
            "SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_WAREHOUSE(), "
            "CURRENT_DATABASE(), CURRENT_SCHEMA(), CURRENT_VERSION()"
        ).fetchone()
    names = ["user", "role", "warehouse", "database", "schema", "version"]
    for name, value in zip(names, row):
        print(f"{name:>9}: {value}")


def cmd_run(args):
    sql = Path(args.file).read_text()
    with connect() as conn:
        for cur in conn.execute_string(sql, remove_comments=True):
            print(f"\n> {cur.query.strip().splitlines()[0][:100]}")
            if cur.description:
                cols = [c[0] for c in cur.description]
                print(" | ".join(cols))
                for row in cur.fetchall():
                    print(" | ".join("" if v is None else str(v) for v in row))


def s3_line_counts(bucket, prefixes):
    """Count JSON lines in each S3 object: the source of truth for what was sent."""
    import boto3

    s3 = boto3.client("s3", region_name="us-east-2")
    counts = {}
    for prefix in prefixes:
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
        for page in pages:
            for obj in page.get("Contents", []):
                body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
                counts[obj["Key"]] = sum(1 for line in body.splitlines() if line.strip())
    return counts


def cmd_verify(args):
    expected = s3_line_counts(args.bucket, ["events/", "products/"])
    with connect() as conn:
        loaded = dict(conn.cursor().execute(
            "SELECT file_name, COUNT(*) FROM RAW_EVENTS GROUP BY 1 "
            "UNION ALL SELECT file_name, COUNT(*) FROM RAW_PRODUCTS GROUP BY 1"
        ).fetchall())

    bad = 0
    for key in sorted(expected.keys() | loaded.keys()):
        e, l = expected.get(key, 0), loaded.get(key, 0)
        if e != l:
            bad += 1
            print(f"MISMATCH {key}: s3={e} snowflake={l}")
    print(f"files: s3={len(expected)} snowflake={len(loaded)}")
    print(f"rows:  s3={sum(expected.values())} snowflake={sum(loaded.values())}")
    if bad:
        raise SystemExit(f"{bad} file(s) do not match")
    print("OK: every file's row count matches")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("test").set_defaults(func=cmd_test)
    run = sub.add_parser("run")
    run.add_argument("file")
    run.set_defaults(func=cmd_run)
    verify = sub.add_parser("verify")
    verify.add_argument("--bucket", default="registry-pulse-raw-nicole")
    verify.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
