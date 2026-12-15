# Drift agent: MCP server

`agent/mcp_server/` is an MCP server (official Python SDK, `mcp` 2.x) that gives an AI the
tools it needs to investigate schema drift and test a dbt fix. Nothing more.

| Tool | What it does | Snowflake identity |
|---|---|---|
| `list_sources` | dbt sources and staging models, from the parsed manifest | none (`dbt parse` only) |
| `describe_table` | columns and types; for RAW tables, JSON keys per batch date and where they changed | `AGENT_READER` |
| `sample_rows` | at most 20 rows, long values truncated | `AGENT_READER` |
| `run_dbt` | `dbt build --select +<model>` into `AGENT_DEV`; pass/fail plus error messages | `AGENT_DBT` |

## Setup

1. Key pair: `~/.snowflake/registry_pulse_agent_rsa_key.p8` (same steps as the loader's key).
2. Snowsight, as admin, **Run All**: `infra/snowflake/06_agent_roles.sql` with the public key pasted in.
3. `~/.snowflake/connections.toml`: add `[registry_pulse_agent]` (see `connections.toml.example`).
4. `~/.dbt/profiles.yml`: add an `agent` output (user `REGISTRY_PULSE_AGENT_SVC`,
   role `REGISTRY_PULSE_AGENT_DBT`, schema `AGENT_DEV`).
5. Claude Code reads `.mcp.json` at the repo root. Start `claude` in the repo and approve
   `registry-pulse` when asked, or check with `claude mcp list`.

```bash
.venv/bin/python -m pytest agent -q          # guard-rail tests, no Snowflake needed
.venv/bin/python -m agent.mcp_server         # what Claude Code runs (stdio)
```

## Safety design

An AI chooses the arguments, and text it read in the data could steer it (prompt
injection). So every guard assumes the caller may be hostile, and the important ones do not
depend on this Python code being right.

1. **Least-privilege identities, enforced by Snowflake.** A separate service user, not the
   pipeline's. `AGENT_READER` has `USAGE` + `SELECT` on RAW, STAGING, MARTS and nothing else.
   `AGENT_DBT` adds ownership of `AGENT_DEV` only. The user has
   `DEFAULT_SECONDARY_ROLES = ()` and the server runs `USE SECONDARY ROLES NONE`, so a
   reader session cannot borrow the dbt role's write access. Statements time out after 120s.
   *Rejected:* reusing `REGISTRY_PULSE_SVC` with `USE ROLE`. Its other role owns RAW, so one
   bug or one `USE ROLE` would give the agent write access to production data.
2. **No tool takes SQL.** Each tool runs a fixed query shape. A "run any SELECT" tool would be
   more flexible, but even read-only SQL can scan huge tables, read other schemas the
   role can see, or call functions. With fixed tools, every query the agent can cause is
   known in advance.
3. **Allow list, and the SQL uses the list's value, never the input.** `resolve_table` first
   requires a plain identifier (no quotes, spaces, `;` or `--`), then looks it up. The SQL
   is built from the constant it returns. Values in `information_schema` lookups are bind
   parameters. The list is hard-coded, not read from the dbt project. *Rejected:* deriving
   it from dbt sources/models, because the agent edits the dbt project and could grant
   itself access.
4. **Row limit in three places:** `row_limit` caps at 20, the SQL says `LIMIT 20`, and the
   fetch is `fetchmany(20)`. Cells over 500 characters are truncated. This limits
   cost, context size, and how much data can leave the warehouse in one call.
5. **`run_dbt` can only build into `AGENT_DEV`.** It always uses `--target agent`. The caller
   supplies only a model name, checked against `[a-z_][a-z0-9_]*` and the project's models,
   so no dbt selector syntax (`tag:`, `+`, `,`), flags or other targets. The command is an
   argument list, never a shell string. Before building, the server checks the parsed
   manifest: every model must resolve to `AGENT_DEV`
   (`generate_schema_name` sends all models there on the agent target). After building, it
   checks `run_results.json` again. The grant is the last guard: the agent edits the dbt
   project, so it could change the macro, but `AGENT_DBT` cannot write anywhere else.
6. **Quiet logs.** The Snowflake connector logs at INFO, including the AWS access key id
   it finds. The server sets those loggers to WARNING, because Claude Code keeps server
   stderr in its logs.

`+model` builds the model's parents into the sandbox too, so the build needs nothing from
production. `--indirect-selection cautious` skips tests that also need models outside the
selection (a relationships test to a dimension that was not built). *Rejected:*
`--defer --state` against production artifacts: less to build, but more moving parts, and
the sandbox would read STAGING objects the agent did not build.

## Verified 2026-12-13

- Grants: READER has only USAGE/SELECT; DBT has READER + OWNERSHIP of AGENT_DEV; session
  secondary roles empty.
- `describe_table RAW.RAW_EVENTS`: `unit_price` and `channel` appear in batch 2026-11-21
  (day 20). `price` was last seen in 2026-11-22, where a late v1 event arrived in a v2 file.
- `sample_rows stg_events n=50`: 20 rows, `note: capped at 20 rows`.
- `run_dbt stg_events` and `run_dbt fct_registry_events`: pass, objects only in AGENT_DEV;
  STAGING and MARTS untouched. A broken column returns the Snowflake error text.
- Refused: `raw_events; drop table x`, `information_schema.tables`, `+stg_events`.

# Model writer (day 8)

`agent/writer/` is the agent itself. It is a Python script that calls Claude and
uses the MCP server above for its tools. Given a source table and a staging model, it writes
an updated model `.sql` and schema `.yml` that handle new or changed source fields.

```bash
.venv/bin/python -m agent.writer --model stg_events --source RAW.RAW_EVENTS            # current model
.venv/bin/python -m agent.writer --model stg_events --source RAW.RAW_EVENTS \
  --sql agent/evals/stg_events_price_only/stg_events.sql \
  --yml agent/evals/stg_events_price_only/stg_events.yml                                # the eval
```

The API key comes from the macOS keychain (`security find-generic-password -s anthropic-api-key -w`),
never from the repo, an env file or the environment. The eval and its results are in
`agent/evals/stg_events_price_only/README.md`.

## How a run works

1. The script starts `agent.mcp_server` as a child process (stdio) and offers Claude
   `describe_table` and `sample_rows` from it, plus one local tool, `submit_draft`.
2. Claude investigates the source and calls `submit_draft(sql, schema_yml, change_summary)`.
3. The harness writes the draft to `agent/drafts/<run_id>/attempt_N/` and checks it. If a check
   fails, the reasons go back to Claude as the tool result. It gets at most 3 drafts and 12 API calls.
4. Everything is logged to `agent/drafts/<run_id>/run_log.json`: each tool call with its input and
   full result, each draft with the checks it passed or failed, and each API call with its token
   usage, cost, and a summary of Claude's reasoning.

## Guardrails on the draft

| Check | How | Why |
|---|---|---|
| Writes only to the draft folder | The harness picks fixed filenames; `draft_file` refuses any path outside `agent/drafts/<run_id>/`. Claude never supplies a path. | The real model only changes through a reviewed PR. |
| Passes `dbt compile` | Compiles on a temp copy of the dbt project with the draft swapped in (`--target agent`). | dbt can only compile a model that is inside a project. Writing into `dbt/models`, even briefly, breaks the rule above if the run crashes. |
| Reads only the source table | `sqlglot` parses the compiled SQL and lists its tables. | — |
| Every column exists | `sqlglot`'s `qualify` traces each column through the CTEs back to `describe_table`'s columns. | — |
| Every JSON key exists | Each `payload:key` must be a key `describe_table` saw. Any other use of `payload` (`get()`, `parse_json`, the whole VARIANT) is refused, so the check fails closed. | **The important one.** In Snowflake, `payload:unit_pirce` returns NULL on every row and raises no error. It compiles, builds and passes tests. |
| yml matches SQL | Every column the yml documents or tests is in the SQL's output. | A test on a missing column only fails at `dbt build`. |
| Sees only its source | `describe_table`/`sample_rows` calls are refused unless they name the source table. | STAGING already holds the answer, which would make the eval meaningless. |

## Design choices (and what was rejected)

- **Claude API with a hand-written tool loop.** *Rejected:* the SDK's tool runner, which
  is less code but runs each tool call for you. The harness needs to act between calls: refuse
  a table, check a draft, stop on acceptance, log everything. *Rejected:* Managed Agents
  (Anthropic hosts the loop and sandbox). The MCP server is local stdio and uses local
  Snowflake keys, so a hosted agent would need the server exposed over the network.
- **The checks run in the harness, and the model can't skip them.** Validation is part of
  `submit_draft`, not a tool Claude may or may not call. *Rejected:* giving Claude `run_dbt`
  to test its own work. `run_dbt` builds the project's real model, not the draft (day 9).
- **Errors go back to Claude, with a retry cap.** A rejected draft becomes an `is_error` tool
  result, the way a reviewer's comment would. *Rejected:* failing the run on the first error,
  which wastes the context Claude already built.
- **Model `claude-opus-5-5`, effort `high`.** This is the current Opus. Effort is set explicitly
  because Opus 5.5 defaults to `medium`. *Considered:* `claude-sonnet-5-5` at half the price.
  It's worth trying once there are more evals to measure it against, but at about $0.10 a run
  the saving doesn't justify the risk yet.
- **Prompt caching** on the growing conversation (top-level `cache_control`), so each call
  pays the cached rate ($0.20/M instead of $4/M) for what the previous call already sent.
- **Server-side refusal fallback** (`fallbacks: "default"`). If a safety classifier declines
  the request, the API retries on a fallback model in the same call. The log records which
  model answered, and flags the cost as incomplete if that model has no price in `runlog.py`.

## Cost

Measured over 3 eval runs: 3 API calls, about 6–10k tokens written to the cache, 7–12k cache reads
and 2.7–3k output tokens (thinking included): **$0.09–$0.11 per run, about 30 s.**
Output tokens are half to two thirds of the cost; cache writes are most of the rest. A run that needs a second draft adds roughly one
more call, about $0.05.
