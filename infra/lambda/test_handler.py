"""Unit tests for the loader's pure logic (no AWS, no Snowflake).

Run:  .venv/bin/python -m pytest infra/lambda -q
"""

import handler


def record(key, bucket="registry-pulse-raw-nicole"):
    return {"s3": {"bucket": {"name": bucket}, "object": {"key": key}}}


def test_keys_are_url_decoded():
    assert handler.parse_record(record("events/dt%3D2026-12-01/events.jsonl")) == (
        "registry-pulse-raw-nicole", "events/dt=2026-12-01/events.jsonl")


def test_events_file_copies_only_that_file():
    sql = handler.plan_copy("registry-pulse-raw-nicole", "events/dt=2026-12-01/events.jsonl")
    assert "COPY INTO RAW_EVENTS" in sql
    assert "FROM @S3_RAW_STAGE/events/" in sql
    assert "FILES    = ('dt=2026-12-01/events.jsonl')" in sql
    assert "FORCE" not in sql  # would bypass load history and duplicate rows


def test_products_file_goes_to_products_table():
    sql = handler.plan_copy("registry-pulse-raw-nicole", "products/products.json")
    assert "COPY INTO RAW_PRODUCTS" in sql
    assert "FILES    = ('products.json')" in sql


def test_unknown_files_and_buckets_are_ignored():
    for bucket, key in [
        ("registry-pulse-raw-nicole", "events/dt=2026-12-01/notes.txt"),
        ("registry-pulse-raw-nicole", "events/dt=2026-12-01/events.jsonl.tmp"),
        ("registry-pulse-raw-nicole", "events/dt=2026-12-01/x');DROP TABLE RAW_EVENTS;--.jsonl"),
        ("registry-pulse-raw-nicole", "other/products.json"),
        ("some-other-bucket", "events/dt=2026-12-01/events.jsonl"),
    ]:
        assert handler.plan_copy(bucket, key) is None, key


class FakeCursor:
    def __init__(self, cols, rows):
        self.description = [(c,) for c in cols]
        self._rows = rows

    def fetchall(self):
        return self._rows


def test_summarize_loaded_file():
    cur = FakeCursor(
        ["file", "status", "rows_parsed", "rows_loaded", "error_limit", "errors_seen"],
        [("s3://registry-pulse-raw-nicole/events/dt=2026-12-01/events.jsonl", "LOADED", 812, 812, 1, 0)],
    )
    out = handler.summarize("events/dt=2026-12-01/events.jsonl", cur)
    assert out == {"file": "events/dt=2026-12-01/events.jsonl", "status": "LOADED",
                   "rows_parsed": 812, "rows_loaded": 812}


def test_summarize_already_loaded_file_with_files_list():
    # What Snowflake actually returned for an already-loaded file named in FILES = (...).
    cur = FakeCursor(
        ["file", "status", "rows_parsed", "rows_loaded", "error_limit", "errors_seen"],
        [("s3://registry-pulse-raw-nicole/events/dt=2026-11-30/events.jsonl", "LOAD_SKIPPED", 0, 0, 1, 0)],
    )
    out = handler.summarize("events/dt=2026-11-30/events.jsonl", cur)
    assert out["status"] == "LOAD_SKIPPED"
    assert out["rows_loaded"] == 0


def test_summarize_zero_files_processed_message():
    cur = FakeCursor(["status"], [("Copy executed with 0 files processed.",)])
    out = handler.summarize("events/dt=2026-11-30/events.jsonl", cur)
    assert out["status"] == "SKIPPED_ALREADY_LOADED"
    assert out["rows_loaded"] == 0
