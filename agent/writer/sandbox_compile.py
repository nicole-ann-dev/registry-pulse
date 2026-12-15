"""Compile a drafted model with dbt, without touching the real project.

The dbt project is copied to a temp folder, the draft replaces the model there, and
`dbt compile --target agent` runs on the copy. The real dbt/models files are only ever read.

Why a copy: dbt only compiles models that live in the project, so the draft has to be
inside one. Writing it into dbt/models, even briefly, would break the rule that the agent
never writes over real models (a crash mid-run would leave it there).
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DBT_DIR = REPO / "dbt"
DBT = str(Path(sys.executable).parent / "dbt")
SKIP = shutil.ignore_patterns("target", "target_agent", "logs", "dbt_packages")
TIMEOUT_S = 300


def find_model_sql(model, project=DBT_DIR):
    matches = list((project / "models").rglob(f"{model}.sql"))
    if len(matches) != 1:
        raise FileNotFoundError(f"Expected one {model}.sql under {project}/models, found {matches}")
    return matches[0]


def remove_model_from_yml(project, model):
    """Delete `model`'s entry from every properties file in the copied project, so the
    draft yml is the only definition (dbt refuses a model described twice)."""
    for path in (project / "models").rglob("*.yml"):
        doc = yaml.safe_load(path.read_text())
        if not isinstance(doc, dict) or not doc.get("models"):
            continue
        kept = [m for m in doc["models"] if m.get("name") != model]
        if len(kept) != len(doc["models"]):
            doc["models"] = kept
            path.write_text(yaml.safe_dump(doc, sort_keys=False))


def compile_draft(model, sql, schema_yml):
    """Returns (ok, compiled_sql or None, dbt output tail)."""
    with tempfile.TemporaryDirectory(prefix="rp_agent_compile_") as tmp:
        project = Path(tmp) / "dbt"
        shutil.copytree(DBT_DIR, project, ignore=SKIP)
        model_sql = find_model_sql(model, project)
        model_sql.write_text(sql)
        remove_model_from_yml(project, model)
        (model_sql.parent / f"_{model}__draft.yml").write_text(schema_yml)

        # `--select model` also compiles the tests attached to it, so a test with bad
        # arguments fails here. Target `agent` uses the sandbox role; compile runs no DDL.
        out = subprocess.run(
            [DBT, "compile", "--select", model, "--target", "agent", "--project-dir", str(project),
             "--target-path", str(Path(tmp) / "target"), "--no-partial-parse", "--quiet"],
            cwd=project, capture_output=True, text=True, timeout=TIMEOUT_S)
        log = _tail(out.stdout + out.stderr)
        if out.returncode != 0:
            return False, None, log
        # dbt names the compiled folder after the project name, not the directory.
        compiled = next((Path(tmp) / "target" / "compiled").glob(
            f"*/{model_sql.relative_to(project)}"), None)
        if compiled is None:
            return False, None, "dbt compile succeeded but wrote no compiled SQL for the model"
        return True, compiled.read_text(), log


def _tail(text, lines=30):
    return "\n".join(text.strip().splitlines()[-lines:])
