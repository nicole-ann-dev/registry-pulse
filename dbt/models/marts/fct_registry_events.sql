-- One row per registry event. Grain: event_id.
--
-- Incremental: each run reads only events that were LOADED recently, then merges on event_id.
-- Filter on loaded_at, not event_ts: a late event arrives with an event_ts 1-4 days in the past,
-- so `event_ts > max(event_ts)` would skip it forever. loaded_at is when it reached the
-- warehouse, so it is always newer than what the fact already holds.
--
-- The 3-hour lookback covers loads that commit out of order: loaded_at is CURRENT_TIMESTAMP()
-- at the START of the Lambda's COPY, so a slow COPY can commit after a faster one that started
-- later. Re-reading 3 hours costs little, and the merge on event_id makes the overlap harmless.

{{
    config(
        materialized='incremental',
        unique_key='event_id',
        incremental_strategy='merge',
        on_schema_change='fail'
    )
}}

with events as (

    select * from {{ ref('stg_events') }}

    {% if is_incremental() %}
    where loaded_at > (
        select dateadd(hour, -3, max(loaded_at)) from {{ this }}
    )
    {% endif %}

)

select
    -- keys
    event_id,
    registry_id,
    product_id,             -- null for registry_created

    -- what and when
    event_type,
    event_ts,
    event_ts::date                                  as event_date,
    channel,                -- null before schema v2
    -- due dates are kept on the event, not only in dim_registry, so the ML job can ask
    -- "what was the due date as of day X" without seeing later changes
    due_date,               -- registry_created and due_date_changed only
    previous_due_date,      -- due_date_changed only

    -- measures
    quantity,
    price                                           as unit_price,
    quantity * price                                as amount,

    -- lineage
    schema_version,
    batch_date,
    is_late_arriving,
    loaded_at
from events
