-- 05_copy_into.sql
-- Runs as the service user:  .venv/bin/python infra/snowflake/sf.py run infra/snowflake/05_copy_into.sql
-- Idempotent: Snowflake remembers which files each table has loaded (64 days) and skips
-- them, so re-running loads only new files. Never add FORCE = TRUE here: it reloads
-- everything and duplicates rows.

USE ROLE REGISTRY_PULSE_ROLE;
USE WAREHOUSE REGISTRY_PULSE_WH;
USE SCHEMA REGISTRY_PULSE.RAW;

COPY INTO RAW_EVENTS (payload, file_name, file_row_number, loaded_at)
FROM (
  SELECT $1, METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, CURRENT_TIMESTAMP()
  FROM @S3_RAW_STAGE/events/
)
PATTERN  = '.*events[.]jsonl'
ON_ERROR = ABORT_STATEMENT;   -- fail loudly; a bad file should stop the batch, not vanish

COPY INTO RAW_PRODUCTS (payload, file_name, file_row_number, loaded_at)
FROM (
  SELECT $1, METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, CURRENT_TIMESTAMP()
  FROM @S3_RAW_STAGE/products/
)
PATTERN  = '.*products[.]json'
ON_ERROR = ABORT_STATEMENT;

-- Quick checks. Full per-file check against S3:  sf.py verify
SELECT 'RAW_EVENTS' AS tbl, COUNT(*) AS row_count, COUNT(DISTINCT file_name) AS file_count FROM RAW_EVENTS
UNION ALL
SELECT 'RAW_PRODUCTS', COUNT(*), COUNT(DISTINCT file_name) FROM RAW_PRODUCTS;

-- The schema change should be visible in the raw data: v1 has price, v2 has unit_price + channel.
SELECT payload:schema_version::INT AS schema_version,
       COUNT(*)                     AS events,
       COUNT(payload:price)         AS has_price,
       COUNT(payload:unit_price)    AS has_unit_price,
       COUNT(payload:channel)       AS has_channel
FROM RAW_EVENTS
GROUP BY 1
ORDER BY 1;
