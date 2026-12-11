-- pct_complete is capped per product, so it must stay within 0-100.
select registry_id, pct_complete
from {{ ref('registry_completion') }}
where pct_complete < 0 or pct_complete > 100
