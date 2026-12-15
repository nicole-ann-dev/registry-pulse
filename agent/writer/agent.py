"""The model-writing agent: Claude + the registry-pulse MCP server.

Given a source table and the current staging model, Claude looks at the source through the
MCP tools, then submits an updated model .sql and schema .yml. The harness checks the
draft (guardrails.py, sandbox_compile.py) and, if it fails, sends the reasons back so Claude
can fix it, up to MAX_SUBMISSIONS times. Files go to agent/drafts/<run_id>/ only.
"""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import anthropic
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from . import guardrails, sandbox_compile
from .runlog import RunLog

REPO = Path(__file__).resolve().parents[2]
DRAFTS = REPO / "agent" / "drafts"

MODEL = "claude-opus-5-5"
EFFORT = "high"           # writing SQL that must be right: worth more thinking than the default
MAX_TOKENS = 16000        # per response; a draft is ~3k tokens, the rest is room to think
MAX_TURNS = 12            # API calls per run, a hard stop on a looping agent
MAX_SUBMISSIONS = 3       # drafts the harness will check before giving up
MCP_TOOLS = ("describe_table", "sample_rows")   # run_dbt and list_sources are not offered

SYSTEM = """\
You are a senior analytics engineer maintaining the dbt project of a baby-registry data \
platform on Snowflake. Raw events land in a table with one VARIANT column, `payload`, \
holding the event JSON exactly as the source sent it, plus load metadata columns.

Your job: bring one staging model up to date with its source. Sources change without \
notice: fields get added, renamed, or stop being sent, and old files keep the old shape \
(late-arriving events can carry an older schema in a newer batch). The model must handle \
every shape present in the data, not just the latest.

How to work:
1. Use describe_table on the source table. For a RAW table it lists the JSON keys in \
payload per batch date: when each key first and last appeared. Compare that with what \
the model reads.
2. Use sample_rows if you need to see actual values (types, formats, which events carry a \
key, whether two keys ever appear together).
3. Decide what to change, then call submit_draft with the full updated model SQL and its \
schema yml. Change only what the source requires; keep everything else as it is, \
including comments, the dedupe logic and the grain.

Rules for the SQL:
- Read JSON fields as payload:key::type. Only use keys describe_table reported.
- Keep existing output column names and types stable: downstream models and dashboards \
depend on them. If the source renames a field, map both the old and new key into the \
existing output column.
- New fields become new output columns, named in snake_case, placed next to related \
columns. Add a short comment where the logic is not obvious, e.g. which schema version \
sends what.
- Snowflake SQL, dbt Jinja ({{ source(...) }}), no other models or tables.

Rules for the schema yml:
- `version: 2` and one entry under `models:` for this model, nothing else.
- Keep existing tests and descriptions. Describe every new or changed column, saying \
which source key(s) it comes from and when it is null.
- Add data_tests that would catch a regression of your change, using only dbt's built-in \
tests (unique, not_null, accepted_values, relationships). Use the `arguments:` form for \
test arguments, as the existing yml does. Only add a test the current data passes: check \
values with sample_rows first, and do not add not_null to a column that is legitimately \
null for some events.

submit_draft runs checks: dbt compile, every column and JSON key must exist in the \
source, and every yml column must be in the SQL output. If it reports errors, fix them \
and submit again. After a draft is accepted, stop.\
"""

SUBMIT_TOOL = {
    "name": "submit_draft",
    "description": (
        "Submit the complete updated model. The harness writes it to a draft folder (never "
        "over the real model), compiles it with dbt and checks every column and JSON key "
        "against the source. Returns 'accepted' or the list of problems to fix."),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "The full model .sql file."},
            "schema_yml": {"type": "string",
                           "description": "The full properties .yml for this one model."},
            "change_summary": {
                "type": "string",
                "description": "What changed in the source, what you changed, and why. "
                               "For the pull request description."},
        },
        "required": ["sql", "schema_yml", "change_summary"],
        "additionalProperties": False,
    },
}


