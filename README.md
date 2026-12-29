# dsp-spec-driver

An MCP server that drives GitHub Copilot or Claude Code through SAP Datasphere development, from the functional specification (FSD) to tested and documented delivery.

It keeps the project state on disk, gives the agent one task at a time, and checks each result in code. The agent cannot skip an FSD field, add a column nobody asked for, or approve its own work.

It is a standalone application. It never connects to Datasphere. The agent reads Datasphere through your existing Datasphere MCP server, and this one says what to read and checks what comes back.

## Quick start

You need Python 3.11 or later, VS Code with Copilot (or Claude Code), and your Datasphere MCP server.

**1. Install** from this folder:

```
pipx install .
```

`uv tool install .` works too. The command `dsp-spec` must be on your PATH, because the editor starts it.

**2. Create a project** in the folder where you develop:

```
cd my-data-product
dsp-spec init --name "Sales Orders" --datasphere-server datasphere
```

Choose a passphrase. You need it to approve the design and test waivers. Do not store it in the project or give it to the agent.

**3. Name your Datasphere tools.** Your Datasphere MCP server stays installed where it is, for example globally in VS Code. This project needs no entry for it, no login and no credentials.
- Use the name that VS Code shows for the server in `--datasphere-server`. You can change it later in `.dsp-spec/config.yaml`.
- In `.dsp-spec/config.yaml`, enter the names of its tools for search, definition, lineage and data. Then run `dsp-spec sync`, so that Copilot sees only these tools.

**4. Add your documents** to the folder: the FSD and your naming, architecture and best-practice guidelines. Word, PDF and Markdown work. Local skills in `.github/skills` or `.claude/skills` are found too.

**5. Start.** Open the folder in VS Code, choose the `dsp-spec` agent and write:

> Start with get_next_action.

When the agent asks for a signed approval, open **your own terminal** in the project folder and run `dsp-spec approve`.

## What happens in each phase

| Phase | The agent | You |
|---|---|---|
| Intake | Registers the FSD and guidelines | Put the files in the folder |
| Requirements | Turns every FSD item into requirements, or skips it with a reason | Answer questions, approve in chat |
| Discovery | Searches Datasphere for objects to reuse | |
| Design | Drafts `rules.yaml` from your guidelines, then designs the views | Approve the rules in chat, sign the design |
| Build | Shows the node sheet of each view, then compares the deployed view with the design | Build and deploy the views |
| Test | Tests each requirement and records the evidence | Sign any waivers |
| Release | Writes the final documents | Go through the transport checklist |

If the FSD changes, register it again. Only what the change affects is reopened.

## Status report

```
dsp-spec report
```

This writes `docs/dsp/status_report.html`, one page for a status meeting. It works offline, and you can print it to PDF. No agent is involved, so it costs no tokens. `render_docs` writes it too. See a [sample in the middle of a project](examples/status_report.html) (download it and open it in a browser).

| Part | What it answers |
|---|---|
| Progress and health | How much is done, and does anything need action? |
| Phases | Where are we, and since when? |
| Since the last report | What changed? Choose the comparison with `--since 2026-12-15` |
| Stages and progress over time | How many requirements are captured, designed, built and verified? Did the scope grow? |
| Pending points | What is open, who has to act, and for how long has it been open? |
| Sections and views | Which parts of the specification and which objects are finished? |
| Quality and rework | What was right the first time, what was reopened, what was accepted without a test? |
| Requirements | The full list with its status, with search and filter |

Progress uses fixed credits per requirement: 10% when captured, 40% when designed, 75% when built and 100% when verified. FSD items that nobody has read yet count as 0%. The report prints these rules and the rules for health. It does not judge the schedule, because the project has no target date.

The report quotes your specification. Check who may see it before you share it.

## Building a view from its node sheet

Each graphical view gets a flow drawing and three tables: the nodes in build order, the output settings, and the output fields. This is part of a real node sheet from the example:

