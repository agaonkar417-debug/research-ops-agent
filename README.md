# research-ops-agent

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/agaonkar417-debug/research-ops-agent)

A goal-driven research and operations agent built on Claude (Opus 5.5), with Gemini as a
free-tier alternative. Give it a goal in
plain language, such as "triage the open issues in owner/repo" or "compare 5 CRM tools for a
10-person startup", and it plans, gathers evidence with its tools, and finishes the job.

- **Tools from four sources (14 in all):** GitHub issues (REST), web search and web fetch
  (run by Anthropic), workspace files, and **its own MCP server**, the *research notebook*.
- **Asks before every write.** Labeling or commenting on issues, writing files and saving to
  the notebook all stop for a yes/no. A declined action is never run, and the agent is told
  why so it can change course.
- **Fully traced.** Every model call, tool call (including server-side web searches) and
  approval decision is written to `traces/<run_id>.jsonl` with inputs, outputs, timing,
  token usage and request ids, and can be viewed as a terminal tree or an HTML page.
- **CLI or web.** Approve writes in the terminal, or run the password-protected web UI
  (deployable to Render) and approve them in the browser.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Credentials: sign in to the Claude Console with `ant auth login`, or set an API key
# (in the shell, or in a .env file in the directory you run from; .env is git-ignored).
export ANTHROPIC_API_KEY=sk-ant-...
export GITHUB_TOKEN=ghp_...          # optional for reading public repos; needed for writes

opsagent run "Compare Linear, Jira, Asana, ClickUp and Shortcut for a 10-person startup: pricing, free tier, GitHub integration. Save the comparison as a report."
opsagent run "Triage the open issues in owner/repo: categorize, set severity, label them, flag duplicates" --dry-run
```

Each run prints the final report and the path to its trace and HTML view.

### Free option: Gemini

No Anthropic key? Get a free Gemini API key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
and put it in `.env` as `GEMINI_API_KEY=...`. With no Anthropic key set, the agent uses Gemini
automatically (or pass `--provider gemini`). The default model is `gemini-3.5-flash-lite`,
which was on Gemini's free tier at the time of writing; free-tier limits are per minute and per
day, and the client waits and retries when it hits one. Choose another model with `--model`.

The approval gate, MCP server, tools and tracing work the same with both providers. Two
differences: Anthropic's server-side web search and fetch aren't available with Gemini, so the
agent gets a local `fetch_url` tool instead (no search engine; it fetches URLs it knows or finds),
and Claude-only settings (thinking, effort, refusal fallbacks, prompt caching) are skipped.

### Offline demo (no API key)

```bash
./examples/run_demo.sh
```

This replays a scripted model (`examples/triage_demo.script.json`) through the **real** agent
loop, MCP server, approval gate and tracer, triaging five sample issues in a local fixture
(`examples/demo_issues.json`). The approvals are piped in: the notebook writes, five label
changes, one comment and the report are approved, and the public comment on the security issue
is declined. Then it prints the trace:

```
RUN agent.run (530 ms)
  LLM messages.create #1 (83 ms)  stop=tool_use in=1238 out=185
  TOOL github_list_issues (0 ms)  {"repo": "acme/widgets", "state": "open"}
  ...
  TOOL github_comment (0 ms) [declined]  WRITE {"repo": "acme/widgets", "number": 105, ...}
    ASK approve github_comment (0 ms) [declined]  DECLINED by human: security details should not go on a public issue
  ...
