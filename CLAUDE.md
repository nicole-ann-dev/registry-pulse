# Registry Pulse

Portfolio project for a Senior Data Engineer role at Babylist: a baby-registry data platform built end to end.

## Stack
Python, AWS (S3, Lambda), Snowflake, dbt, Airflow, Claude API, MCP.

## Pipeline
1. `generator/generate_events.py` makes fake registry events as newline-delimited JSON, one folder per day (`out/dt=YYYY-MM-DD/events.jsonl`). The mess is on purpose:
   - duplicate events (same `event_id` sent twice)
   - late-arriving events (`event_ts` older than the batch)
   - a schema change on day 20: `price` renamed to `unit_price`, `channel` added
2. Events land in S3 (bucket `registry-pulse-raw-nicole`, `us-east-2`).
3. Lambda loads new S3 files into Snowflake.
4. dbt models raw events into staging and marts.
5. Airflow orchestrates the run.

## Headline feature
An AI agent (Claude API + MCP) detects source schema drift, writes and tests the dbt fix, and opens a GitHub PR for a human to review.

## Also
Nightly ML scoring that predicts which registries get a purchase in the next 7 days.

## Repo layout
- `generator/`: event simulator
- `infra/`: AWS setup and S3 upload scripts
- `dbt/`: dbt project
- `airflow/`: DAGs
- `agent/`: schema-drift agent
- `out/`: generated data (gitignored, never commit it)

## About the developer
- Data scientist with SQL, PySpark, Databricks, Airflow and ML experience.
- New to Snowflake, dbt, AWS and MCP: relate new concepts to the Databricks/PySpark equivalent where it helps.
- Explain each design choice and the alternative that was rejected, because every choice has to be defended in interviews.
- Works 45 to 60 minutes a day: keep each step small and end at a clean commit.

## Setup
- Python 3.11 venv managed with uv (installed at `~/.local/bin/uv`). Don't use conda (it hangs) or Homebrew (it builds from source).
- Create: `uv venv --python 3.11 .venv && uv pip install -r requirements.txt`
- Run scripts with `.venv/bin/python`, not the Anaconda Python 3.9 on PATH.

## Conventions
- Never commit credentials, `.env` files or generated data.
- AWS region is `us-east-2`.
