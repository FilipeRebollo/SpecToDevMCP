"""Play the sample project from FSD to delivery, with this script as both agent and user.

    python examples/replay.py            writes examples/sales_orders

It uses the real MCP server. Object definitions are invented, because no Datasphere tenant is involved.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from conftest import TABLES, Person, connect, design, to_design  # noqa: E402

from dsp_spec_driver import cli, hooks  # noqa: E402

OUT = ROOT / "examples" / "sales_orders"


def show(title: str, value: object) -> None:
    print(f"\n--- {title}\n{value if isinstance(value, str) else json.dumps(value, indent=2)}")


async def play(project: Path) -> None:
    typed: list[str] = []
    cli._need_terminal = lambda: None  # type: ignore[assignment]
    getpass.getpass = lambda *_: "sample passphrase"  # type: ignore[assignment]
    getpass.getuser = lambda: "sample.user"
    __builtins__.input = lambda *_: typed.pop(0) if typed else ""  # type: ignore[union-attr]
    cli.init(project, "Sales Orders", "datasphere", "design,waiver")
    person = Person()
    for table, columns in TABLES.items():  # what the hook would see when the agent reads the definitions
        call = {"cwd": str(project), "toolName": "datasphere-get_object_definition", "toolArgs": {"name": table}, "toolResult": [table, columns]}
        hooks.handle("post-tool", call, "copilot")
    async with connect(person) as s:
        await to_design(s, person, project)
        obj = design()

        label = json.loads(json.dumps(obj))
        label["nodes"][-1]["columns"].append({"column": "NAME1", "rename_to": "CUSTOMER_NAME"})
        label["columns"].append({"name": "CUSTOMER_NAME", "business_name": "Customer Name", "type": "NVARCHAR(35)", "role": "attribute"})
        show("The agent adds a customer name that the FSD does not ask for", await s.call("save_design_object", object=label))
        show("The agent saves the correct design", await s.call("save_design_object", object=obj))
        show("The agent asks for approval", await s.call("request_approval", subject="design"))
        typed[:] = ["y", "Checked with controlling"]
        cli.approve()
        await s.call("advance_phase")
        show("Node sheet", (await s.call("get_items", kind="node_sheet", ids=[obj["name"]]))[obj["name"]])

        columns = [{"name": c["name"], "type": c["type"], "key": c["role"] == "key"} for c in obj["columns"]]
        definition = [obj["name"], columns, list(TABLES)]
        await s.call("record_build", build={
            "object": obj["name"], "tool": "get_object_definition", "query": obj["name"], "executed_at": "2026-12-29T12:00:00Z",
            "columns": columns, "sources": list(TABLES), "response_excerpt": json.dumps(definition),
        })  # fmt: skip
        await s.call("advance_phase")
        for ids, steps, value in (
            (["R-001", "R-002", "R-009", "R-010", "R-012"], "Count the items in the view and the items without a rejection reason in VBAP.", "120"),
            (["R-003", "R-004", "R-005", "R-011", "R-013"], "Count items whose date, customer or country differs from VBAK and KNA1.", "0"),
            (["R-006", "R-007", "R-008"], "Compare total quantity and total net value with KWMENG and KWMENG * NETPR in VBAP.", "difference 0.00"),
        ):
            query = f"SELECT ... FROM {obj['name']} -- shortened in this sample"
            result = {"tool": "query", "query": query, "executed_at": "2026-12-29T13:00:00Z", "response_excerpt": value, "status": "pass", "actual": value}
            await s.call("save_tests", tests=[{"requirement_ids": ids, "object": obj["name"], "kind": "rule", "steps": steps, "expected": value, "result": result}])
        await s.call("request_approval", subject="waiver", id="R-014", reason="The daily load is scheduled and monitored by operations.")
        typed[:] = ["y", ""]
        cli.approve()
        await s.call("advance_phase")
        await s.call("render_docs")
        show("Final status", await s.call("get_status"))
        show("Release", await s.call("advance_phase"))


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        project = Path(folder) / "sales_orders"
        (project / "docs").mkdir(parents=True)
        for name in ("fsd_sales_orders.md", "guidelines_sample.md"):
            shutil.copy(ROOT / "samples" / name, project / "docs")
        os.environ.update(DSP_SPEC_KEY_DIR=str(Path(folder) / "keys"), DSP_SPEC_PROJECT=str(project))
        asyncio.run(play(project))
        shutil.rmtree(OUT, ignore_errors=True)
        shutil.copytree(project, OUT, ignore=shutil.ignore_patterns("state.db*"))


if __name__ == "__main__":
    main()
