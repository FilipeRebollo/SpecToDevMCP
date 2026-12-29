"""Split Markdown, Word and PDF documents into sections and small, traceable items.

The splitting is done here, not by the agent, so that nothing in the FSD can be silently skipped.
Document text is data. It is never interpreted as an instruction.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

from . import models as m
from .store import STATE_DIR, DriverError, Store, now

SUFFIXES = {".md", ".markdown", ".docx", ".pdf"}
MAX_BYTES = 50_000_000
ItemKind = Literal["row", "bullet", "sentence"]


@dataclass
class ParsedSection:
    title: str
    number: str = ""
    items: list[tuple[ItemKind, str]] = field(default_factory=list)


@dataclass
class Parsed:
    sections: list[ParsedSection] = field(default_factory=lambda: [ParsedSection("Preamble")])
    notes: list[str] = field(default_factory=list)

    def heading(self, text: str) -> None:
        text = normalize(text)
        match = re.match(r"^(\d+(?:\.\d+)*)\.?\s+(.*)$", text)
        self.sections.append(ParsedSection(match[2], match[1]) if match else ParsedSection(text))

    def add(self, kind: ItemKind, text: str) -> None:
        if text := normalize(text):
            self.sections[-1].items.append((kind, text))

    def paragraph(self, text: str) -> None:
        for sentence in split_sentences(text):
            self.add("sentence", sentence)

    def table(self, rows: list[list[str]]) -> None:
        rows = [[normalize(c) for c in r] for r in rows]
        rows = [r for r in rows if any(r)]
        if not rows:
            return
        header, body = rows[0], rows[1:]
        if not body:
            self.add("row", " | ".join(c for c in header if c))
            return
        for row in body:
            # The header is repeated in every row, so a table without a header loses nothing.
            cells = [f"{h}: {c}" if h else c for h, c in zip(header, row, strict=False) if c]
            cells += [c for c in row[len(header) :] if c]
            self.add("row", " | ".join(cells))

    def result(self) -> Parsed:
        if not self.sections[0].items:
            self.sections = self.sections[1:]
        if not any(s.items for s in self.sections):
            raise DriverError("No text found in the document. A scanned PDF must be converted to text first.")
        return self


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ").replace("\u00ad", "")).strip()


def split_sentences(text: str) -> list[str]:
    text = normalize(text)
    return [s for s in re.split(r"(?<=[.!?;])\s+(?=[A-ZÀ-Ý0-9\"'(])", text) if s]


# --- Markdown ---


def _cells(line: str) -> list[str]:
    parts = re.split(r"(?<!\\)\|", line.strip().strip("|"))
    return [_plain(p.replace("\\|", "|")) for p in parts]


def _plain(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\*\*|`|(?<!\w)__(?=\w)|(?<=\w)__(?!\w)", "", text)


def parse_markdown(text: str) -> Parsed:
    out = Parsed()
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.DOTALL)  # skill front matter
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    lines, i, para = text.splitlines(), 0, list[str]()

    def flush() -> None:
        if para:
            out.paragraph(_plain(" ".join(para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        if heading := re.match(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*$", line):
            flush()
            out.heading(_plain(heading[1]))
        elif "|" in line and i + 1 < len(lines) and re.match(r"^\s*\|?[\s:|-]*-[\s:|-]*$", lines[i + 1]):
            flush()
            rows = [_cells(line)]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            out.table(rows)
            continue
        elif bullet := re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$", line):
            flush()
            parts = [bullet[1]]
            while i + 1 < len(lines) and re.match(r"^\s{2,}(?![-*+]\s|\d+[.)]\s)\S", lines[i + 1]):
                i += 1
                parts.append(lines[i].strip())
            out.add("bullet", _plain(" ".join(parts)))
        elif not line.strip() or re.match(r"^\s*(```|~~~|---+$|\*\*\*+$)", line):
            flush()
        else:
            para.append(line.strip().lstrip("> "))
        i += 1
    flush()
    return out.result()


# --- Word ---

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    if name not in archive.namelist():
        return None
    if archive.getinfo(name).file_size > MAX_BYTES:
        raise DriverError("The Word file is too large.")
    data = archive.read(name)
    if b"<!DOCTYPE" in data[:2000]:
        raise DriverError("The Word file has an unexpected structure and was not read.")
    return ElementTree.fromstring(data)


def _docx_text(element: ElementTree.Element) -> str:
    parts = []
    for node in element.iter():
        if node.tag == _W + "t":
            parts.append(node.text or "")
        elif node.tag in (_W + "tab", _W + "br"):
            parts.append(" ")
    return "".join(parts)


def parse_docx(path: Path) -> Parsed:
    try:
        with zipfile.ZipFile(path) as archive:
            document = _read_xml(archive, "word/document.xml")
            styles = _read_xml(archive, "word/styles.xml")
    except (zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise DriverError(f"Not a readable Word file: {path.name}") from error
    body = document.find(_W + "body") if document is not None else None
    if body is None:
        raise DriverError(f"Not a readable Word file: {path.name}")

    headings: set[str] = set()
    for style in styles.iter(_W + "style") if styles is not None else []:
        name = style.find(_W + "name")
        label = (name.get(_W + "val", "") if name is not None else "").lower()
        if style.find(f"{_W}pPr/{_W}outlineLvl") is not None or label.startswith("heading"):
            headings.add(style.get(_W + "styleId", ""))

    out = Parsed()

    def walk(parent: ElementTree.Element) -> None:
        for block in parent:
            if block.tag == _W + "tbl":
                out.table([[_docx_text(c) for c in r.iter(_W + "tc")] for r in block.iter(_W + "tr")])
            elif block.tag == _W + "sdt":
                content = block.find(_W + "sdtContent")
                if content is not None:
                    walk(content)
            elif block.tag == _W + "p":
                text = _docx_text(block)
                style = block.find(f"{_W}pPr/{_W}pStyle")
                if style is not None and style.get(_W + "val") in headings and normalize(text):
                    out.heading(text)
                elif block.find(f"{_W}pPr/{_W}numPr") is not None:
                    out.add("bullet", text)
                else:
                    out.paragraph(text)

    walk(body)
    return out.result()


# --- PDF ---


def parse_pdf(path: Path) -> Parsed:
    import pdfplumber  # imported late: only needed for PDF files

    out = Parsed()
    pages: list[list[tuple[float, str, float | list[list[str]]]]] = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                tables = page.find_tables()
                boxes = [t.bbox for t in tables]
                blocks: list[tuple[float, str, float | list[list[str]]]] = [
                    (t.bbox[1], "", [[c or "" for c in r] for r in t.extract()]) for t in tables
                ]
                for line in page.extract_text_lines(return_chars=True):
                    middle = (line["top"] + line["bottom"]) / 2
                    if any(b[1] <= middle <= b[3] and line["x0"] < b[2] and line["x1"] > b[0] for b in boxes):
                        continue
                    size = Counter(round(c["size"], 1) for c in line["chars"]).most_common(1)[0][0]
                    blocks.append((line["top"], normalize(line["text"]), size))
                pages.append(sorted(blocks, key=lambda b: b[0]))
    except DriverError:
        raise
    except Exception as error:  # pdfminer raises many types for damaged files
        raise DriverError(f"Not a readable PDF file: {path.name}") from error

    # Headers and footers repeat on most pages. They are dropped and reported.
    seen: Counter[str] = Counter()
    for blocks in pages:
        seen.update({re.sub(r"\d+", "#", b[1]) for b in blocks if isinstance(b[2], float) and b[1]})
    repeated = {t for t, n in seen.items() if n >= 3 and n >= 0.6 * len(pages)}
    sizes = Counter(b[2] for blocks in pages for b in blocks if isinstance(b[2], float))
    body_size = sizes.most_common(1)[0][0] if sizes else 0.0

    para: list[str] = []
    header: list[str] | None = None
    after_table = False  # nothing but repeated lines since the last table

    def flush() -> None:
        if para:
            out.paragraph(" ".join(para))
            para.clear()

    for blocks in pages:
        for _, text, value in blocks:
            if isinstance(value, list):
                flush()
                rows = [[normalize(c) for c in r] for r in value]
                if after_table and header and rows and len(rows[0]) == len(header):
                    # The table continues from the previous page: reuse its header.
                    rows = rows if rows[0] == header else [header, *rows]
                header = rows[0] if rows else None
                out.table(rows)
                after_table = True
                continue
            if not text or re.sub(r"\d+", "#", text) in repeated:
                continue
            after_table = False
            numbered = re.match(r"^\d+(\.\d+)*\.?\s+[A-ZÀ-Ý]", text) and len(text) < 90 and text[-1] not in ".;:,"
            if value > body_size + 0.9 or (numbered and value >= body_size):
                flush()
                out.heading(text)
            elif bullet := re.match(r"^[•▪●‣◦–\-*]\s*(.+)$", text):
                flush()
                out.add("bullet", bullet[1])
            else:
                para.append(text)
                if text[-1] in ".!?":
                    flush()
    flush()
    out.notes.append("Sections in a PDF are recognized from font size and numbering. Compare them with the original.")
    if repeated:
        out.notes.append(f"{len(repeated)} repeated header or footer line(s) were left out.")
    return out.result()


def parse(path: Path) -> Parsed:
    suffix = path.suffix.lower()
    if suffix not in SUFFIXES:
        raise DriverError(f"Unsupported file type '{suffix}'. Use Markdown, Word (.docx) or PDF.")
    if path.stat().st_size > MAX_BYTES:
        raise DriverError("The document is larger than 50 MB.")
    if suffix == ".docx":
        return parse_docx(path)
    if suffix == ".pdf":
        return parse_pdf(path)
    return parse_markdown(path.read_text(encoding="utf-8-sig", errors="replace"))


# --- Registration ---


def resolve_inside(project: Path, relative: str) -> Path:
    path = (project / relative).resolve()
    if not path.is_relative_to(project):
        raise DriverError("Documents must be inside the project folder.")
    if not path.exists():
        raise DriverError(f"File not found: {relative}")
    return path


_SKIP = {STATE_DIR, ".git", "node_modules", ".venv", "venv", "__pycache__", "dsp"}
_OWN = {"copilot-instructions.md", "CLAUDE.md", "AGENTS.md", "README.md", "PROGRESS.md", "dsp-spec.agent.md"}


def find_candidates(project: Path) -> list[dict[str, str]]:
    """Documents in the project folder and local skills, with a guess of what each one is."""
    found = []
    for path in sorted(project.rglob("*")):
        relative = path.relative_to(project)
        if path.suffix.lower() not in SUFFIXES or path.name in _OWN or _SKIP & set(relative.parts):
            continue
        name = relative.as_posix().lower()
        if "skills/" in name or re.search(r"naming|convention|guideline|best.?practice|architect|standard", name):
            guess = "guideline"
        elif re.search(r"fsd|functional|spec", name):
            guess = "fsd"
        else:
            guess = "unknown"
        found.append({"path": relative.as_posix(), "likely": guess})
    return found[:40]


def register(store: Store, relative: str, kind: Literal["fsd", "guideline"]) -> dict[str, object]:
    path = resolve_inside(store.project, relative)
    if path.is_dir():
        raise DriverError("Give one file at a time, not a folder.")
    relative = path.relative_to(store.project).as_posix()
    documents = store.all(m.Document)
    current = next((d for d in documents if d.path == relative), None)
    if kind == "fsd":
        fsd = next((d for d in documents if d.kind == "fsd"), None)
        if fsd and current and current.id != fsd.id:
            raise DriverError(f"{relative} is already registered as a guideline.")
        current = fsd or current  # a renamed FSD file is still the same FSD
    if current and current.kind != kind:
        raise DriverError(f"{relative} is already registered as {current.kind}.")

    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if current and current.sha256 == sha:
        return {"document": current.id, "result": "unchanged"}
    parsed = parse(path)

    if current:
        document = current.model_copy(
            update={"sha256": sha, "path": relative, "version": current.version + 1, "registered_at": now()}
        )
    else:
        number = sum(d.kind == "guideline" for d in documents) + 1
        document = m.Document(
            id="FSD" if kind == "fsd" else f"G{number}", kind=kind, path=relative, sha256=sha, registered_at=now()
        )
    document.notes = parsed.notes
    store.put(document)
    changes = _save_items(store, document, parsed)
    store.log("document_registered", document.id, {"path": relative, "sha256": sha, "version": document.version})
    sections = [s for s in store.all(m.Section) if s.document_id == document.id]
    counts = Counter(i.section_id for i in store.all(m.Item) if i.document_id == document.id and not i.removed)
    return {
        "document": document.id,
        "version": document.version,
        "sections": [f"{s.id} {s.number} {s.title}".replace("  ", " ") + f" ({counts[s.id]} items)" for s in sections],
        "changes": changes,
        "notes": parsed.notes,
    }


def _save_items(store: Store, document: m.Document, parsed: Parsed) -> dict[str, list[str]]:
    """Store items and keep the IDs of unchanged ones, so a new FSD version only affects what changed."""
    prefix = "" if document.kind == "fsd" else f"{document.id}-"
    old_sections = {s.id: s for s in store.all(m.Section) if s.document_id == document.id}
    old_items = [i for i in store.all(m.Item) if i.document_id == document.id]
    free = {i.id: i for i in old_items if not i.removed}
    by_title: dict[str, list[str]] = {}
    for s in sorted(old_sections.values(), key=lambda s: s.order):
        by_title.setdefault(s.title.lower(), []).append(s.id)
    used = [int(i.rsplit("S", 1)[1]) for i in old_sections]
    # An unnumbered title before section 1 becomes S00, so that IDs follow the numbers of the document.
    titled = len(parsed.sections) > 1 and not parsed.sections[0].number and parsed.sections[1].number == "1"
    next_section = max(used) + 1 if used else 0 if titled else 1

    planned: list[tuple[m.Section, list[tuple[ItemKind, str]]]] = []
    for order, section in enumerate(parsed.sections, 1):
        same = by_title.get(section.title.lower())
        if same:
            section_id = same.pop(0)
        else:
            section_id, next_section = f"{prefix}S{next_section:02d}", next_section + 1
        planned.append(
            (m.Section(id=section_id, document_id=document.id, order=order, number=section.number, title=section.title), section.items)
        )

    changes: dict[str, list[str]] = {"added": [], "changed": [], "removed": []}
    matched: dict[tuple[str, int], m.Item] = {}

    def claim(key: tuple[str, int], candidates: list[m.Item]) -> None:
        if candidates:
            matched[key] = free.pop(candidates[0].id)

    # Same section and text, then same text anywhere, then a similar text in the same section.
    slots = [(s.id, n, kind, text) for s, items in planned for n, (kind, text) in enumerate(items)]
    for sid, n, _, text in slots:
        claim((sid, n), [i for i in free.values() if i.section_id == sid and i.text == text])
    for sid, n, _, text in slots:
        if (sid, n) not in matched:
            claim((sid, n), [i for i in free.values() if i.text == text])
    for sid, n, _, text in slots:
        if (sid, n) not in matched:
            close = [(difflib.SequenceMatcher(None, i.text, text).ratio(), i) for i in free.values() if i.section_id == sid]
            close = sorted([c for c in close if c[0] >= 0.6], key=lambda c: -c[0])
            claim((sid, n), [c[1] for c in close])

    highest: Counter[str] = Counter()
    for item in old_items:
        base, number = item.id.rsplit(".", 1)
        highest[base] = max(highest[base], int(number))
    for sid in old_sections:
        store.delete(m.Section, sid)
    for saved, _ in planned:
        store.put(saved)
    for order, (sid, n, kind, text) in enumerate(slots, 1):
        old = matched.get((sid, n))
        if old:
            if old.text != text:
                changes["changed"].append(old.id)
            store.put(old.model_copy(update={"section_id": sid, "order": order, "kind": kind, "text": text}))
        else:
            highest[sid] += 1
            item_id = f"{sid}.{highest[sid]:02d}"
            changes["added"].append(item_id)
            store.put(m.Item(id=item_id, document_id=document.id, section_id=sid, order=order, kind=kind, text=text))
    for item in free.values():
        changes["removed"].append(item.id)
        store.put(item.model_copy(update={"removed": True}))
    if document.version == 1:
        changes["added"] = [f"{len(slots)} items"]
    return changes
