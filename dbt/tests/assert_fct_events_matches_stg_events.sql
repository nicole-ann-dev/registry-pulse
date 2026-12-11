-- The incremental fact must hold exactly the events in staging: no event missed (a late
-- event the filter skipped) and none counted twice (a merge that failed to dedupe).
-- Returns a row, and so fails, when the counts differ.
-- Written as a singular test so the project needs no package (dbt_utils.equal_rowcount
-- does the same).

with counts as (

    select
        (select count(*) from {{ ref('fct_registry_events') }}) as fct_rows,
        (select count(*) from {{ ref('stg_events') }})          as stg_rows

)

select *
from counts
where fct_rows != stg_rows
