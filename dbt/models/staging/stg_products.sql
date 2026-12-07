-- One row per product, typed. Grain: product_id.

with source as (

    select * from {{ source('raw', 'raw_products') }}

),

parsed as (

    select
        payload:product_id::string           as product_id,
        payload:category::string             as category,
        payload:price::number(10, 2)         as list_price,
        file_name,
        loaded_at
    from source

)

select *
from parsed
-- If a newer catalog file is loaded later, the latest record for each product wins.
qualify row_number() over (partition by product_id order by loaded_at desc, file_name desc) = 1
