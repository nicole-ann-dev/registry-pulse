{#
  dbt's default puts custom schemas under the target schema (STAGING_STAGING, STAGING_MARTS).
  This project has one environment and one developer, so use the custom schema name as is:
  +schema: staging -> STAGING, +schema: marts -> MARTS.
  On a team you would keep the default in dev (per-developer schemas) and only use this in prod.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim | upper }}
    {%- endif -%}
{%- endmacro %}
