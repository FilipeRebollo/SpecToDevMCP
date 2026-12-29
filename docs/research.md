# Research

Date: 2026-12-29. Every section ends with what it changes in our design.

**How far to trust each source.** Sources marked **[read]** were opened, or read in the source repository. Sources marked **[summary]** were only seen through search results or an extract, so confirm them before relying on details. SAP help pages were read from SAP's own Markdown repository, [SAP-docs/sap-datasphere](https://github.com/SAP-docs/sap-datasphere) at commit `97aadea` (2026-12-02), because the help portal needs a browser to render.

## Findings that change the brief

1. **Window functions are supported in graphical views**, but only in a Calculated Columns node. The brief lists them as something to flag. We can still reject them, but as your policy, not as an SAP limit. See section 3.
2. **An in-chat approval (elicitation) is not proof that a human approved.** Claude Code can answer these forms automatically through a hook. See section 4.
3. **VS Code has moved to a new Copilot harness.** The previous "Local" harness is deprecated. In Copilot sessions, MCP prompts are not available and MCP resources are readable only by MCP Apps. Everything the agent needs must be a tool. See sections 4 and 5.
4. **Prompt files are legacy** in VS Code. Skills and custom agents replace them. See section 5.

---

## 1. Spec-driven development tools

| Tool | What it is | Adopt | Too heavy or missing for us |
|---|---|---|---|
| GitHub Spec Kit | CLI plus command templates: constitution, specify, plan, tasks, implement, converge | A fixed set of project rules; a separate clarification step; a repeated check until spec and result match | The coverage check (`analyze`) is a prompt the model follows, not code. Artifacts are Markdown for software projects. |
| OpenSpec | Change-based specs with a CLI validator | Working in changes rather than rewriting the spec; validating structure in real code | The validator checks document structure (requirement has a scenario, has SHALL/MUST), not coverage of an external FSD |
| Kiro | AWS product with requirements, design and tasks files | The three-stage flow; checking requirements for gaps and ambiguity before design | Tied to Kiro's own surfaces; it does not run inside Copilot |
| BMAD | Several agent roles and staged tickets | Scaling the process to the size of the work | Many roles and artifacts. This adds context, which is the problem we are trying to reduce. |
| Tessl | Specs with linked tests, plus a registry | Linking every requirement to its test and detecting drift | Software-library focus; claims come mainly from the vendor |
| GSD | Context-engineering workflow for coding agents | Small, fresh context per task | Prompt-driven; the project has moved between repositories |

I found no tool that checks an external functional specification against Datasphere objects in code. Building a small dedicated server is justified; adopting one of these as a base is not.

**Common criticism.** Thoughtworks warns about heavy up-front specification and about specs drifting from the implementation. We respond by making reopening a phase cheap and automatic, and by detecting drift with content hashes.

