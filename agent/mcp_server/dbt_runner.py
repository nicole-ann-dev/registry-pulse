"""run_dbt and list_sources: dbt commands with a fixed shape.

Safety:
- The target is always `agent` (profiles.yml: REGISTRY_PULSE_AGENT_DBT role, schema
  AGENT_DEV). The caller picks only the model name, never the target or flags.
- generate_schema_name puts every model in AGENT_DEV on that target, and the role can
  only write to AGENT_DEV. The dbt project is code the agent edits, so the grant is the
  guard that holds even if the macro is changed.
- The command is an argument list run without a shell, so no text is ever interpreted.
- Artifacts go to target_agent/, so an agent build never overwrites the dev run's.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

from . import safety

DBT_DIR = Path(__file__).resolve().parents[2] / "dbt"
DBT = str(Path(sys.executable).parent / "dbt")
TARGET = "agent"
SANDBOX_SCHEMA = "AGENT_DEV"
TARGET_PATH = "target_agent"
TIMEOUT_S = 600
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _run(args, timeout=TIMEOUT_S):
    return subprocess.run([DBT, *args, "--target", TARGET], cwd=DBT_DIR, capture_output=True,
                          text=True, timeout=timeout)


def list_nodes():
    """Sources and models in the project, from the manifest `dbt parse` writes.
    Parsing reads the project files only; it runs no warehouse queries."""
    out = _run(["parse", "--target-path", TARGET_PATH, "--quiet"], timeout=120)
    if out.returncode != 0:
        raise RuntimeError(_tail(out.stdout + out.stderr))
    manifest = json.loads((DBT_DIR / TARGET_PATH / "manifest.json").read_text())
    nodes = [n for n in manifest["nodes"].values() if n["resource_type"] == "model"]
    return nodes + list(manifest["sources"].values())


def model_names(nodes=None):
    return {n["name"] for n in (nodes or list_nodes()) if n["resource_type"] == "model"}


def build_command(model):
    """The only dbt command run_dbt can run. `+model` builds its parents too, so the
    sandbox has everything the model refs. `cautious` skips tests that also need models
    outside the selection (a relationships test to a dim that was not built)."""
    return ["build", "--select", f"+{model}", "--indirect-selection", "cautious",
            "--target-path", TARGET_PATH]


def check_sandbox(nodes):
    """Refuse to build if any model would land outside AGENT_DEV on the agent target.
    Checked from the parsed manifest, before dbt sends any SQL."""
    outside = sorted(f"{n['name']} -> {n['schema']}" for n in nodes
                     if n["resource_type"] == "model" and n["schema"].upper() != SANDBOX_SCHEMA)
    if outside:
        raise safety.UnsafeInput(f"Refusing to build: models resolve outside {SANDBOX_SCHEMA}: "
                                 + ", ".join(outside))


def run_build(model):
    nodes = list_nodes()
    model = safety.check_model_name(model, model_names(nodes))
    check_sandbox(nodes)
    results_file = DBT_DIR / TARGET_PATH / "run_results.json"
    results_file.unlink(missing_ok=True)   # never report a previous run's results
    try:
        out = _run(build_command(model))
    except subprocess.TimeoutExpired:
        return {"status": "fail", "model": model, "errors": [f"dbt build timed out after {TIMEOUT_S}s"]}

    if not results_file.exists():
        # dbt stopped before running anything: a parse or compile error in the project.
        return {"status": "fail", "model": model, "errors": [_tail(out.stdout + out.stderr)]}
    return summarize(json.loads(results_file.read_text()), model, out.returncode)


def summarize(run_results, model, returncode):
    nodes, errors, outside = [], [], []
    for r in run_results["results"]:
        # model.registry_pulse.stg_events -> stg_events; test.registry_pulse.unique_x.66eb -> unique_x
        parts = r["unique_id"].split(".")
        name = parts[2] if len(parts) > 2 else r["unique_id"]
        nodes.append({"node": name, "status": r["status"]})
        if r["status"] in ("error", "fail", "runtime error"):
            errors.append(f"{name}: {r.get('message')}")
        relation = (r.get("relation_name") or "").replace('"', "").upper()
        if r["unique_id"].startswith("model.") and relation and \
                f".{SANDBOX_SCHEMA}." not in relation:
            outside.append(relation)
    if outside:
        # Should be impossible (macro + grants). Report it loudly if it ever happens.
        errors.append(f"built outside {SANDBOX_SCHEMA}: {', '.join(outside)}")
    status = "pass" if returncode == 0 and not errors else "fail"
    return {"status": status, "model": model, "schema": SANDBOX_SCHEMA, "nodes": nodes,
            "errors": errors}


def _tail(text, lines=40):
    return "\n".join(_ANSI.sub("", text).strip().splitlines()[-lines:])
