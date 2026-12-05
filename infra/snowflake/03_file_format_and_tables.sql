-- 03_file_format_and_tables.sql
-- Runs as the service user:  .venv/bin/python infra/snowflake/sf.py run infra/snowflake/03_file_format_and_tables.sql
-- Safe to re-run. The file format holds no data, so OR REPLACE just applies edits.
-- Tables use IF NOT EXISTS: OR REPLACE would drop the data and the COPY load history.
-- The stage is NOT created here: it carries AWS credentials, so it is created by hand in
-- Snowsight (04_stage.sql) and must never be replaced by an automated re-run.

USE ROLE REGISTRY_PULSE_ROLE;
USE WAREHOUSE REGISTRY_PULSE_WH;
USE SCHEMA REGISTRY_PULSE.RAW;

-- Newline-delimited JSON: one document per line, so no outer array to strip.
CREATE OR REPLACE FILE FORMAT JSON_FORMAT
  TYPE              = JSON
  STRIP_OUTER_ARRAY = FALSE
  COMPRESSION       = AUTO
  COMMENT = 'One JSON object per line (events.jsonl, products.json)';

-- Raw tables keep each record exactly as received, plus where and when it was loaded.
-- Parsing into typed columns (and handling the day-20 schema change) happens in dbt.
CREATE TABLE IF NOT EXISTS RAW_EVENTS (
  payload         VARIANT       NOT NULL COMMENT 'Event exactly as received',
  file_name       STRING        NOT NULL COMMENT 'S3 key the row came from',
  file_row_number NUMBER        NOT NULL COMMENT 'Line number within the file',
  loaded_at       TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP() COMMENT 'When COPY loaded it'
);

CREATE TABLE IF NOT EXISTS RAW_PRODUCTS (
  payload         VARIANT       NOT NULL COMMENT 'Product record exactly as received',
  file_name       STRING        NOT NULL COMMENT 'S3 key the row came from',
  file_row_number NUMBER        NOT NULL COMMENT 'Line number within the file',
  loaded_at       TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP() COMMENT 'When COPY loaded it'
);

SHOW TABLES IN SCHEMA REGISTRY_PULSE.RAW;