def api_key_from_keychain(service="anthropic-api-key"):
    """The key lives in the macOS keychain, never in the repo, an env file or the shell
    environment. `security` prints only the password with -w."""
    out = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                         capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        raise SystemExit(f"No keychain entry '{service}'. Add it with:\n"
                         f"  security add-generic-password -s {service} -a $USER -w")
    return out.stdout.strip()


def new_run_dir(model):
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"_{model}"
    path = DRAFTS / run_id
    path.mkdir(parents=True)
    return run_id, path


def _same_table(arg, source):
    """True if the agent's table argument names the source (any of the spellings the MCP
    server accepts: RAW_EVENTS, RAW.RAW_EVENTS, REGISTRY_PULSE.RAW.RAW_EVENTS)."""
    if not isinstance(arg, str):
        return False
    want = source.upper().split(".")          # ['REGISTRY_PULSE', 'RAW', 'RAW_EVENTS']
    got = arg.strip().upper().split(".")
    return got == want[-len(got):] if 1 <= len(got) <= 3 else False


class Agent:
    def __init__(self, mcp, client, log, run_dir, model, source):
        self.mcp, self.client, self.log, self.run_dir = mcp, client, log, run_dir
        self.model, self.source = model, source
        self.source_description = None   # describe_table result for the source, the ground truth
        self.submissions = 0

    # ---------------------------------------------------------------- tools

    async def call_mcp(self, name, args):
        result = await self.mcp.call_tool(name, args)
        text = "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")
        structured = result.structured_content
        if isinstance(structured, dict) and set(structured) == {"result"}:
            structured = structured["result"]     # MCP wraps non-object return values
        return text, bool(result.is_error), structured

    async def describe_source(self):
        if self.source_description is None:
            text, is_error, structured = await self.call_mcp("describe_table", {"table": self.source})
            if is_error:
                raise RuntimeError(f"describe_table {self.source} failed: {text}")
            self.source_description = structured or json.loads(text)
        return self.source_description

    async def run_tool(self, block):
        """Returns (content, is_error, accepted_draft_or_None)."""
        name, args = block.name, block.input
        if name in MCP_TOOLS:
            # Harness rule on top of the MCP server's allow list: this agent may only look at
            # its source. Staging and marts tables would show it the answer (or a stale one).
            if not _same_table(args.get("table"), self.source):
                msg = f"Only the source table {self.source} is available to you."
                self.log.event("tool_call", tool=name, input=args, is_error=True, result=msg)
                return msg, True, None
            text, is_error, structured = await self.call_mcp(name, args)
            if name == "describe_table" and not is_error:
                self.source_description = structured or json.loads(text)
            self.log.event("tool_call", tool=name, input=args, is_error=is_error,
                           result_chars=len(text), result=structured or text)
            return text, is_error, None
        if name == "submit_draft":
            return await self.check_draft(args)
        return f"Unknown tool {name}", True, None

    async def check_draft(self, args):
        self.submissions += 1
        attempt_dir = self.run_dir / f"attempt_{self.submissions}"
        attempt_dir.mkdir()
        sql_path = guardrails.draft_file(attempt_dir, f"{self.model}.sql")
        yml_path = guardrails.draft_file(attempt_dir, f"{self.model}.yml")
        sql_path.write_text(args["sql"])
        yml_path.write_text(args["schema_yml"])
        guardrails.draft_file(attempt_dir, "change_summary.md").write_text(args["change_summary"])

        checks, problems = [], []
        try:
            entry = guardrails.check_schema_yml(args["schema_yml"], self.model)
            checks.append("yml: parses, one model")
            ok, compiled, dbt_log = sandbox_compile.compile_draft(self.model, args["sql"],
                                                                  args["schema_yml"])
            if not ok:
                raise guardrails.DraftRejected(f"dbt compile failed:\n{dbt_log}")
            guardrails.draft_file(attempt_dir, f"{self.model}.compiled.sql").write_text(compiled)
            checks.append("dbt compile")

            desc = await self.describe_source()
            columns = [c["column_name"] for c in desc["columns"]]
            keys = list(desc.get("payload_keys", {}).get("keys", {}))
            out_cols = guardrails.check_compiled_sql(compiled, desc["table"], columns, keys)
            checks.append("reads only the source; every column and JSON key exists")
            guardrails.check_yml_matches_sql(guardrails.yml_columns(entry), out_cols)
            checks.append("yml columns are SQL output columns")
        except guardrails.DraftRejected as e:
            problems.append(str(e))

        accepted = not problems
        self.log.event("draft", attempt=self.submissions, folder=str(attempt_dir.relative_to(REPO)),
                       accepted=accepted, checks_passed=checks, problems=problems,
                       change_summary=args["change_summary"])
        if accepted:
            return "accepted", False, attempt_dir
        left = MAX_SUBMISSIONS - self.submissions
        return (f"Rejected. Problems:\n- " + "\n- ".join(problems)
                + f"\nFix them and call submit_draft again ({left} attempt(s) left)."), True, None

    # ---------------------------------------------------------------- loop

    async def run(self, current_sql, current_yml):
        tools = await self.mcp.list_tools()
        api_tools = [{"name": t.name, "description": t.description or "",
                      "input_schema": t.input_schema}
                     for t in tools.tools if t.name in MCP_TOOLS] + [SUBMIT_TOOL]
        self.log.event("start", tools=[t["name"] for t in api_tools])

        messages = [{"role": "user", "content": (
            f"Update the dbt staging model `{self.model}` for its source table "
            f"`{self.source}`.\n\n"
            f"Current {self.model}.sql:\n```sql\n{current_sql}\n```\n\n"
            f"Current schema yml for {self.model}:\n```yaml\n{current_yml}\n```")}]
        nudged = False

        for _ in range(MAX_TURNS):
            response = self.client.beta.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM,
                tools=api_tools,
                messages=messages,
                thinking={"type": "adaptive", "display": "summarized"},
                output_config={"effort": EFFORT},
                # Cache the growing prefix (system + tools + history), so each turn pays the
                # cached rate for everything the previous turn already sent.
                cache_control={"type": "ephemeral"},
                # On a safety-classifier decline, the API retries on a fallback model in the
                # same call instead of returning a refusal.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            self.log.api_call(response)

            if response.stop_reason == "refusal":
                return self.log.finish("refused", stop_details=str(response.stop_details))
            if response.stop_reason == "max_tokens":
                return self.log.finish("error", error="response hit max_tokens")

            messages.append({"role": "assistant", "content": response.content})
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if not tool_uses:
                if nudged:
                    return self.log.finish("no_draft", error="agent stopped without submitting")
                nudged = True
                messages.append({"role": "user", "content":
                                 "Submit your updated model with submit_draft."})
                continue

            results, accepted_dir = [], None
            for block in tool_uses:
                content, is_error, accepted = await self.run_tool(block)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": content, "is_error": is_error})
                accepted_dir = accepted_dir or accepted
            if accepted_dir:
                return self.log.finish("accepted", draft=str(accepted_dir.relative_to(REPO)))
            if self.submissions >= MAX_SUBMISSIONS:
                return self.log.finish("rejected", error=f"{MAX_SUBMISSIONS} drafts failed the checks")
            messages.append({"role": "user", "content": results})

        return self.log.finish("error", error=f"no accepted draft after {MAX_TURNS} turns")


async def run(model, source, current_sql, current_yml, inputs):
    guardrails.check_model_name(model)
    run_id, run_dir = new_run_dir(model)
    log = RunLog(run_dir / "run_log.json", run_id=run_id, model=model, source=source,
                 llm=MODEL, effort=EFFORT, inputs=inputs)
    client = anthropic.Anthropic(api_key=api_key_from_keychain())

    # The same MCP server Claude Code uses, started as a child process over stdio.
    server = StdioServerParameters(command=str(REPO / ".venv" / "bin" / "python"),
                                   args=["-m", "agent.mcp_server"], cwd=str(REPO))
    try:
        async with stdio_client(server) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                agent = Agent(session, client, log, run_dir, model, source)
                await agent.run(current_sql, current_yml)
    except Exception as e:
        log.finish("error", error=f"{type(e).__name__}: {e}")
        raise
    return log.data, run_dir