Model calls: 7  Tool calls: 23  Approvals: 17 approved, 1 declined
```

Open `demo-output/traces/<run_id>.html` for the interactive view.

## Web UI

```bash
OPSAGENT_WEB_PASSWORD=choose-one opsagent web          # http://127.0.0.1:8000
```

Sign in on the login page with that password (scripts can send it as HTTP Basic auth instead). Start a run from a goal, then watch its steps
appear live. When the agent wants to write, an approval card shows the tool, the arguments and
the agent's reason, with Approve and Decline (plus a reason that is passed to the agent). A
write nobody answers is declined after 30 minutes. Each run links to its full HTML trace, and
files the agent writes are served under `/files/`.

Safety: the app will not start without `OPSAGENT_WEB_PASSWORD` (set
`OPSAGENT_WEB_INSECURE=1` only for local testing), sessions use an HttpOnly, SameSite=Strict cookie, state-changing requests are accepted only
from the app's own pages (custom header plus same-origin check), and at most
`OPSAGENT_MAX_RUNS` (default 2) runs execute at once. Data lives in `OPSAGENT_DATA_DIR`
(default `./data`).

## Deploy to Render

The repo ships a `Dockerfile` and a Render Blueprint (`render.yaml`).

1. Click **Deploy to Render** at the top of this README (or, in Render, choose **New > Blueprint** and pick this repository).
2. Enter `ANTHROPIC_API_KEY`, or leave it empty and enter a free `GEMINI_API_KEY` instead (plus
   `GITHUB_TOKEN` if the agent should write to GitHub).
   `OPSAGENT_WEB_PASSWORD` is generated for you; read it in the service's **Environment** tab.
3. Open the service URL and sign in with that password.

The Blueprint uses the free plan: the instance sleeps when idle and `/data` (traces, notebook,
reports) is wiped on restart. For lasting traces, switch to a paid plan and uncomment the
`disk` block in `render.yaml`. Any Docker host works the same way: run the image with
`ANTHROPIC_API_KEY`, `OPSAGENT_WEB_PASSWORD` and a volume on `/data`.

## Free hosted version: a Claude artifact

`examples/claude-artifact.html` is the same agent as a single page that runs inside Claude
(published as a private claude.ai artifact). It needs no server and no API key: it uses the
signed-in viewer's own Claude for every model call, their Gmail and Google Drive connectors as
tools, and the artifact's database for the findings notebook and for traces. Writes (notebook
saves, Gmail drafts, saved reports) stop for Approve or Decline in the page; every model call,
tool call and approval is saved as a span and can be reopened from the run history. It has no
web access, so facts from the model's own knowledge are recorded with `source: model knowledge`.

## Approval

| Mode | Flag | Writes |
|---|---|---|
| Web UI | `opsagent web` | Each write shows up as an approval card in the browser. |
| Interactive (default) | | Each write shows the tool, the arguments and the agent's stated reason. Answer `y`, `n` (then an optional reason that is passed to the agent), or `a` to allow every later call of that tool in this run. |
| Dry run | `--dry-run` | Every write is declined; the agent reports what it would have done. |
| Auto | `--yes` | Every write is approved. Use only in a sandbox. |

What counts as a write: built-in tools declare it (`github_add_labels`, `github_comment`,
`write_file`). For MCP tools it comes from the server's annotations: anything not marked
`readOnlyHint: true` is treated as a write, so an unannotated tool from any MCP server is
gated by default. Reads in one turn run in parallel; writes run one at a time, in order.

To use a different approval channel (Slack, a web UI), implement `Approver.decide()` in
`opsagent/approval.py`.

## Tools

| Tool | Source | Write? |
|---|---|---|
| `github_list_issues`, `github_get_issue` | GitHub REST | no |
| `github_add_labels`, `github_comment` | GitHub REST | **yes** |
| `web_search`, `web_fetch` | Anthropic server tools (Claude only) | no |
| `fetch_url` | local, public addresses only (when server web tools are off, e.g. Gemini) | no |
| `read_file`, `list_files` | workspace (`./workspace`) | no |
| `write_file` | workspace (paths cannot escape it) | **yes** |
| `notebook__search_findings`, `notebook__compare_entities`, `notebook__list_projects` | own MCP server | no |
| `notebook__add_finding`, `notebook__delete_finding` | own MCP server | **yes** |

### The research notebook MCP server

`opsagent/mcp_server/notebook_server.py` is a standalone MCP server (stdio, MCP Python SDK
2.x) backed by SQLite. The agent records one fact per finding (`project`, `entity`,
`attribute`, `value`, `source`, `confidence`) and builds comparison tables from those records
with `compare_entities`, so tables come from cited findings instead of from memory. It works
with any MCP client too:

```bash
NOTEBOOK_DB=./notebook.db notebook-mcp       # or: python -m opsagent.mcp_server.notebook_server
```

## Tracing

One JSON Lines file per run. Every line is a span:

| kind | what is recorded |
|---|---|
| `run` | goal, model, effort, tool list, final answer, total token usage |
| `model_call` | request parameters, the messages added since the last call (the full system prompt and tool list on the first call), the full response content (with thinking summaries), stop reason, usage, latency, request id |
| `tool_call` | tool, source, input, output, error, whether it is a write, and whether it was approved. Server-side web searches and fetches get a span too, under the model call that ran them. |
| `approval` | the arguments shown, the agent's stated reason, the decision, who decided, the reason, and how long the human took |

```bash
opsagent traces                 # list runs
opsagent trace <run_id>         # terminal tree + summary (a prefix of the id works)
opsagent trace <run_id> --html  # write the HTML view
```

Spans are appended as they end, so a crashed run keeps everything up to the crash. Long fields
are clipped at 50,000 characters (`OPSAGENT_TRACE_MAX_CHARS`). Traces contain the full tool
inputs and outputs, so treat them as sensitive.

## How it works

`opsagent/agent.py` runs a manual tool loop on the Messages API rather than the SDK's tool
runner, because every call passes through two checkpoints the loop owns: the approval gate and
the tracer. Request settings:

- `claude-opus-5-5` with adaptive thinking (`display: "summarized"`, so reasoning summaries land
  in the trace) and `effort: high` (`--effort` to change it).
- Server-side refusal fallbacks (`fallbacks: "default"`): if a safety classifier declines a
  turn, the API reruns it on a fallback model. Turn off with `--no-fallbacks`.
- Prompt caching across turns (`cache_control` on the request).
- Handles `pause_turn` (resumes server tools), `max_tokens` (never runs a possibly truncated tool
  input) and `refusal` (stops and reports). `--max-turns` caps the loop (default 40).

```
opsagent/
  agent.py            the loop, approval gate, tool execution
  approval.py         CLI / auto / dry-run approvers
  tracing.py          span recorder (JSONL)
  viewer.py           terminal tree and HTML view
  mcp_bridge.py       MCP stdio client -> local tools (annotations decide what is a write)
  mcp_server/notebook_server.py   the research notebook MCP server
  tools/github.py     GitHub issues (plus a fixture backend for demos and tests)
  tools/files.py      workspace file tools
  runner.py           builds tools + MCP + client for one run (shared by CLI and web)
  web.py              web UI: runs, browser approvals, live steps, traces
  gemini_client.py    Gemini backend behind the same interface as the Claude client
  tools/web.py        fetch_url (refuses private and loopback addresses)
  mock_client.py      scripted model for the offline demo and tests
  cli.py              `opsagent` command
