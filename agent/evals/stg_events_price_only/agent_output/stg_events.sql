-- One row per registry event, typed.
-- Grain: event_id. Duplicate deliveries of the same event_id are removed here.

with source as (

    select * from {{ source('raw', 'raw_events') }}

),

parsed as (

    select
        payload:event_id::string                     as event_id,
        payload:event_type::string                   as event_type,
        payload:event_ts::timestamp_tz               as event_ts,
        payload:registry_id::string                  as registry_id,
        payload:product_id::string                   as product_id,
        payload:category::string                     as category,
        payload:quantity::int                        as quantity,
        -- price was renamed to unit_price in schema_version 2 (batches from 2026-11-21 on;
        -- price last seen 2026-11-22). Late-arriving v1 events can still carry price,
        -- so read both. The two keys never appear on the same event.
        coalesce(
            payload:unit_price::number(10, 2),
            payload:price::number(10, 2)
        )                                            as price,
        -- channel (web / ios / android) only sent by schema_version 2; null for older events.
        payload:channel::string                      as channel,
        -- registry_created: the due date. due_date_changed: the new one, plus the one it replaced.
        payload:due_date::date                       as due_date,
        payload:previous_due_date::date              as previous_due_date,
        payload:schema_version::int                  as schema_version,

        -- lineage: where and when this row entered the warehouse
        -- file_name looks like events/dt=2026-11-01/events.jsonl
        split_part(split_part(file_name, 'dt=', 2), '/', 1)::date
                                                     as batch_date,
        file_name,
        file_row_number,
        loaded_at

    from source

),

deduped as (

    select *
    from parsed
    -- Keep the first copy that arrived. file_name and file_row_number break ties so the
    -- choice is deterministic when both copies came in the same file (same loaded_at).
    qualify row_number() over (
        partition by event_id
        order by loaded_at, file_name, file_row_number
    ) = 1

)

select
    event_id,
    event_type,
    event_ts,
    registry_id,
    product_id,
    category,
    quantity,
    price,
    channel,
    due_date,
    previous_due_date,
    schema_version,
    batch_date,
    -- event happened on an earlier day than the batch that delivered it
    event_ts::date < batch_date                      as is_late_arriving,
    file_name,
    loaded_at
from deduped
