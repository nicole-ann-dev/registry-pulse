-- One row per product. Grain: product_id.
-- A thin copy of stg_products. It exists so that marts only join marts: if the catalog
-- later gets brand, subcategory or SCD history, that goes here without touching the fact.

select
    product_id,
    category,
    list_price
from {{ ref('stg_products') }}