Sources:
- [Spec Kit repository](https://github.com/github/spec-kit) [read: README and `templates/commands/analyze.md`]
- [OpenSpec repository](https://github.com/Fission-AI/OpenSpec) [read: README and `src/core/validation`]
- [Kiro specs](https://kiro.dev/docs/specs/) [read]
- [BMAD repository](https://github.com/bmad-code-org/BMAD-METHOD) [read: README]
- [Tessl framework and registry](https://tessl.io/blog/tessl-launches-spec-driven-framework-and-registry/) [summary]
- [GSD core](https://github.com/open-gsd/gsd-core) [summary]
- [Thoughtworks on spec-driven development](https://www.thoughtworks.com/en-us/insights/blog/agile-engineering-practices/spec-driven-development-unpacking-2025-new-engineering-practices) [summary]

## 2. Datasphere modeling practices

**Layers.** SAP's course describes four: inbound (1:1 with the source), harmonization (rename, align, technical filters), propagation (joins, unions, aggregation, master data associations) and reporting (analytic models). These are guidance, not a technical requirement, so layers come from your rules file. SAP doesn't require an object in every layer.

**Semantic usage and keys**
- A fact needs at least one measure. Keys are optional.
- A dimension needs at least one key.
- A text entity needs identifier and language attributes.
- An association must map every key column of the target dimension or text entity.
- Analytic models use facts or other analytic models as their source.

**Labels.** Text belongs in a text entity linked by association, not in a joined column. An added label is therefore a design choice that needs a source in the FSD, whichever way it is built.

**Persistence**
- A view that reads from a view protected by a data access control cannot be persisted.
- A view with more than one input parameter, or with a parameter that has no default value, cannot be persisted.
- Structural changes on redeployment can remove persisted data.
- SAP recommends using View Analyzer figures to decide what to persist. Persistence should not be a default.

**Data access controls**
- SAP recommends avoiding several controls on one view.
- There is a real trade-off. Securing early filters rows sooner but blocks persistence downstream. Securing later allows persistence but moves more rows.
- Row-level security **can be circumvented inside the view's own space**. It is enforced when the view is shared to another space or consumed outside it.

**Transport**
- SAP describes separate development, test and production tenants.
- Each package holds objects from one space, and an object can belong to only one package.
- All dependencies must resolve, and all deployable objects must be deployed, before export.
- Local tables carry structure only by default.
- Object definitions are limited to 25 MB.

**Naming.** Technical names of views can contain only letters, digits and underscores, and cannot be changed after the first save. SAP's community article on naming conventions returned an error, so I could not confirm its prefixes. No SAP prefix will be presented as an SAP rule.

Sources:
- [Outlining layers in SAP Datasphere](https://learning.sap.com/courses/exploring-sap-datasphere-1/outlining-layers-in-sap-datasphere_a527da49-b140-427d-a759-e03f6ab3a93b) [read]
- [Set key columns](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/Modeling-Data-in-the-Data-Builder/set-key-columns-to-uniquely-identify-records-d9ef2c9.md) [read]
- [Create a fact](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/Modeling-Data-in-the-Data-Builder/create-a-fact-to-contain-measurable-data-30089bd.md) [read]
- [Create a text entity](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/Modeling-Data-in-the-Data-Builder/create-a-text-entity-for-attribute-translation-b25726d.md) [read]
- [Create an association](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/Modeling-Data-in-the-Data-Builder/create-an-association-to-define-a-semantic-relationship-between-entities-66c6998.md) [read]
- [Creating an analytic model](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/Modeling-Data-in-the-Data-Builder/creating-an-analytic-model-e5fbe9e.md) [read]
- [Persist data in a view](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/persist-data-in-a-graphical-or-sql-view-9bd12cf.md) [read]
- [Persisted views and data access control](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Integrating-data-and-managing-spaces/Data-Integration-Monitor/persisted-views-and-data-access-control-7a4a983.md) [read]
- [Saving and deploying objects](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/saving-and-deploying-objects-7c0b560.md) [read]
- [Securing data with data access controls](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Integrating-data-and-managing-spaces/Data-Access-Control/securing-data-with-data-access-controls-a032e51.md) [read]
- [Transporting content between tenants](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Integrating-data-and-managing-spaces/Transporting-Content-Between-Tenants/transporting-content-between-tenants-df12666.md) [read]
- [Creating packages to export](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Integrating-data-and-managing-spaces/Transporting-Content-Between-Tenants/creating-packages-to-export-24aba84.md) [read]
- [Rules for technical names](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Administering/Creating-Spaces-and-Allocating-Storage/rules-for-technical-names-982f9a3.md) [read]
- [SAP community: naming convention in action](https://community.sap.com/t5/technology-blogs-by-sap/sap-datasphere-naming-convention-in-action/ba-p/13567336) and [best practices recommendations](https://community.sap.com/t5/data-and-analytics-learning-group-blog-posts/best-practices-recommendations-for-sap-datasphere/ba-p/14386336) [could not open: HTTP 403]

## 3. Graphical view capabilities and limits

| Element | Documented behavior | Rule in our validator |
|---|---|---|
| Node types | Source, join, union, filter, projection, calculated columns, aggregation, output | Only these types exist in the design schema |
| How many | One filter, projection, calculated columns and aggregation node **per source or join**, in any order | Fail on a second node of the same type in that position |
| Join types | Inner (default), left, right, full, cross | Fail on anything else; cross needs an approved decision |
| Join condition | Built by mapping columns between the two sides | Only equality pairs. *Inference:* the page shows no other operator |
| Cardinality | Nine options, such as `MANY TO ONE` and `MANY TO EXACT ONE` | Must be declared; `EXACT ONE` needs evidence |
| Union | `UNION ALL` by default. SAP says the union should come last, because adding an object after it causes technical issues | Fail if a join or union follows a union in the same view; suggest a stacked view |
| Aggregation | `SUM`, `COUNT`, `MIN`, `MAX`, plus `HAVING`. Aggregated columns must be numeric | Fail on `AVG` and others; suggest sum and count, or the analytic model |
| `COUNT` | Documented as the number of **distinct** values | Warn whenever it is used, and require a test |
| Window functions | Allowed **only in Calculated Columns**, not in filter or aggregation nodes | Always fail in filter and aggregation. In calculated columns, reject by project policy |
| `REPLACE_REGEXPR`, `SUBSTRING_REGEXPR` | SQL views only | Fail |
| Other functions | A published list of supported functions | Fail on any function not on the list |
| CTE, nested `SELECT`, SQLScript | No node exists for them. SAP directs SQLScript users to the SQL view editor | Fail; suggest stacked views or a question to you |
| Input parameters | Usable in filter, calculated columns and aggregation. Each one must be used | Fail on unused parameters |

**Not fully documented:** I found no explicit SAP statement that a subquery is rejected inside a filter expression. We reject it because the brief asks for it.

Sources:
- [Creating a graphical view](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/creating-a-graphical-view-27efb47.md) [read]
- [Create a join](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/create-a-join-in-a-graphical-view-947d6d8.md) [read]
- [Create a union](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/create-a-union-in-a-graphical-view-5c3d354.md) [read]
- [Aggregate data](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/aggregate-data-in-a-graphical-view-7733250.md) [read]
- [Calculated columns](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/create-a-calculated-column-in-a-graphical-view-3897f48.md) [read]
- [Filter data](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/filter-data-in-a-graphical-view-6f6fa18.md) [read]
- [Input parameters](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/create-an-input-parameter-in-a-graphical-view-53fa99a.md) [read]
- [SQL functions reference](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/sql-functions-reference-6d624a1.md) [read; contains the window function note]
- [SQL reference](https://github.com/SAP-docs/sap-datasphere/blob/main/docs/Acquiring-Preparing-Modeling-Data/sql-reference-6a37cc5.md) [read]

## 4. MCP specification, Python SDK and client support

**Specification.** The current revision is 2026-07-28.
- Sessions and the initial handshake are gone. State must live on the server, with explicit IDs. This matches our design.
- The server no longer sends requests to the client. To ask the user something, it returns an "input required" result and the client retries the call with the answer. Approval calls must therefore be safe to repeat.
- Roots, sampling and logging are deprecated. We use none of them.
- Form elicitation **must not** be used to ask for passwords or other secrets.

**Python SDK.** Version 2.4.1 needs Python 3.11 or later. `FastMCP` is now `MCPServer`. A resolver (`Resolve` and `Elicit`) handles user questions on both old and new protocol versions. If the client has no elicitation support, the call fails with an error, so the server must check support first and offer another route. I installed 2.4.1 on Python 3.12 (Linux) and confirmed that these classes exist. Behavior in each client is still untested.

| Feature | VS Code, Copilot sessions | Claude Code |
|---|---|---|
| Tools | Yes | Yes. Definitions load on demand by default |
| Resources | Only MCP Apps can read them | Yes |
| Prompts | Not exposed | Yes, as commands |
| Form elicitation | Yes, during an active turn. Canceled in Autopilot | Yes. A hook can answer it automatically |
| Server instructions | Not documented on the page I read | Yes, cut at 4,096 characters |
| Output size | No limit found | Warning at 10,000 tokens; saved to a file above 25,000 |

**Design effect:** tools only; core rules placed in agent files instead of relying on server instructions; tool responses kept far below 10,000 tokens.

Sources:
- [MCP 2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog) [read]
- [MCP elicitation](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation) [read]
- [Python SDK: what's new in v2](https://py.sdk.modelcontextprotocol.io/v2/whats-new/) [read]
- [Python SDK: elicitation](https://py.sdk.modelcontextprotocol.io/handlers/elicitation/) and [multi-round-trip requests](https://py.sdk.modelcontextprotocol.io/handlers/multi-round-trip/) [read]
- [mcp on PyPI](https://pypi.org/project/mcp/) [read]
- [VS Code MCP developer guide](https://code.visualstudio.com/api/extension-guides/ai/mcp) [read]
- [Claude Code MCP](https://code.claude.com/docs/en/mcp) [read]
- [Claude Code hooks](https://code.claude.com/docs/en/hooks) [read in part; automatic elicitation answers from a search summary and the MCP page]

## 5. Copilot customization

| Mechanism | Location | Use here |
|---|---|---|
| Always-on instructions | `.github/copilot-instructions.md` | Yes: the four core rules |
| Custom agent | `.github/agents/*.agent.md` | Yes: limits tools to reading and the two MCP servers, with no terminal |
| Skills | `.github/skills/` (Copilot), `.claude/skills/` (Claude) | No: the server already returns the steps for each task |
| Prompt files | `.github/prompts/` | No: legacy |
| Hooks | `.github/hooks/*.json`; Copilot also reads `.claude/settings.json` | Not by default. A hook that times out lets the action through |
| MCP configuration | `.mcp.json` at the workspace root | Yes: Copilot and Claude Code both read this file |
| Older MCP configuration | `.vscode/mcp.json` | Only for the deprecated Local harness |

**Limits to know about**
- In Copilot, the workspace `.mcp.json` rejects `${...}` variables. Datasphere credentials must come from your server's own environment, never from this file.
- With "Allow all" or Autopilot, terminal commands can run without your confirmation. Terminal command rules are best effort.
- MCP tools are listed in a custom agent as `<server name>/*`.

Sources:
- [Customization overview](https://code.visualstudio.com/docs/agent-customization/overview) [read]
- [Custom agents](https://code.visualstudio.com/docs/agent-customization/custom-agents) and [file reference](https://code.visualstudio.com/docs/agents/reference/custom-agent-file-reference) [read]
- [Agent skills reference](https://code.visualstudio.com/docs/agents/reference/agent-skills-reference) [read]
- [Hooks in VS Code](https://code.visualstudio.com/docs/agent-customization/hooks) and [GitHub hooks reference](https://docs.github.com/en/copilot/reference/hooks-configuration) [read]
- [MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) [read]
- [Approvals and permissions](https://code.visualstudio.com/docs/agents/run/approvals) [read]

## 6. Using fewer tokens without losing quality

| Practice | Who recommends it | Here |
|---|---|---|
| Offer only the tools a task needs | VS Code, GitHub | `dsp-spec sync` |
| Return small, relevant results and say when something is left out | Anthropic | Hook that shortens responses |
| Do not pass intermediate results through the model twice | Anthropic (code execution with MCP) | Stored definitions; the agent sends names only |
| Load details when they are needed, by reference | Anthropic | `get_items`, one task at a time |
| Keep notes outside the chat and start a new one between phases | GitHub, Anthropic | State on disk; hint after each phase |
| Keep the start of the prompt stable, so that caching works | VS Code, GitHub | Fixed tool list and instructions |
| Measure, change one thing, compare | VS Code | `dsp-spec usage` |

**Considered and left out**
- *Subagents.* Useful for long investigations, but VS Code notes that they add overhead for small tasks. With short responses, discovery is a small task.
- *Running code instead of calling tools.* Large savings, but it needs a sandbox, and the agent here should have no terminal.
- *Summaries written by a model.* They cost tokens and can lose facts. All shortening here is done by fixed rules.

**Not confirmed:** GitHub documents `modifiedResult` for hooks without saying whether it applies to MCP tools in VS Code. Claude Code documents the replacement for MCP tools explicitly.

Sources:
- [VS Code: optimize AI credit usage](https://code.visualstudio.com/docs/agents/guides/optimize-usage) [read]
- [VS Code: improving token efficiency in GitHub Copilot](https://code.visualstudio.com/blogs/2026/06/17/improving-token-efficiency-in-github-copilot) [read]
- [GitHub: optimize AI usage](https://docs.github.com/en/copilot/tutorials/optimize-ai-usage) [read]
- [Anthropic: effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) [read]
- [Anthropic: writing tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents) [read]
- [Anthropic: code execution with MCP](https://www.anthropic.com/engineering/code-execution-with-mcp) [read]

## Status report

Which measures the report uses, and where the idea comes from. Most sources on status reports are guides by tool vendors, not standards.

| Choice | Reason | Source |
|---|---|---|
| Credit only for completed stages | Objective, measurable milestones are better than an opinion about work in progress | [CMS, Earned value measures](https://www.cms.gov/Research-Statistics-Data-and-Systems/CMS-Information-Technology/EarnedValueManagement/Downloads/EV_Measures.pdf), [Oracle, weighted milestones](https://docs.oracle.com/cd/G18296_01/client_help/en_US/using_weighted_milestones_in_the_wbs.htm) |
| Fixed, printed criteria for health | Ratings stay comparable and are not a matter of taste | [Rebel's Guide to PM](https://rebelsguidetopm.com/?p=40432), [Tempo](https://www.tempo.io/blog/rag-status) |
| Burn-up instead of burn-down | A separate line for scope makes added requirements visible | [Atlassian](https://wac-cdn-a.atlassian.com/agile/project-management/burn-up-chart), [Aha!](https://www.aha.io/blog/introducing-the-burnup-chart-to-track-the-impact-of-scope-creep) |
| Coverage from traceability | Requirements with a test divided by all requirements. The report is stricter: the test must have passed | [Modern Requirements](https://www.modernrequirements.com/blogs/requirements-coverage-analysis/) |

The credits of 10, 40, 75 and 100% are a choice of this project, not a standard.
