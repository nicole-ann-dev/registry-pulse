-- 04_stage.sql
-- Run by hand in Snowsight. Creates the external stage over the raw bucket using the
-- access key of the IAM user registry-pulse-snowflake-reader (read-only, this bucket only).
--
-- Why an access key and not the storage integration (02): this AWS account's organization
-- applies resource control policies that block principals outside the organization, and
-- Snowflake's AWS account is outside it, so it cannot assume our IAM role. See README.md.
--
-- Fill in the two placeholders IN SNOWSIGHT ONLY. Never save real keys in this file.
-- After running, replace the keys in the worksheet with the placeholders again (or delete
-- the worksheet): Snowsight autosaves worksheet text.
--
-- Rotate: create a second access key in IAM, run the ALTER below with it, verify with LIST,
-- then deactivate and delete the old key.
--   ALTER STAGE REGISTRY_PULSE.RAW.S3_RAW_STAGE
--     SET CREDENTIALS = (AWS_KEY_ID = '<NEW_KEY_ID>' AWS_SECRET_KEY = '<NEW_SECRET>');

USE ROLE REGISTRY_PULSE_ROLE;   -- the stage must be owned by the project role
USE SCHEMA REGISTRY_PULSE.RAW;

-- One stage for the whole bucket; each COPY picks its own prefix.
CREATE OR REPLACE STAGE S3_RAW_STAGE
  URL         = 's3://registry-pulse-raw-nicole/'
  CREDENTIALS = (AWS_KEY_ID = '<AWS_ACCESS_KEY_ID>' AWS_SECRET_KEY = '<AWS_SECRET_ACCESS_KEY>')
  FILE_FORMAT = JSON_FORMAT
  COMMENT = 'Registry Pulse raw bucket (events/, products/). Key: IAM user registry-pulse-snowflake-reader';

-- Proves the key works: should list 31 files (30 under events/, 1 under products/).
LIST @S3_RAW_STAGE;
