"""Deterministic checks. Each validator takes a State and returns findings."""

from __future__ import annotations

from collections.abc import Callable

from ..models import Finding
from ..state import State
from . import backward, forward, grain, graphical, naming, platform, reuse, simplicity

DESIGN_VALIDATORS: dict[str, Callable[[State], list[Finding]]] = {
    "forward": forward.check_design,
    "backward": backward.check,
    "graphical": graphical.check,
    "grain": grain.check,
    "naming": naming.check,
    "reuse": reuse.check,
    "simplicity": simplicity.check,
    "platform": platform.check,
}


def run_design(state: State) -> list[Finding]:
    return [f for check in DESIGN_VALIDATORS.values() for f in check(state)]
