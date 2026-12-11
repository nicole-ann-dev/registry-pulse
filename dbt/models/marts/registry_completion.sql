-- One row per registry: how much of what was added has been bought, net of returns.
-- Grain: registry_id.
--
-- Computed per product first, then summed. Buying a stroller three times does not
-- complete the crib: each product counts at most the quantity that was added
-- (least(net purchased, added)). A plain sum(purchased) / sum(added) could pass 100%.

with events as (

    select * from {{ ref('fct_registry_events') }}
    where product_id is not null

),

per_product as (

    select
        registry_id,
        product_id,
        sum(case when event_type = 'item_added' then quantity else 0 end)                         as added,
        sum(case when event_type in ('gift_purchased', 'item_purchased') then quantity else 0 end) as purchased,
        sum(case when event_type = 'item_returned' then quantity else 0 end)                      as returned
    from events
    group by registry_id, product_id

),

per_registry as (

    select
        registry_id,
        sum(added)                                                  as items_added,
        sum(purchased)                                              as items_purchased,
        sum(returned)                                               as items_returned,
        sum(least(greatest(purchased - returned, 0), added))        as items_fulfilled
    from per_product
    group by registry_id

)

select
    r.registry_id,
    coalesce(p.items_added, 0)                                      as items_added,
    coalesce(p.items_purchased, 0)                                  as items_purchased,
    coalesce(p.items_returned, 0)                                   as items_returned,
    coalesce(p.items_fulfilled, 0)                                  as items_fulfilled,
    -- null, not 0, when nothing was added: an empty registry is not "0% complete"
    round(100 * p.items_fulfilled / nullif(p.items_added, 0), 1)    as pct_complete
from {{ ref('dim_registry') }} r
left join per_registry p using (registry_id)
