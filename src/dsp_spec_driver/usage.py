"""Where the tokens go, measured by the hooks."""

from __future__ import annotations

from pathlib import Path

from .store import Store, tokens


def report(store: Store) -> str:
    rows = store.db.execute(
        "SELECT tool, datasphere, COUNT(*) AS calls, SUM(sent) AS sent, SUM(raw) AS raw, SUM(kept) AS kept FROM usage GROUP BY tool ORDER BY kept DESC"
    ).fetchall()
    if not rows:
        return "No calls recorded yet. The numbers come from the editor hooks."
    lines = ["Estimated tokens (4 characters per token)", "", f"{'Tool':<48}{'Calls':>7}{'Sent':>9}{'Original':>10}{'Read':>9}{'Saved':>8}"]
    for r in rows[:25]:
        saved = f"{100 * (r['raw'] - r['kept']) // r['raw']}%" if r["raw"] else "-"
        lines.append(f"{r['tool'][-47:]:<48}{r['calls']:>7}{tokens(r['sent']):>9,}{tokens(r['raw']):>10,}{tokens(r['kept']):>9,}{saved:>8}")
    raw, kept = sum(r["raw"] for r in rows), sum(r["kept"] for r in rows)
    lines += ["", f"Shortening saved about {tokens(raw - kept):,} of {tokens(raw):,} tokens in tool responses.",
              f"This chat so far: about {store.session_tokens():,} tokens in tool calls.",
              "Each token in a chat is sent again with every following request, so the real effect is larger.",
              "Not measured: tool definitions, skills, your messages, and the model's own text."]  # fmt: skip
    if large := skills(store.project):
        lines += ["", "Skills in this project (loaded when the agent finds them relevant):"]
        lines += [f"  {tokens(size):>7,}  {path}{'  (manual only)' if quiet else ''}" for path, size, quiet in large]
    return "\n".join(lines)


def skills(project: Path) -> list[tuple[str, int, bool]]:
    found = []
    for base in (".github", ".claude", ".agents"):
        for path in sorted((project / base / "skills").glob("*/SKILL.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            found.append((path.relative_to(project).as_posix(), len(text), "disable-model-invocation: true" in text))
    return sorted(found, key=lambda f: -f[1])
