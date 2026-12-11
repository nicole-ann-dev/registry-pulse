# dbt: RAW → STAGING → MARTS

```bash
cd dbt
../.venv/bin/dbt debug              # checks ~/.dbt/profiles.yml and the connection
../.venv/bin/dbt build              # builds STAGING views, MARTS tables, runs every test
../.venv/bin/dbt build --full-refresh -s fct_registry_events   # rebuild the fact from scratch
../.venv/bin/dbt source freshness   # warns if RAW_EVENTS has had no load in 24h, errors at 48h
```

`profiles.yml` lives in `~/.dbt/`, never in the repo. It uses the same service user and
key pair as the loader (`~/.snowflake/connections.toml`): `authenticator: snowflake_jwt`
plus `private_key_path`. No grants were needed: `REGISTRY_PULSE_ROLE` already has
`CREATE SCHEMA` on the database and owns the RAW tables, so it creates and owns `STAGING`.

| Model | Grain | What it does |
|---|---|---|
| `stg_events` | `event_id` | Types the VARIANT, folds v1 `price` and v2 `unit_price` into `price`, keeps `channel` (null in v1), drops duplicate deliveries, flags late events |
| `stg_products` | `product_id` | Types the catalog; latest load wins if a product is loaded twice |

Source mess and how staging handles it:
- **Duplicates** (same `event_id`, identical payload, same file): removed by the
  `QUALIFY ROW_NUMBER()` dedupe. Raw minus staging rows = exactly the extra copies.
- **Late events** (same `event_id` and `event_ts`, delivered in a file 1-4 days later): kept,
  since they are real events, and flagged with `is_late_arriving` (`event_ts` day < `batch_date`).
  Late events keep their original schema, so a v2 file can contain v1 events.
- No event is dated after the file that carries it (returns are emitted on the day they happen).

## Marts

| Model | Type | Grain | Materialized |
|---|---|---|---|
| `fct_registry_events` | fact | `event_id` | incremental (merge on `event_id`) |
| `dim_registry` | dimension | `registry_id` | table |
| `dim_product` | dimension | `product_id` | table |
| `registry_completion` | derived per-registry metric | `registry_id` | table |

The fact holds what happened (keys, timestamp, quantity, price, amount). The dimensions hold
what things are (a product's category, a registry's created date and totals). The ML job and
dashboards join the fact to the dimensions on the keys.

**Incremental filter: `loaded_at`, not `event_ts`.** Late events arrive with an `event_ts`
up to 4 days in the past, so `event_ts > max(event_ts)` would skip them for good. `loaded_at`
is when the row reached RAW, so a late event is always newer by that clock. The filter looks
back 3 hours, because `loaded_at` is taken when a COPY starts and parallel Lambda loads can
commit out of order (seen in practice: 12-05 got an earlier `loaded_at` than 12-04). The merge on
`event_id` makes re-reading those rows harmless.

Tests: unique + not_null on every key, relationships from the fact to both dimensions,
`tests/assert_fct_events_matches_stg_events.sql` (fact rows = staging rows) and
`tests/assert_completion_pct_in_range.sql`.

### Proof that late events land (2026-12-11)

1. Full build on days 11-01 to 12-01: 4,422 fact rows.
2. Uploaded 12-02 to 12-06, incremental build: merged 782 rows (798 raw minus 16 duplicates).
   Fact: 5,204 rows, max `event_ts` 2026-12-06 23:54.
3. Uploaded 12-07 (171 rows, 170 distinct `event_id`s, 14 late events dated 12-03 to 12-06).
   Incremental build merged 170 rows. Fact: 5,374 rows, 5,374 distinct `event_id`s, all 26 tests pass.
   All 14 late events landed, and all 14 have an `event_ts` before the old max, so an
   `event_ts` filter would have missed every one of them.

New days were made with `generate_events.py --days 37 --schema-change-day 20 --emit-from 2026-12-02`
(see the generator docstring for why a plain re-run with more days would double count).
