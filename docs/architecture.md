# Architecture: dsp-spec-driver

Status: **approved on 2026-12-29 with changes** (see section 12). Evidence for the choices below is in [research.md](research.md).

## 1. Summary

A local MCP server holds the project state in SQLite and decides what happens next. The agent asks for one task, does it, and records the result. The server checks every result in code and refuses to move to the next phase when a check fails.

Four mechanisms do most of the work:

1. **The server splits the FSD, not the agent.** Every table row, bullet and sentence becomes a numbered item. Each item must lead to a requirement or be dismissed with a reason. A forgotten field therefore stays visible as an open item.
2. **Quotes are checked.** A requirement must quote its FSD item word for word. An invented requirement has nothing to quote.
3. **Only an FSD field or an approved decision can justify an output column.** An extra label column is rejected when the agent tries to save it.
4. **Approvals are tied to content.** An approval stores a hash of what you approved. If that content changes, the approval stops counting and the phase reopens.

## 2. Components

```mermaid
flowchart LR
  H[You] -->|chat| A[Copilot or Claude Code]
  A -->|tools| S[dsp-spec-driver]
  A -->|read tools| D[Your Datasphere MCP server]
  S -->|state| DB[(SQLite)]
  S -->|render| M[Markdown and HTML docs]
  A -->|hooks report every call| S
  H -->|approve command + passphrase| S
  H -->|builds views in the editor| DS[SAP Datasphere]
  D --> DS
```

```text
src/dsp_spec_driver/
  server.py        MCP tools and the approval form
  service.py       what each tool does
  cli.py           init, approve, serve, hook
  models.py        typed models shared by tools and storage
  store.py         SQLite, transactions, event log, receipts
  state.py         snapshot of the project, content hashes, valid approvals
  documents.py     splits Markdown, Word or PDF files into sections and items
  workflow.py      phases, gates, next action
  approvals.py     requests and grants of approval
  signing.py       passphrase-protected signatures
  hooks.py         keeps the agent on track, records and shortens Datasphere calls
  capture.py       reads definitions from responses and writes them compactly
  usage.py         token report
  analysis.py      follows columns, keys and repeated values through the nodes
  sqlexpr.py       tokenizer for filter and calculation expressions
  rules.py         loads the naming and architecture YAML
  config.py        names of the Datasphere tools
  agent_files.py   files for Copilot and Claude Code
  validators/      one file per validator
  metrics.py       figures of the status report
  render/          status report, node sheets, documents, Mermaid, HTML/SVG diagrams
```

**Dependencies:** `mcp` (2.x, includes `pydantic`), `pyyaml`, `cryptography` (already installed by `mcp`) and `pdfplumber` (tables in PDF files). Python 3.11 or later. Word files are read with the standard library.

**Files in your project**

| Path | In Git? | Content |
|---|---|---|
| `.dsp-spec/state.db` | No | The state |
| `.dsp-spec/config.yaml` | Yes | Names of your Datasphere MCP server and its tools. No credentials |
| `.dsp-spec/rules.yaml` | Yes | Naming and architecture rules |
| `docs/dsp/` | Yes | Generated documents, never edited by hand |

One folder holds one data product.

## 3. Data model

Each main entity has its own SQLite table and is stored as a validated JSON document. Nodes, columns, joins and mappings are stored inside their design object, because they are always read and saved together.

