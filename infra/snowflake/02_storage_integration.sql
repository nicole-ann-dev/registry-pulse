-- 02_storage_integration.sql
--
-- STATUS: created, but NOT USED. Snowflake gets "not authorized to perform: sts:AssumeRole"
-- because this AWS account's organization blocks principals from outside it (resource
-- control policy). The stage uses an IAM user's access key instead: see 04_stage.sql and
-- README.md. Kept because this is the preferred design on an AWS account without that block.
--
-- Run in Snowsight as ACCOUNTADMIN, AFTER the IAM role exists (see README.md, AWS steps 1-2).
-- Replace <AWS_ACCOUNT_ID> with your 12-digit AWS account id.
--
-- Do NOT change this to CREATE OR REPLACE: replacing the integration generates a new
-- external ID, which breaks the IAM trust policy until you update it again.

USE ROLE ACCOUNTADMIN;

CREATE STORAGE INTEGRATION IF NOT EXISTS REGISTRY_PULSE_S3_INT
  TYPE                      = EXTERNAL_STAGE
  STORAGE_PROVIDER          = 'S3'
  ENABLED                   = TRUE
  STORAGE_AWS_ROLE_ARN      = 'arn:aws:iam::<AWS_ACCOUNT_ID>:role/registry-pulse-snowflake-s3-read'
  STORAGE_ALLOWED_LOCATIONS = ('s3://registry-pulse-raw-nicole/')
  COMMENT = 'Read-only access to the Registry Pulse raw bucket';

GRANT USAGE ON INTEGRATION REGISTRY_PULSE_S3_INT TO ROLE REGISTRY_PULSE_ROLE;

-- Copy STORAGE_AWS_IAM_USER_ARN and STORAGE_AWS_EXTERNAL_ID from this output
-- into the IAM role's trust policy (README.md, AWS step 3).
DESC INTEGRATION REGISTRY_PULSE_S3_INT;