| Step | Node | Type | Input | Rules | Fields out |
|---|---|---|---|---|---|
| 2 | Not_Rejected | Filter | Items | Expression: ABGRU IS NULL OR ABGRU = '' | Same as input |
| 4 | Join_Header | Join | Left: Not_Rejected. Right: Header | INNER JOIN. Not_Rejected.VBELN = Header.VBELN. Cardinality: MANY TO ONE. Leave out the duplicate right-side columns: VBELN | VBELN, POSNR, KWMENG, NETPR, ABGRU, ERDAT, KUNNR |
| 7 | Net_Value | Calculated Columns | Join_Customer | NET_VALUE [DECIMAL(15,2)] = KWMENG * NETPR | Same as input, plus NET_VALUE |

You find them in `docs/dsp/build_guide.html` and `docs/dsp/build_guide.md`. The agent links to them instead of repeating them, which would cost tokens twice. Ask for a node sheet if you want it in the chat.

## Saving tokens

| What costs tokens | What this server does |
|---|---|
| Large responses from Datasphere | A hook gives Copilot a short version with every column name; types, keys and labels stay too. The full definition is stored and can be read at any time |
| Copying definitions into evidence | Copilot sends only the object name. The server fills in the columns, which also avoids typing errors |
| Reading the same object again | The hook points to the stored copy. Repeating the call reads it again |
| `SELECT *` queries | Refused, with a hint to name columns or to aggregate |
| Definitions of tools you do not use | `dsp-spec sync` offers only the Datasphere tools named in `config.yaml` |
| Skills that load again and again | The server sends the rules a task needs. `dsp-spec sync --quiet-skills` stops registered guideline skills from loading by themselves. Add skill names to quiet others |
| Writing one requirement per table row | Copilot names the columns once and the server creates the requirements, with exact quotes. Up to 100 rows per call |
| Asking for the next task after each batch of FSD items | The reply to `save_requirements` already contains the next batch |
| Correcting a design | Only the correction is sent, not the whole object |
| Long chats | The agent suggests a new chat after each phase and when a chat gets long |

Estimates for one table definition in the standard export format:

| Columns | Response before | Response now | Copilot's record before | Record now |
|---|---|---|---|---|
| 20 | 690 tokens | 210 | 460 tokens | 20 |
| 60 | 1,940 | 610 | 1,300 | 20 |
| 200 | 6,320 | 580 | 4,240 | 20 |

Objects with more than 150 columns show full details only for keys and for columns that match the FSD; the others are listed by name. Get the rest with `get_items`, kind `definition`.

**Measure it.** `dsp-spec usage` shows, per tool, the original size, what Copilot read, and the size of your skills. The credits per chat are shown in VS Code itself, in the context window control.

**What you can do**
- Start a new chat for each phase. Nothing is lost, because the state is on disk.
- Keep the same model, reasoning effort and tool list during a chat. A change makes the cache useless.
- Use a strong model for requirements and design, and a cheaper one for discovery, build checks and tests.
- Switch off other MCP servers in this workspace.
- If a short response ever leaves out something you need, set `compact_responses: false` in `config.yaml`.

## Worked example

The folder [examples/sales_orders](examples/sales_orders) holds a complete run with a sample FSD of seven fields. Run it yourself with `python examples/replay.py` (needs the development install below).

1. The [sample FSD](samples/fsd_sales_orders.md) is split into 18 items. They become 14 requirements, and 4 items are skipped with a reason.
2. The agent adds a customer name to the view. The FSD asks for the customer number only, so the server refuses:

   ```json
   {
     "rule": "backward.unmapped_column",
     "item": "HL_F_SALES_ORDER_ITEMS.CUSTOMER_NAME",
     "reason": "Column 'CUSTOMER_NAME' is exposed, but no FSD field or approved decision asks for it.",
     "next_action": "Remove it, or map it to the requirement that asks for it. If you think it is needed, save a question."
   }
   ```
