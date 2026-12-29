"""Command line: init and approve are for people, serve and hook are started by the editor."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import uuid
from datetime import date
from pathlib import Path

from .store import STATE_DIR, DriverError, Store, find_project


def _need_terminal() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DriverError("This command needs a person at a terminal.")


def init(folder: Path, name: str, server: str, require_signed: str) -> None:
    from .agent_files import write_project_files
    from .signing import create_key, key_path

    _need_terminal()
    if (folder / STATE_DIR / "state.db").exists():
        raise DriverError(f"{folder} already has a dsp-spec project.")
    print("Choose a passphrase for approvals. You need it to approve the design and test waivers.")
    print("Do not store it in the project and do not give it to the agent.")
    passphrase = getpass.getpass("Passphrase (at least 8 characters): ")
    if len(passphrase) < 8:
        raise DriverError("The passphrase needs at least 8 characters.")
    if getpass.getpass("Repeat the passphrase: ") != passphrase:
        raise DriverError("The passphrases are different.")
    folder.mkdir(parents=True, exist_ok=True)
    store = Store(folder, create=True)
    with store.transaction():
        store.set_setting("project_id", uuid.uuid4().hex)
        store.set_setting("name", name or folder.resolve().name)
        store.set_setting("phase", "intake")
        store.set_setting("require_signed", require_signed)
        create_key(store, passphrase)
        store.log("project_created", name)
    print(f"\nProject created in {folder.resolve()}")
    print(f"Signing key: {key_path(store.setting('project_id'))} (back it up, it is not in the project)")
    store.close()
    for line in write_project_files(folder, server):
        print(f"  {line}")
    print(f"\nNext: enter the tool names of your Datasphere server '{server}' in .dsp-spec/config.yaml and run 'dsp-spec sync',")
    print("put the FSD and guidelines in this folder, then ask the agent: 'Start with get_next_action'.")


def approve() -> None:
    from . import approvals
    from .state import State

    _need_terminal()
    store = Store(find_project())
    waiting = approvals.pending(State(store))
    if not waiting:
        print("Nothing is waiting for approval.")
        return
    passphrase: str | None = None
    for entry in waiting:
        state = State(store)
        print("\n" + "=" * 78 + f"\n{entry.id.rstrip(':')}\n" + "-" * 78)
        print(_printable(approvals.summary(state, entry)))
        if entry.subject == "question":
            text = input("\nYour answer, or the number of an option (empty to skip): ")
            if text.strip():
                with store.transaction():
                    approvals.answer(store, entry.target, text, "terminal")
            continue
        if found := approvals.blockers(state, entry):
            print(f"\nCannot be approved yet: {len(found)} check(s) fail. First: {found[0].item}: {found[0].reason}")
            continue
        seen = state.subject_hash(entry.subject, entry.target)
        choice = input("\nApprove? [y = yes, n = no, Enter = later]: ").strip().lower()
        if choice == "n":
            comment = input("What must change? ")
            with store.transaction():
                approvals.reject(store, entry, comment)
        elif choice == "y":
            comment = input("Comment (optional): ")
            passphrase = passphrase or getpass.getpass("Passphrase: ")
            with store.transaction():
                if State(store).subject_hash(entry.subject, entry.target) != seen:
                    raise DriverError("The content changed while you were reading. Run the command again.")
                approvals.grant(store, entry, comment, passphrase)
            print("Approved and signed.")
    store.close()


def sync(quiet: list[str] | None) -> None:
    from . import models as m
    from .agent_files import quiet_skill, remove_placeholders, sync_tools
    from .config import load_config
    from .usage import skills

    store = Store(find_project())
    config = load_config(store.project).datasphere
    for line in remove_placeholders(store.project):
        print(line)
    if names := config.tools.names():
        for line in sync_tools(store.project, config.server, names):
            print(line)
        print("Start a new chat, because a changed tool list makes the current one more expensive.")
    else:
        print("No tool names in .dsp-spec/config.yaml, so the agent still sees all tools of your Datasphere server.")
    if quiet is not None:
        registered = {d.path for d in store.all(m.Document)}
        for path, _, _ in skills(store.project):
            if (path.split("/")[-2] in quiet if quiet else path in registered) and quiet_skill(store.project / path):
                print(f"{path}: loads only when you call it")
    store.close()


def report(since: str | None) -> None:
    from .render.documents import render_report
    from .state import State

    if since:
        try:
            since = date.fromisoformat(since).isoformat()
        except ValueError as error:
            raise DriverError("Write the date as YYYY-MM-DD.") from error
    store = Store(find_project())
    with store.transaction():
        path = render_report(State(store), since)
    store.close()
    print(f"Written: {store.project / path}\nOpen it in a browser. To share it as a PDF, print it from there.")


def _printable(text: str) -> str:
    """Drop control characters, so document text cannot change what the terminal shows."""
    return "".join(ch for ch in text if ch == "\n" or ch.isprintable())


def main() -> None:
    parser = argparse.ArgumentParser(prog="dsp-spec", description="Drives an AI agent through SAP Datasphere development.")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("init", help="create a project in a folder")
    p.add_argument("folder", nargs="?", default=".", type=Path)
    p.add_argument("--name", default="", help="project name (default: folder name)")
    p.add_argument("--datasphere-server", default="datasphere", help="name of your installed Datasphere MCP server, as the editor shows it")
    p.add_argument("--require-signed", default="design,waiver", help="approvals that need the passphrase, separated by commas")
    commands.add_parser("approve", help="review and approve what is waiting for you")
    p = commands.add_parser("sync", help="offer only the Datasphere tools named in config.yaml")
    p.add_argument("--quiet-skills", nargs="*", metavar="NAME", help="stop skills from loading by themselves (default: registered guidelines)")
    p = commands.add_parser("report", help="write the status report for a meeting")
    p.add_argument("--since", metavar="YYYY-MM-DD", help="compare with the last report up to this day (default: the last one before today)")
    commands.add_parser("usage", help="show where the tokens go")
    p = commands.add_parser("serve", help="run the MCP server (started by the editor)")
    p.add_argument("--project", type=Path, help="project folder, if the editor starts the server elsewhere")
    p = commands.add_parser("hook", help="handle an editor hook (started by the editor)")
    p.add_argument("event", choices=["session-start", "pre-tool", "post-tool"])
    p.add_argument("--style", choices=["copilot", "claude"], default="copilot")
    a = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
    try:
        if a.command == "init":
            allowed = {"requirements", "design", "rules", "decision", "waiver"}
            if unknown := set(filter(None, a.require_signed.split(","))) - allowed:
                raise DriverError(f"Unknown approval: {', '.join(sorted(unknown))}. Use {', '.join(sorted(allowed))}.")
            init(a.folder, a.name, a.datasphere_server, a.require_signed)
        elif a.command == "approve":
            approve()
        elif a.command == "sync":
            sync(a.quiet_skills)
        elif a.command == "report":
            report(a.since)
        elif a.command == "usage":
            from .usage import report as usage_report

            print(usage_report(Store(find_project())))
        elif a.command == "hook":
            from .hooks import main as hook

            hook(a.event, a.style)
        else:
            if a.project:
                os.environ["DSP_SPEC_PROJECT"] = str(a.project.resolve())
            from .server import serve

            serve()
    except DriverError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.", file=sys.stderr)
        sys.exit(1)
