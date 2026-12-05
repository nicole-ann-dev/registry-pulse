-- 01_account_setup.sql
-- Run once in Snowsight as an admin (trial default: ACCOUNTADMIN can switch to each role below).
-- Creates the project role, warehouse, database, RAW schema and the key-pair service user.
-- Safe to re-run: every CREATE uses IF NOT EXISTS.
--
-- Before running: replace <PUBLIC_KEY_BODY> with the contents of
-- ~/.snowflake/registry_pulse_rsa_key.pub, without the BEGIN/END lines and without line breaks.

------------------------------------------------------------------------
-- Role and users: USERADMIN is the system role meant for this
------------------------------------------------------------------------
USE ROLE USERADMIN;

CREATE ROLE IF NOT EXISTS REGISTRY_PULSE_ROLE
  COMMENT = 'Registry Pulse pipeline: loads RAW, later builds dbt models';

-- Hang the custom role under SYSADMIN so admins keep control of whatever it creates.
GRANT ROLE REGISTRY_PULSE_ROLE TO ROLE SYSADMIN;

-- Let the human running this script use the role in Snowsight too.
SET my_user = CURRENT_USER();
GRANT ROLE REGISTRY_PULSE_ROLE TO USER IDENTIFIER($my_user);

CREATE USER IF NOT EXISTS REGISTRY_PULSE_SVC
  TYPE              = SERVICE              -- no password, no MFA, no Snowsight login
  RSA_PUBLIC_KEY    = '<PUBLIC_KEY_BODY>'
  DEFAULT_ROLE      = REGISTRY_PULSE_ROLE
  DEFAULT_WAREHOUSE = REGISTRY_PULSE_WH
  DEFAULT_NAMESPACE = REGISTRY_PULSE.RAW
  COMMENT           = 'Machine user for Lambda, Airflow and dbt (key-pair auth)';

GRANT ROLE REGISTRY_PULSE_ROLE TO USER REGISTRY_PULSE_SVC;

------------------------------------------------------------------------
-- Compute and storage objects: SYSADMIN owns them, the project role gets grants
------------------------------------------------------------------------
USE ROLE SYSADMIN;

CREATE WAREHOUSE IF NOT EXISTS REGISTRY_PULSE_WH
  WAREHOUSE_SIZE      = 'XSMALL'
  AUTO_SUSPEND        = 60      -- seconds idle before it stops billing
  AUTO_RESUME         = TRUE
  INITIALLY_SUSPENDED = TRUE
  COMMENT = 'Registry Pulse loads and transforms';

CREATE DATABASE IF NOT EXISTS REGISTRY_PULSE;
CREATE SCHEMA   IF NOT EXISTS REGISTRY_PULSE.RAW
  COMMENT = 'Landing zone: source data exactly as received';

GRANT USAGE ON WAREHOUSE REGISTRY_PULSE_WH TO ROLE REGISTRY_PULSE_ROLE;
GRANT USAGE ON DATABASE  REGISTRY_PULSE    TO ROLE REGISTRY_PULSE_ROLE;
-- dbt will create its own STAGING and MARTS schemas later.
GRANT CREATE SCHEMA ON DATABASE REGISTRY_PULSE TO ROLE REGISTRY_PULSE_ROLE;

GRANT USAGE, CREATE TABLE, CREATE STAGE, CREATE FILE FORMAT
  ON SCHEMA REGISTRY_PULSE.RAW TO ROLE REGISTRY_PULSE_ROLE;

------------------------------------------------------------------------
-- Check
------------------------------------------------------------------------
DESC USER REGISTRY_PULSE_SVC;   -- RSA_PUBLIC_KEY_FP should be filled in
SHOW GRANTS TO ROLE REGISTRY_PULSE_ROLE;
