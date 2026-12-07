# dbt: RAW → STAGING

```bash
cd dbt
../.venv/bin/dbt debug              # checks ~/.dbt/profiles.yml and the connection
../.venv/bin/dbt build              # builds views in STAGING and runs every test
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

Known source quirk: the generator's "late" events are second copies of an existing event
with a new `event_id` and `event_ts` moved 1-4 days back. Dedupe on `event_id` cannot catch
them. They are flagged with `is_late_arriving` and still counted; see the Day 5 PR.
