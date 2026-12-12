-- One row per registry. Grain: registry_id.
--
-- Built from every registry_id seen in the fact, not only from registry_created events.
-- If a registry's created event arrives late, its item events can land first. Driving from
-- registry_created would drop those rows from the dimension and orphan them in the fact.
-- Instead the registry gets a row anyway, with created_at null until the event arrives
-- (Kimball calls this an "inferred member").
--
-- due_date is the latest one known: from the most recent due_date_changed event, else from
-- registry_created. original_due_date is the one given at sign-up.
--
-- Counts are units (sum of quantity), because an item added with quantity 2 needs two purchases.

with events as (

    select * from {{ ref('fct_registry_events') }}

)

select
    registry_id,
    min(case when event_type = 'registry_created' then event_ts end)                       as created_at,
    min(case when event_type = 'registry_created' then event_date end)                     as created_date,
    -- max_by skips rows whose ordering value is null, so only due-date events compete
    max_by(due_date, case when due_date is not null then event_ts end)                     as due_date,
    max(case when event_type = 'registry_created' then due_date end)                       as original_due_date,
    count_if(event_type = 'due_date_changed')                                              as due_date_changes,
    min(event_ts)                                                                          as first_activity_at,
    max(event_ts)                                                                          as last_activity_at,
    coalesce(sum(case when event_type = 'item_added' then quantity end), 0)               as items_added,
    coalesce(sum(case when event_type in ('gift_purchased', 'item_purchased') then quantity end), 0)
                                                                                           as items_purchased,
    coalesce(sum(case when event_type = 'item_returned' then quantity end), 0)            as items_returned
from events
group by registry_id
