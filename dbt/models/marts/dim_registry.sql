-- One row per registry. Grain: registry_id.
--
-- Built from every registry_id seen in the fact, not only from registry_created events.
-- If a registry's created event arrives late, its item events can land first. Driving from
-- registry_created would drop those rows from the dimension and orphan them in the fact.
-- Instead the registry gets a row anyway, with created_at null until the event arrives
-- (Kimball calls this an "inferred member").
--
-- Counts are units (sum of quantity), because an item added with quantity 2 needs two purchases.

with events as (

    select * from {{ ref('fct_registry_events') }}

)

select
    registry_id,
    min(case when event_type = 'registry_created' then event_ts end)                       as created_at,
    min(case when event_type = 'registry_created' then event_date end)                     as created_date,
    min(event_ts)                                                                          as first_activity_at,
    max(event_ts)                                                                          as last_activity_at,
    coalesce(sum(case when event_type = 'item_added' then quantity end), 0)               as items_added,
    coalesce(sum(case when event_type in ('gift_purchased', 'item_purchased') then quantity end), 0)
                                                                                           as items_purchased,
    coalesce(sum(case when event_type = 'item_returned' then quantity end), 0)            as items_returned
from events
group by registry_id
