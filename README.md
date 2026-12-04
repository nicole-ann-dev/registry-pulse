# Registry Pulse

An AI-native data platform for a baby registry. Simulated registry events flow from S3 into Snowflake, get modeled with dbt, and run on Airflow.

An AI agent watches for changes in the source data, writes and tests the dbt fix, and opens a pull request for review. A nightly ML pipeline predicts which registries will get a purchase in the next 7 days.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.11 .venv
source .venv/bin/activate
uv pip install -r requirements.txt
```

Status: in progress.
