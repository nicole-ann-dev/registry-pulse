# Eval: does the agent fix the day-20 drift on its own?

**Input:** `stg_events.sql` and `stg_events.yml` in this folder: the model as it would
have been on day 19. It reads only `payload:price`, has no `channel`, and has no comment or
description that mentions v2, `unit_price` or channel. (Git never had this version: the day-5
model already had the fix, so this one was written by hand from the current model.)

**Expected:** the hand-written fix in `dbt/models/staging/stg_events.sql`:
`coalesce(payload:unit_price, payload:price)` into the existing `price` column, plus a new
`channel` column.

**The agent was not told** that a rename happened, what the new key is called, or that
late events still use the old key. It sees the fixture, the RAW table through
`describe_table` / `sample_rows`, and a system prompt of general rules (keep output names
stable, handle every shape in the data). It cannot see STAGING or MARTS, which already
contain the answer.

```bash
.venv/bin/python -m agent.writer --model stg_events --source RAW.RAW_EVENTS \
  --sql agent/evals/stg_events_price_only/stg_events.sql \
  --yml agent/evals/stg_events_price_only/stg_events.yml
```

## Results, 2026-12-14 (claude-opus-5-5, effort high)

| Run | Looked at | Drafts | price | channel | Test added | Calls | Cost |
|---|---|---|---|---|---|---|---|
| 1 (`agent_output/`) | describe_table, sample_rows(20) | 1, accepted | `coalesce(unit_price::number(10,2), price::number(10,2))` | ✅ | accepted_values web/ios/android | 3 | $0.108 |
| 2 | same | 1, accepted | same as run 1 | ✅ | same | 3 | $0.093 |
| 3 | same | 1, accepted | `coalesce(unit_price, price)::number(10,2)` (same result) | ✅ | same | 3 | $0.085 |

All three runs wrote the coalesce fix with v2 first, the same as the hand-written version. All three
kept the output column name `price`, so nothing downstream breaks. In all three, the agent
justified the coalesce with the same evidence a person would use: the `price` and
`unit_price` row counts add up to the table total, so the keys never appear on the same event.
Run 1 explained `price` last being seen on 2026-11-22 as late-arriving v1 events.

**Differences from the hand-written model:**
- It added an `accepted_values` test on `channel`, which the hand-written yml lacks. It is
  correct: the generator only emits web, ios and android. But the agent inferred it from 20
  sampled rows, and the harness only compiles tests, it does not run them. Day 9: build the
  draft in AGENT_DEV and run its tests before a PR is opened.
- The comments are longer and cite dates from `describe_table`.
- It kept the old header comment ("One row per registry event, typed."), where the
  hand-written one says both schema versions are folded together.
