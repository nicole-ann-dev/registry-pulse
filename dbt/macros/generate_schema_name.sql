{#
  dbt's default puts custom schemas under the target schema (STAGING_STAGING, STAGING_MARTS).
  This project has one environment and one developer, so use the custom schema name as is:
  +schema: staging -> STAGING, +schema: marts -> MARTS.
  On a team you would keep the default in dev (per-developer schemas) and only use this in prod.

  Exception: the `agent` target (the drift agent's run_dbt tool) ignores +schema and builds
  everything in its own schema, AGENT_DEV. The agent's role also has no write grant anywhere
  else, so a change to this macro could not make it write to STAGING or MARTS.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if target.name == 'agent' or custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim | upper }}
    {%- endif -%}
{%- endmacro %}