| Table | Main content |
|---|---|
| `project` | Name, current phase, which approvals must be signed, public key |
| `document` | FSD or guideline: file name, hash, import date |
| `section` | Number, title, order |
| `item` | ID such as `S03.07`, text, hash, kind (row, bullet, sentence), status: open, covered, or not applicable with a reason |
| `requirement` | ID, type, priority, status, FSD item, exact quote, field name, data type. Types: field, rule, filter, grain, source, security, non-functional |
| `question` | Text, blocking or not, options, answer, who answered and how |
| `decision` | Context, options, choice, reason, author, affected requirements, approval |
| `discovery` | Search evidence (tool, query, time, trimmed response, captured or claimed) and the objects found: space, name, type, columns, keys, verdict and reason |
| `design_object` | Name, type, layer, space, semantic usage, grain, keys, justification, persistence, access control, parameters |
| `build` | Object, definition found, differences from the design |
| `test` | Requirement, type, steps, expected result, latest result |
| `capture` | One object definition seen by a hook: columns, keys, labels, sources, and the full definition. Never query results |
| `draft` | Last rejected version of a design object, so that only corrections are sent |
| `usage` | Per tool call: characters sent, returned and read. No content |
| `receipt` | One Datasphere call seen by a hook: tool, time, and hashes of the names in the response. No response text |
| `approval` | Subject, content hash, channel, approver, time, signature |
| `event` | Append-only log; each entry includes the hash of the previous one |

**What is never stored:** credentials, or rows of business data. Evidence accepts object metadata, counts and single test totals. Longer responses are trimmed, and text that looks like a token or password is redacted.

## 4. State machine

```mermaid
stateDiagram-v2
  [*] --> Intake
  Intake --> Requirements: all sections registered
  Requirements --> Discovery: all items covered, no blocking questions, approval
  Discovery --> Design: search evidence for every source and entity
  Design --> Build: validators pass, approval
  Build --> Test: every object matches the design
  Test --> Release: every requirement passes or is waived
  Release --> [*]: full coverage, nothing open
  Release --> Requirements: FSD or approved item changed
```

- **Moving forward** happens only through `advance_phase`, which runs the checks itself. It never trusts an earlier `validate` result.
- **Moving back** is automatic. Before each response the server compares hashes. The current phase becomes the earliest one whose gate is no longer valid.
- **Stale marking.** Every link stores the hash of what it was based on: FSD item → requirement → design element → build record → test. When an item changes, only what depends on it becomes stale. Finished work is kept.
- **A new FSD version** is matched by content first, so inserting one table row doesn't disturb the others.

## 5. Tools

Fifteen tools. All inputs are strict: unknown fields are rejected. Every response is short and lists IDs instead of full text.

| Tool | Input | Output |
|---|---|---|
| `get_next_action` | none | Phase, one task, relevant requirements and rules, Datasphere tool to call, definition of done |
| `get_status` | none | Counts per phase, coverage, open questions, stale items |
| `get_items` | kind, up to 20 IDs | Full text of those items only. Kind `node_sheet` returns the build table of one view |
| `register_document` | path in the project folder, FSD or guideline | Sections and item counts; on a new version, what changed |
| `save_requirements` | requirements, field tables, dismissed items | Saved IDs, rejected entries, open items left, the next batch of items |
| `save_question` | text, options, blocking, affected items | Question ID |
| `save_decision` | context, options, choice, reason, requirements | Decision ID, status "proposed" |
| `record_discovery` | requirement, object names, verdicts. Full evidence only when hooks are off | Evidence ID, capture status |
| `save_design_object` | one full object, or only the changes to one | Saved, or a list of failures |
| `record_build` | object name. The definition only when hooks are off | Match, or differences |
| `save_tests` | test cases, results with evidence | Saved IDs, requirements still untested |
| `validate` | optional scope | Failures and warnings |
| `request_approval` | subject (gate, decision, waiver, question, rules), IDs | Approved, declined, or the command you should run |
| `advance_phase` | none | New phase, or the list of blockers |
| `render_docs` | none | Paths of the written files, including the status report |

Every failure has the same shape:

```json
{
  "rule": "backward.unmapped_column",
  "severity": "error",
  "item": "V_SALES_ORDERS.CUSTOMER_NAME",
  "reason": "Exposed column has no FSD field or approved decision behind it.",
  "next_action": "Remove the column, or save a question asking whether it is wanted."
}
```

