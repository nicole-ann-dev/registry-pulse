"""Run the model-writing agent.

  .venv/bin/python -m agent.writer --model stg_events --source RAW.RAW_EVENTS
      Starts from the model as it is in dbt/models.

  .venv/bin/python -m agent.writer --model stg_events --source RAW.RAW_EVENTS \\
      --sql agent/evals/stg_events_price_only/stg_events.sql \\
      --yml agent/evals/stg_events_price_only/stg_events.yml
      Starts from a given version (the eval: the model before the day-20 fix).

Output: agent/drafts/<run_id>/ (gitignored): attempt_N/ with the draft and its compiled SQL,
and run_log.json.
"""

import argparse
import asyncio
from pathlib import Path

import yaml

from . import agent, sandbox_compile


def current_yml(model):
    """The model's entry from whichever properties file in dbt/models describes it."""
    for path in (sandbox_compile.DBT_DIR / "models").rglob("*.yml"):
        doc = yaml.safe_load(path.read_text()) or {}
        for m in doc.get("models") or []:
            if m.get("name") == model:
                return yaml.safe_dump({"version": 2, "models": [m]}, sort_keys=False)
    raise SystemExit(f"No yml entry for {model} under dbt/models")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--source", required=True, help="e.g. RAW.RAW_EVENTS")
    ap.add_argument("--sql", type=Path, help="starting .sql (default: the model in dbt/models)")
    ap.add_argument("--yml", type=Path, help="starting .yml (default: its entry in dbt/models)")
    args = ap.parse_args()

    sql_path = args.sql or sandbox_compile.find_model_sql(args.model)
    sql = sql_path.read_text()
    yml = args.yml.read_text() if args.yml else current_yml(args.model)
    source = args.source if args.source.count(".") == 2 else f"REGISTRY_PULSE.{args.source}"
    inputs = {"sql": str(sql_path), "yml": str(args.yml or "dbt/models (current)")}

    log, run_dir = asyncio.run(agent.run(args.model, source.upper(), sql, yml, inputs))

    t = log["totals"]
    looked = [f"{e['tool']}({e['input'].get('table')}{', n=' + str(e['input']['n']) if 'n' in e['input'] else ''})"
              for e in log["events"] if e["type"] == "tool_call"]
    drafts = [e for e in log["events"] if e["type"] == "draft"]
    print(f"\noutcome:    {log['outcome']}  ({log.get('duration_s')}s)")
    print(f"looked at:  {', '.join(looked) or 'nothing'}")
    for d in drafts:
        print(f"draft {d['attempt']}:    {'accepted' if d['accepted'] else 'rejected'}  {d['folder']}")
        for p in d["problems"]:
            print(f"            - {p.splitlines()[0][:150]}")
    print(f"tokens:     {t['input_tokens']:,} in, {t['cache_read_input_tokens']:,} cache read, "
          f"{t['cache_creation_input_tokens']:,} cache write, {t['output_tokens']:,} out "
          f"over {t['api_calls']} calls")
    print(f"cost:       ${t['cost_usd']:.4f}{' (incomplete: unpriced model)' if t.get('cost_incomplete') else ''}")
    print(f"log:        {run_dir / 'run_log.json'}")


if __name__ == "__main__":
    main()