```

## Tests

```bash
pytest -q
```

The tests cover the approval gate (a declined write never runs, and reads skip approval), input
validation, workspace path confinement, MCP annotations, and trace contents. `tests/test_web.py`
drives a whole run through the web API, answering every approval card, and checks auth and the
cross-site request guard. `tests/test_wire.py`
runs the agent through the real Anthropic SDK against a local stub server to check the request
on the wire: the beta header, fallbacks, thinking and effort settings, web tools, and replaying
the assistant turn with its thinking block unchanged.

## Configuration

| Env var | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (or use `ant auth login`) |
| `GEMINI_API_KEY` | Gemini API key (free tier available); used when no Anthropic key is set |
| `OPSAGENT_PROVIDER` | `auto` (default), `anthropic` or `gemini` |
| `GITHUB_TOKEN` | GitHub token; needed for writes and private repositories |
| `OPSAGENT_MODEL` | Override the model (default `claude-opus-5-5`, or `gemini-3.5-flash-lite` for Gemini) |
| `OPSAGENT_TRACE_DIR` | Where traces go (default `traces/`) |
| `OPSAGENT_GITHUB_FIXTURE` | Use a local JSON file instead of GitHub (demos and tests) |
| `OPSAGENT_WEB_PASSWORD` | Web UI password (required for `opsagent web`) |
| `OPSAGENT_DATA_DIR` | Web UI data directory (default `./data`, `/data` in Docker) |
| `OPSAGENT_MAX_RUNS` / `OPSAGENT_APPROVAL_TIMEOUT_S` | Web UI concurrency and approval timeout |
| `OPSAGENT_MOCK_SCRIPT` | Web UI with a scripted model (demo mode, no API key) |