`request_approval` also collects your answers to open questions. Your answer goes straight from the form to the server, so the agent cannot rephrase it.

## 6. Validators

| Validator | Errors | Warnings |
|---|---|---|
| Forward coverage | FSD item still open; requirement with no design element or no test | |
| Backward coverage | Exposed column not tied to a *field* requirement or approved decision; filter, calculation, association or parameter with no source; technical column that is exposed | |
| Graphical view | Everything marked "fail" in research section 3 | `COUNT` used |
| Grain | Missing grain or keys; declared cardinality that contradicts the known keys; measure repeated by a join; measure aggregated above the required grain | Keys taken from unverified evidence |
| Naming and architecture | Name, layer or space breaks a rule in `rules.yaml` | Guidelines that can't be checked by code are listed for your review |
| Reuse | New object with no search evidence, or a rejected candidate with no reason | |
| Simplicity | New object with no justification | Pass-through view, repeated logic, a layer that adds nothing |
| Platform | Persisted view that reads from a protected view; persisted view with several parameters or no default | |

"Platform" is one small addition to your seven. It covers persistence rules found in the research.

**Expressions** are checked with a small tokenizer, not a full SQL parser. It finds column names, functions and forbidden keywords. Anything it doesn't recognize is an error, never a pass.

**Rules file.** The agent drafts `rules.yaml` from your skills. The server checks its structure, and you approve it. A change to the file reopens the design gate.

## 7. Working with your Datasphere server

`get_next_action` names the Datasphere tool to call, the query to use and what to record. The names come from `config.yaml`.

**Standalone.** `dsp-spec-driver` never connects to Datasphere and needs no login or credentials. Your Datasphere MCP server can be installed globally in the editor; the project only knows its name. Copilot makes the calls; this application tells it which to make and checks what comes back.

**Checking evidence.** A hook runs after every Datasphere tool call and leaves a receipt. The receipt is written by VS Code or Claude Code, not by the agent.

| Status | Meaning |
|---|---|
| Captured | A receipt exists for that tool, and it contains every object and column name the agent recorded |
| Claimed | No matching receipt. Accepted, but shown as a warning in the approval document |
| Rejected | A recorded name does not appear in the response the agent supplied |

**Keeping Copilot on the process.** Instructions, a custom agent and hooks work together:
- When a session starts, a hook tells the agent the current phase and to call `get_next_action`.
- A Datasphere call is blocked until `get_next_action` has been called in that session.
- Datasphere tools that look like writes are blocked.
- Attempts to run the approve command or edit the state files are blocked.

**Using fewer tokens.** The same hook makes responses shorter before Copilot reads them. Three rules protect quality:
- A definition is stored in full before it is shortened, and the agent can always read the original.
- Tables are rewritten without losing values, and rows that are left out are announced.
- Errors and anything the hook does not understand are passed on unchanged.

Because the definition is stored, the agent records an object by name only. That saves its most expensive tokens, the ones it writes, and removes copying errors. The README lists all measures and measured sizes.

## 8. Approvals

| Channel | How it works | Strength |
|---|---|---|
| In chat | A form appears in Copilot or Claude Code. The agent does not see it as a tool it can fill in | Stops an over-eager agent. Not proof of a human |
| Signed | You run `dsp-spec approve` in your own terminal and type a passphrase | Strong: a signature can't be produced without the passphrase |

`dsp-spec init` creates a signing key protected by your passphrase. The private key is encrypted and stored in your user profile, outside the project. The server only needs the public key to check a signature.

The passphrase is never requested in chat, because the MCP specification forbids it. If the form is unsupported, declined or canceled, nothing is approved and the server returns the command to run.

**Default:** the design gate and test waivers must be signed. Other approvals happen in chat where available, and are signed otherwise. The choice is made when the project is created and is stored with the state.

## 9. Enforcement limits

What an agent with terminal and file access could still do:

