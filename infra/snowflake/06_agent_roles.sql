-- 06_agent_roles.sql
-- Run once in Snowsight as an admin. Creates the least-privilege identity the drift agent's
-- MCP server uses. Safe to re-run: CREATE ... IF NOT EXISTS, and grants are idempotent.
--
-- Two roles, one user:
--   REGISTRY_PULSE_AGENT_READER  SELECT on RAW, STAGING, MARTS. Nothing else.
--                                Used by describe_table, sample_rows, list_sources.
--   REGISTRY_PULSE_AGENT_DBT     READER plus ownership of the AGENT_DEV sandbox schema.
--                                Used by run_dbt. Cannot write to RAW, STAGING or MARTS.
--   REGISTRY_PULSE_AGENT_SVC     Key-pair service user holding both roles.
--
-- Before running: replace <PUBLIC_KEY_BODY> with the contents of
-- ~/.snowflake/registry_pulse_agent_rsa_key.pub, without the BEGIN/END lines and line breaks.

------------------------------------------------------------------------
-- Roles and user: USERADMIN
------------------------------------------------------------------------
USE ROLE USERADMIN;

CREATE ROLE IF NOT EXISTS REGISTRY_PULSE_AGENT_READER
  COMMENT = 'Drift agent MCP server: read-only on RAW, STAGING, MARTS';
CREATE ROLE IF NOT EXISTS REGISTRY_PULSE_AGENT_DBT
  COMMENT = 'Drift agent dbt builds: reader plus the AGENT_DEV sandbox only';

-- DBT inherits READER: dbt has to read RAW to build staging models in the sandbox.
GRANT ROLE REGISTRY_PULSE_AGENT_READER TO ROLE REGISTRY_PULSE_AGENT_DBT;
-- Admins keep control of what these roles create.
GRANT ROLE REGISTRY_PULSE_AGENT_DBT    TO ROLE SYSADMIN;

CREATE USER IF NOT EXISTS REGISTRY_PULSE_AGENT_SVC
  TYPE                    = SERVICE        -- no password, no Snowsight login
  RSA_PUBLIC_KEY          = '<PUBLIC_KEY_BODY>'
  DEFAULT_ROLE            = REGISTRY_PULSE_AGENT_READER
  DEFAULT_WAREHOUSE       = REGISTRY_PULSE_WH
  DEFAULT_NAMESPACE       = REGISTRY_PULSE.RAW
  -- Secondary roles would add the DBT role's write access to every READER session.
  -- Empty list: a session has exactly the privileges of the role it was opened with.
  DEFAULT_SECONDARY_ROLES = ()
  COMMENT                 = 'Drift agent MCP server (key-pair auth)';

GRANT ROLE REGISTRY_PULSE_AGENT_READER TO USER REGISTRY_PULSE_AGENT_SVC;
GRANT ROLE REGISTRY_PULSE_AGENT_DBT    TO USER REGISTRY_PULSE_AGENT_SVC;

-- Guard rails on the user (USERADMIN owns it): a runaway query stops after 2 minutes,
-- and every agent query is tagged so it is easy to find in QUERY_HISTORY.
ALTER USER REGISTRY_PULSE_AGENT_SVC SET
  STATEMENT_TIMEOUT_IN_SECONDS = 120
  QUERY_TAG                    = 'registry_pulse_agent';

------------------------------------------------------------------------
-- Sandbox schema: SYSADMIN creates it, then hands ownership to the DBT role
------------------------------------------------------------------------
USE ROLE SYSADMIN;
CREATE SCHEMA IF NOT EXISTS REGISTRY_PULSE.AGENT_DEV
  COMMENT = 'Drift agent dbt builds. Disposable: never read by anything downstream';
GRANT OWNERSHIP ON SCHEMA REGISTRY_PULSE.AGENT_DEV
  TO ROLE REGISTRY_PULSE_AGENT_DBT COPY CURRENT GRANTS;

------------------------------------------------------------------------
-- Read grants: SECURITYADMIN (has MANAGE GRANTS, needed for FUTURE grants)
------------------------------------------------------------------------
USE ROLE SECURITYADMIN;

GRANT USAGE ON WAREHOUSE REGISTRY_PULSE_WH TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT USAGE ON DATABASE  REGISTRY_PULSE    TO ROLE REGISTRY_PULSE_AGENT_READER;

GRANT USAGE ON SCHEMA REGISTRY_PULSE.RAW     TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT USAGE ON SCHEMA REGISTRY_PULSE.STAGING TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT USAGE ON SCHEMA REGISTRY_PULSE.MARTS   TO ROLE REGISTRY_PULSE_AGENT_READER;

-- Existing objects
GRANT SELECT ON ALL TABLES IN SCHEMA REGISTRY_PULSE.RAW     TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON ALL VIEWS  IN SCHEMA REGISTRY_PULSE.STAGING TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON ALL TABLES IN SCHEMA REGISTRY_PULSE.MARTS   TO ROLE REGISTRY_PULSE_AGENT_READER;

-- Objects created later. dbt replaces views and tables on every run; without FUTURE
-- grants the reader would lose access after the next dbt build.
GRANT SELECT ON FUTURE TABLES IN SCHEMA REGISTRY_PULSE.RAW     TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON FUTURE VIEWS  IN SCHEMA REGISTRY_PULSE.STAGING TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON FUTURE TABLES IN SCHEMA REGISTRY_PULSE.STAGING TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON FUTURE TABLES IN SCHEMA REGISTRY_PULSE.MARTS   TO ROLE REGISTRY_PULSE_AGENT_READER;
GRANT SELECT ON FUTURE VIEWS  IN SCHEMA REGISTRY_PULSE.MARTS   TO ROLE REGISTRY_PULSE_AGENT_READER;

------------------------------------------------------------------------
-- Check
------------------------------------------------------------------------
DESC USER REGISTRY_PULSE_AGENT_SVC;                 -- RSA_PUBLIC_KEY_FP filled in
SHOW GRANTS TO ROLE REGISTRY_PULSE_AGENT_READER;     -- USAGE + SELECT only
SHOW GRANTS TO ROLE REGISTRY_PULSE_AGENT_DBT;        -- READER + OWNERSHIP of AGENT_DEV
SHOW FUTURE GRANTS IN SCHEMA REGISTRY_PULSE.MARTS;
