"""Project configuration: which Datasphere tools exist. Never contains credentials."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import ValidationError

from . import models as m
from .store import STATE_DIR, DriverError, same_tool

CONFIG_FILE = "config.yaml"


class DatasphereTools(m.Strict):
    search: str | None = None
    definition: str | None = None
    lineage: str | None = None
    data: str | None = None
    extra: list[str] = []  # further tools the agent may use

    def names(self) -> list[str]:
        main = [self.search, self.definition, self.lineage, self.data]
        return list(dict.fromkeys([t for t in main if t] + self.extra))


class Datasphere(m.Strict):
    server: str = "datasphere"
    tools: DatasphereTools = DatasphereTools()
    compact_responses: bool = True  # shorten responses before the model reads them
    max_rows: int = 50  # rows of a query result shown to the model
    blocked_tools: str = r"(?i)(^|[_\-.])(create|update|delete|deploy|write|insert|upsert|drop|alter|grant|share|import|run_task)"


class Config(m.Strict):
    datasphere: Datasphere = Datasphere()

    def is_datasphere_tool(self, name: str) -> bool:
        server = re.sub(r"[^a-z0-9]+", "_", self.datasphere.server.lower())
        clean = re.sub(r"[^a-z0-9]+", "_", name.lower()).removeprefix("mcp_")
        if clean.startswith(server + "_"):
            return True
        return any(same_tool(name, t) for t in self.datasphere.tools.names())

    def tool_hint(self, purpose: str) -> str:
        tool = getattr(self.datasphere.tools, purpose)
        server = self.datasphere.server
        if tool:
            return f"{server}: {tool}"
        return f"The {purpose} tool of the '{server}' MCP server (its name is not set in .dsp-spec/config.yaml)"


def load_config(project: Path) -> Config:
    path = project / STATE_DIR / CONFIG_FILE
    if not path.is_file():
        return Config()
    try:
        return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (yaml.YAMLError, ValidationError) as error:
        raise DriverError(f"{CONFIG_FILE} is not valid: {str(error)[:300]}") from error