| Bypass | Protection | What remains |
|---|---|---|
| Run the approve command | Passphrase | None, if you never share it or store it in the project |
| Add a hook that accepts forms automatically | Design and waivers must be signed; the channel is shown in the documents | Possible for in-chat approvals |
| Edit `state.db` directly | Chained event log; signatures cover the content and the log | Signed approvals can't be forged. Other records could be changed by rebuilding the log |
| Replace the public key or change the server code | Key fingerprint printed in the documents and versioned in Git | Visible in Git, not blocked |
| Ignore the server | Hooks block Datasphere calls until the process is followed; custom agent without terminal access; you build the views yourself | Hooks can be turned off in the editor, and a hook that times out lets the call through |
| Link a column to the wrong requirement | One field requirement justifies one column per object; names and types are compared | A plausible wrong link needs your review |
| Dismiss FSD items with weak reasons | All dismissals are listed in the approval document | Needs your review |
| Invent evidence or a test result | Names must appear in the supplied response, and hooks leave receipts | Evidence without a receipt is marked "claimed" and needs your review |

**The server can prove that everything is traced. It cannot prove that the meaning is right.** That stays with your two main approvals, so the approval documents show the risky points first: dismissed items, decisions, claimed evidence and warnings.

## 10. Generated documents

**Node sheets.** For every graphical view, the build guide has a flow drawing and a table with one row per node: order, node name, type, inputs, rules (joins, filters, formulas, aggregations) and output fields. A second table lists the exposed fields with type, role and FSD reference. It comes as Markdown and HTML, and in chat on request.

All documents are written to `docs/dsp/` from the state: requirements and traceability, solution design, decisions and questions, build guide, test report, technical documentation, and the diagram as HTML and Mermaid.

The HTML diagram is one file with no external scripts. Objects are cards in columns by layer. Each card shows its type, whether it is new or reused, its grain and its keys. Lines carry the join type and cardinality. A test with 20 objects checks that no cards overlap.

## 11. Main trade-offs

| Choice | Why | Cost |
|---|---|---|
| Server splits the FSD into items | Catches forgotten fields without relying on the agent | More items to dismiss in FSDs with a lot of prose; dismissing several at once is allowed |
| Failures at save time as well as at the gate | The agent corrects itself early | Stricter tools, more rejected calls |
| SQLite outside Git | Reliable and simple | One person works on a project at a time; the database needs a backup |
| Linear phases | Clear for the agent and for you | Discovery sometimes changes requirements; automatic reopening makes this cheap |
| Tokenizer instead of a SQL parser | No dependency, and it follows SAP's function list | The function list needs an update when SAP adds functions |
| No MCP resources or prompts | Copilot sessions don't offer them to the agent | None for our use |
| Analytic models included as a design object | FSDs usually end in a consumable model | Covers measures, dimensions and variables only |

**Not covered:** replication flows, data flows, transformation flows, task chains and SQL views. If an FSD needs one, the server raises a question.

## 12. Decisions made

| # | Question | Your answer |
|---|---|---|
| 1 | Reject window functions? | Yes, unless an approved decision allows a specific column |
| 2 | Which approvals need the passphrase? | Design and test waivers |
| 3 | Connect to the Datasphere server? | No. Standalone application that drives Copilot to use that server |
| 4 | FSD formats | PDF, Word and Markdown |
| 5 | Document language | English |
| 6 | Added by you | Node sheets for building graphical views; all documents come from the project folder or local skills; the agent must be kept on the process |

**Inputs still missing:** your Datasphere tool list, the customer skills, a sample FSD, and your target OS and Python version. Marked samples are used instead.

## 13. Build order after approval

1. State, FSD import, `get_next_action`, `get_status`
2. Requirements, questions, decisions, approvals
3. Discovery, hooks and receipts
4. Design objects and validators
5. Build check and tests
6. Documents and diagram
7. Agent files, README, worked example, end-to-end test

The first slice also tests the approval form against a real MCP client, because that is the least certain part of the design.