3. The corrected design passes. `advance_phase` still refuses until the user signs it with `dsp-spec approve`.
4. The view is built from its [node sheet](examples/sales_orders/docs/dsp/build_guide.md) and compared with the design.
5. Three tests cover 13 requirements. The daily refresh is waived with a signature.
6. The final documents are written:
   - [requirements and traceability](examples/sales_orders/docs/dsp/requirements.md)
   - [solution design](examples/sales_orders/docs/dsp/solution_design.md) and [diagram](examples/sales_orders/docs/dsp/solution_diagram.html)
   - [test report](examples/sales_orders/docs/dsp/test_report.md) and [technical documentation](examples/sales_orders/docs/dsp/technical_documentation.md)

## Sample content

These files are invented. Replace them with your own; they are not customer rules.

| File | Replace with |
|---|---|
| `samples/fsd_sales_orders.md` | Your FSD |
| `samples/guidelines_sample.md` | Your naming convention and architecture guidelines |
| Object definitions in `tests/conftest.py` | Nothing: real definitions come from your Datasphere server |

## What it can and cannot enforce

- **It proves that everything is traced, not that the meaning is right.** A column can be mapped to a plausible but wrong requirement. Read the skipped items and the warnings before you approve.
- **An FSD item counts as covered once one requirement quotes it.** If a single sentence names three fields, check that all three became requirements. Tables with one field per row avoid this.
- **An approval in chat does not prove that a person gave it.** For example, a hook in Claude Code can answer forms. A signed approval needs your passphrase. To sign more approvals, use `dsp-spec init --require-signed requirements,rules,design,decision,waiver`.
- **Hooks can be switched off** in the editor, and a hook that takes too long lets the call through. Evidence that no hook has seen is marked "claimed" and shown as a warning.
- **An agent with a terminal could edit the state file.** It cannot forge a signature. The event log shows simple changes, but not a complete rewrite. Prefer the `dsp-spec` agent, which has no terminal.
- **PDF files have no real structure.** Headings and tables are recognized from their layout. Compare the section list with the original. Scanned PDFs do not work.
- **Window functions are rejected by project policy.** SAP allows them in Calculated Columns. An approved decision can permit one for a single column.
- **Shorter responses depend on hooks.** GitHub documents that a hook can replace a tool result, but does not say so for MCP tools in particular. If Copilot ignores it, the other savings still work. `dsp-spec usage` shows what the hook returned, so compare it with the tool result in the chat.
- **Not covered:** SQL views, replication flows, data flows, transformation flows and task chains.

More detail is in [docs/architecture.md](docs/architecture.md), and the sources are in [docs/research.md](docs/research.md).

## Problems

| Problem | Solution |
|---|---|
| Copilot does not see the Datasphere tools | Check that the global server is running and that its name matches `datasphere.server`. In Copilot sessions, global servers are read from `~/.copilot/mcp-config.json`. VS Code can pass on servers from its own `mcp.json`, but not those that use `${input:...}` |
| "No dsp-spec project found" | The editor started the server in another folder. In the MCP configuration, set the arguments to `["serve", "--project", "<full path>"]` |
| Datasphere calls are refused | The agent must call `get_next_action` first in each session |
| Reading the FSD takes long | Almost all of that time is the model writing. Start a new chat if the current one is long: nothing is lost. Unclear items wait for your answer at the end and do not hold up the others |
| Everything is marked "claimed" | Hooks are not running. Check that the folder is trusted and that `datasphere.server` in `config.yaml` matches the name in the MCP configuration |
| Lost passphrase or key | Approvals can no longer be signed. Back up the key file that `init` names |
| Work on another computer | `state.db` is not in Git. Copy it together with the key file |

## Development

```
pip install -e ".[dev]"
pytest
mypy
ruff check src
```
