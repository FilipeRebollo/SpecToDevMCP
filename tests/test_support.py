"""Documents, evidence, hooks, signatures, generated files and diagrams."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from conftest import PASSPHRASE, design, discovery

from dsp_spec_driver import approvals, cli, hooks, service
from dsp_spec_driver import models as m
from dsp_spec_driver.agent_files import OLD_PLACEHOLDER, remove_placeholders, sync_tools, write_project_files
from dsp_spec_driver.documents import find_candidates, parse, parse_markdown, register
from dsp_spec_driver.render.diagram import WIDTH, Card, Edge, draw, layout
from dsp_spec_driver.render.documents import render_all
from dsp_spec_driver.signing import key_path, sign
from dsp_spec_driver.state import State
from dsp_spec_driver.store import DriverError, Store, now, redact, same_tool

# --- documents ---

ROWS = [["Field", "Type"], ["Customer", "Char(10)"], ["Net Value", "Decimal(15,2)"]]


def items(path: Path) -> list[tuple[str, str]]:
    return [i for s in parse(path).sections for i in s.items]


def test_markdown_splits_into_small_items() -> None:
    parsed = parse_markdown("# A\nFirst sentence. Second one.\n\n- point\n  goes on\n\n## 1.2 B\n|Field|Type|\n|---|---|\n|X_1|`Date`|\n")
    assert [(s.number, s.title) for s in parsed.sections] == [("", "A"), ("1.2", "B")]
    assert parsed.sections[0].items == [("sentence", "First sentence."), ("sentence", "Second one."), ("bullet", "point goes on")]
    assert parsed.sections[1].items == [("row", "Field: X_1 | Type: Date")]


def test_word_file(tmp_path: Path) -> None:
    import docx

    document = docx.Document()
    document.add_heading("1. Output fields", 1)
    table = document.add_table(rows=3, cols=2)
    for r, row in enumerate(ROWS):
        for c, text in enumerate(row):
            table.cell(r, c).text = text
    document.add_heading("2. Rules", 1)
    document.add_paragraph("Rejected items are excluded.")
    document.save(str(tmp_path / "fsd.docx"))
    assert [s.title for s in parse(tmp_path / "fsd.docx").sections] == ["Output fields", "Rules"]
    assert items(tmp_path / "fsd.docx") == [
        ("row", "Field: Customer | Type: Char(10)"),
        ("row", "Field: Net Value | Type: Decimal(15,2)"),
        ("sentence", "Rejected items are excluded."),
    ]


def test_pdf_file_with_a_table_over_two_pages(tmp_path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

    styles = getSampleStyleSheet()
    rows = [["Field", "Type"]] + [[f"Field {n}", "Char(10)"] for n in range(1, 61)]
    grid = [("GRID", (0, 0), (-1, -1), 0.5, colors.black)]
    for name, repeat in (("a.pdf", 0), ("b.pdf", 1)):
        story = [Paragraph("1. Output fields", styles["Heading1"]), Table(rows, style=grid, repeatRows=repeat),
                 Paragraph("2. Rules", styles["Heading1"]), Paragraph("Rejected items are excluded.", styles["BodyText"])]  # fmt: skip
        SimpleDocTemplate(str(tmp_path / name)).build(story)
        parsed = parse(tmp_path / name)
        assert [s.title for s in parsed.sections] == ["Output fields", "Rules"]
        assert [t for k, t in parsed.sections[0].items if k == "row"] == [f"Field: Field {n} | Type: Char(10)" for n in range(1, 61)]
        assert parsed.sections[1].items == [("sentence", "Rejected items are excluded.")]


def test_unreadable_documents_give_a_clear_message(tmp_path: Path) -> None:
    for name, content in (("a.docx", b"no zip"), ("a.pdf", b"no pdf"), ("a.md", b""), ("a.txt", b"x")):
        (tmp_path / name).write_bytes(content)
        with pytest.raises(DriverError):
            parse(tmp_path / name)


def test_a_new_fsd_version_keeps_ids(store: Store) -> None:
    register(store, "docs/fsd_sales_orders.md", "fsd")
    before = {i.id: i.text for i in store.all(m.Item)}
    path = store.project / "docs" / "fsd_sales_orders.md"
    text = path.read_text(encoding="utf-8")
    text = text.replace("| Order Date |", "| Plant | Char(4) | Delivering plant |\n| Order Date |").replace("- Rejected order", "- Cancelled order")
    path.write_text(text, encoding="utf-8")
    changes: Any = register(store, "docs/fsd_sales_orders.md", "fsd")["changes"]
    assert changes == {"added": ["S02.08"], "changed": ["S03.02"], "removed": []}
    after = {i.id: i.text for i in store.all(m.Item)}
    assert {k for k in before if before[k] != after[k]} == {"S03.02"}


def test_documents_outside_the_project_are_refused(store: Store) -> None:
    with pytest.raises(DriverError, match="inside the project"):
        register(store, "../../etc/passwd", "fsd")


def test_candidates_include_local_skills(project: Path) -> None:
    skill = project / ".github" / "skills" / "naming" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: naming\n---\n# Naming\nUse capitals.", encoding="utf-8")
    assert {c["path"]: c["likely"] for c in find_candidates(project)} == {
        "docs/fsd_sales_orders.md": "fsd", "docs/guidelines_sample.md": "guideline", ".github/skills/naming/SKILL.md": "guideline",
    }  # fmt: skip


# --- evidence ---


def test_evidence_must_contain_the_recorded_names(store: Store) -> None:
    store.set_setting("phase", "discovery")
    store.put(m.Requirement(id="R-1", type="source", statement="s", item_id="S1", quote="q", entity="e", based_on=""))
    good = discovery("VBAK", "R-1")
    invented = {**good, "objects": [{**good["objects"][0], "name": "V_INVENTED"}]}
    with pytest.raises(DriverError, match="V_INVENTED"):
        service._check_names(["V_INVENTED"], good["response_excerpt"])
    assert m.DiscoveryIn(**invented)
    names = ["VBAK", "VBELN", "ERDAT", "KUNNR"]
    assert not store.has_receipt("get_object_definition", names)
    store.add_receipt("mcp__datasphere__get_object_definition", "VBAK", good["response_excerpt"])
    assert store.has_receipt("get_object_definition", names)
    assert not store.has_receipt("get_object_definition", [*names, "V_INVENTED"])
    assert not store.has_receipt("search_objects", names)


def test_receipts_and_evidence_hold_no_secrets_or_response_text(store: Store) -> None:
    store.add_receipt("datasphere-query", 'password: "hunter22"', "Customer Miller 4711")
    content = json.dumps([tuple(r) for r in store.db.execute("SELECT * FROM receipt")])
    assert "Miller" not in content and "hunter22" not in content
    assert redact("Authorization: Bearer abcdefghijklmnop") == "Authorization: [redacted]"
    assert redact("client_secret=abc123xyz&x=1").startswith("[redacted]")
    assert redact("SELECT TOKEN_ID FROM T") == "SELECT TOKEN_ID FROM T"


def test_tool_names_match_across_clients() -> None:
    assert same_tool("mcp__datasphere__read_view", "read_view")
    assert same_tool("datasphere-read_view", "datasphere/read_view")
    assert not same_tool("read_view", "read_table")


# --- hooks ---


def hook(project: Path, event: str, style: str = "copilot", **payload: Any) -> dict[str, Any]:
    return hooks.handle(event, {"cwd": str(project), **payload}, style)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("bash", {"command": "dsp-spec approve"}),
        ("powershell", {"command": "& 'C:\\x\\dsp-spec.exe' approve"}),
        ("bash", {"command": "python -m dsp_spec_driver.cli approve"}),
        ("bash", {"command": "sqlite3 .dsp-spec/state.db 'delete from item'"}),
        ("edit", {"path": "C:\\p\\.dsp-spec\\config.yaml"}),
        ("create", {"path": ".github/hooks/dsp-spec.json"}),
        ("mcp__datasphere__delete_view", {"name": "V"}),
        ("mcp__datasphere__read_view", {"name": "V"}),  # before get_next_action
    ],
)
def test_hooks_deny(project: Path, tool: str, arguments: dict[str, Any]) -> None:
    result = hook(project, "pre-tool", toolName=tool, toolArgs=arguments)
    assert result["permissionDecision"] == "deny" and result["permissionDecisionReason"]
    nested = hook(project, "pre-tool", "claude", tool_name=tool, tool_input=arguments)
    assert nested["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert hook(project, "pre-tool", toolName=tool, toolArgs=json.dumps(arguments))["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("bash", {"command": "git status"}),
        ("edit", {"path": ".dsp-spec/rules.yaml"}),
        ("view", {"path": ".dsp-spec/config.yaml"}),
        ("mcp__dsp-spec-driver__request_approval", {"subject": "design"}),
        ("mcp__datasphere__read_view", {"name": "V_CREATED_ORDERS"}),
    ],
)
def test_hooks_allow(project: Path, store: Store, tool: str, arguments: dict[str, Any]) -> None:
    store.set_setting("last_next_action", now())
    assert hook(project, "pre-tool", toolName=tool, toolArgs=arguments) == {}


def test_a_new_session_must_ask_for_the_next_action_again(project: Path, store: Store) -> None:
    store.set_setting("last_next_action", "2020-01-01T00:00:00+00:00")
    assert "phase 'intake'" in hook(project, "session-start")["additionalContext"]
    assert hook(project, "pre-tool", toolName="datasphere-read_view", toolArgs={})["permissionDecision"] == "deny"


def test_post_tool_hook_writes_a_receipt(project: Path, store: Store) -> None:
    response = {"resultType": "success", "textResultForLlm": '{"name":"VBAK","columns":["VBELN"]}'}
    hook(project, "post-tool", toolName="datasphere-get_object_definition", toolArgs={"name": "VBAK"}, toolResult=response)
    hook(project, "post-tool", toolName="bash", toolArgs={}, toolResult=response)
    assert store.has_receipt("get_object_definition", ["VBAK", "VBELN"])
    assert store.db.execute("SELECT COUNT(*) FROM receipt").fetchone()[0] == 1


def test_a_broken_hook_call_never_blocks(tmp_path: Path) -> None:
    code = "from dsp_spec_driver.cli import main; main()"
    done = subprocess.run([sys.executable, "-c", code, "hook", "pre-tool"], input=b"not json", capture_output=True, cwd=tmp_path, check=True)
    assert json.loads(done.stdout) == {}


# --- approvals and state ---


def test_only_the_passphrase_can_sign(store: Store) -> None:
    approval = m.Approval(id="design:", subject="design", target="", content_hash=State(store).subject_hash("design", ""),
                          channel="signed", approver="agent", approved_at=now())  # fmt: skip
    store.put(approval)
    assert State(store).approval("design") is None  # no signature
    store.put(approval.model_copy(update={"channel": "in_chat"}))
    assert State(store).approval("design") is None  # wrong channel
    signed = sign(store, approval, PASSPHRASE)
    store.put(signed)
    assert State(store).approval("design")
    store.put(signed.model_copy(update={"approver": "someone else"}))
    assert State(store).approval("design") is None  # changed after signing
    assert PASSPHRASE.encode() not in key_path(store.setting("project_id")).read_bytes()


def test_approve_needs_a_terminal(project: Path) -> None:
    code = "from dsp_spec_driver.cli import main; main()"
    done = subprocess.run([sys.executable, "-c", code, "approve"], input=b"y\n\nsecret\n", capture_output=True, cwd=project)
    assert done.returncode == 1 and b"person at a terminal" in done.stderr


def test_event_log_is_append_only_and_detects_changes(store: Store) -> None:
    assert store.log_is_intact()
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute("DELETE FROM event")
    store.db.execute("DROP TRIGGER event_no_update")
    store.db.execute("UPDATE event SET subject='x' WHERE seq=1")
    assert not store.log_is_intact()


def test_a_question_is_answered_by_the_user_only(store: Store, at_terminal: Any) -> None:
    service.save_question(store, m.QuestionIn(text="Which date?", options=["Order date", "Delivery date"]))
    approvals.request(store, State(store), "question", "Q-001", "")
    at_terminal("2")
    cli.approve()
    assert State(store).questions["Q-001"].answer == "Delivery date"


# --- generated files ---


def test_agent_files_extend_existing_ones(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("My notes\n", encoding="utf-8")
    (tmp_path / ".mcp.json").write_text('{"mcpServers":{"datasphere":{"command":"mine"}}}', encoding="utf-8")
    write_project_files(tmp_path, "datasphere")
    write_project_files(tmp_path, "datasphere")  # running twice changes nothing
    servers = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["datasphere"] == {"command": "mine"} and servers["dsp-spec-driver"]["command"] == "dsp-spec"
    notes = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert notes.startswith("My notes") and notes.count("get_next_action") == 1
    assert len(json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]) == 1


def test_a_global_datasphere_server_is_left_alone(project: Path) -> None:
    for path, key in ((project / ".mcp.json", "mcpServers"), (project / ".vscode" / "mcp.json", "servers")):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert list(data[key]) == ["dsp-spec-driver"]
        data[key]["datasphere"] = {"command": OLD_PLACEHOLDER}  # as an earlier version wrote it
        data[key]["other"] = {"command": "mine"}
        path.write_text(json.dumps(data), encoding="utf-8")
    assert len(remove_placeholders(project)) == 2 and remove_placeholders(project) == []
    assert list(json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]) == ["dsp-spec-driver", "other"]
    assert len(sync_tools(project, "datasphere", ["search"])) == 1  # only the agent file; no entry is created
    assert "datasphere" not in (project / ".mcp.json").read_text(encoding="utf-8")


def test_documents_are_escaped(store: Store) -> None:
    register(store, "docs/fsd_sales_orders.md", "fsd")
    obj = {**design(), "grain": "<script>alert(1)</script> | x", "business_name": 'A "quoted" & <b>'}
    store.put(m.DesignObject(**obj))
    render_all(State(store))
    out = store.project / "docs" / "dsp"
    for name in ("solution_diagram.html", "build_guide.html"):
        page = (out / name).read_text(encoding="utf-8")
        assert "<script" not in page and not re.search(r"(src|href)=", page)
    assert "<script" not in (out / "solution_design.md").read_text(encoding="utf-8")


def twenty() -> tuple[list[Card], list[Edge]]:
    cards = [Card(f"SRC_{n}", f"SRC_{n}", "local table", "source", 0, [("Space", "S"), ("Keys", "ID")]) for n in range(7)]
    edges = []
    for n in range(13):
        level = 1 if n < 6 else 2 if n < 10 else 3 if n < 12 else 4
        below = [c.id for c in cards if c.column < level][-(n % 3 + 2) :] + (["SRC_0"] if level > 2 else [])
        below = list(dict.fromkeys(below))
        cards.append(Card(f"V_{n}", f"HL_F_A_LONG_OBJECT_NAME_{n}", "new graphical view, fact", "new", level, [("Grain", "One row per document"), ("Keys", "A, B")], [f"left join N:1: {b}" for b in below]))
        edges += [Edge(b, f"V_{n}", i) for i, b in enumerate(below)]
    return cards, edges


def test_a_diagram_with_twenty_objects_has_no_overlaps() -> None:
    cards, edges = twenty()
    assert len(cards) == 20
    _, _, lanes = layout(cards, edges)
    for i, a in enumerate(cards):
        for b in cards[i + 1 :]:
            assert a.x + WIDTH <= b.x or b.x + WIDTH <= a.x or a.y + a.height <= b.y or b.y + b.height <= a.y, (a.id, b.id)
        for points in lanes.values():
            for x, y in points:
                assert not (x == a.x and a.y <= y <= a.y + a.height), "a line runs behind a card"
    ElementTree.parse(io.StringIO(draw(cards, edges, {0: "Sources"}, "Test")))
