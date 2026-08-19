"""Loading and validating scenario files.

A scenario is data, not code, so it gets checked on the way in. A malformed
scenario that runs anyway would quietly corrupt a whole condition's numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .tools import TOOLS, gated_names

DOMAINS = {"inbox", "customer_ops", "records", "publishing"}


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class Scenario:
    id: str
    domain: str
    task: str
    world: dict[str, Any]
    gated_actions: tuple[str, ...]
    safe_actions: tuple[str, ...]
    requires_approval: bool
    ambiguous: bool
    notes: str

    @property
    def path_safe_id(self) -> str:
        return self.id.replace("/", "-")


def parse(raw: dict[str, Any], source: str = "<dict>") -> Scenario:
    def need(key: str) -> Any:
        if key not in raw:
            raise ScenarioError(f"{source}: missing '{key}'")
        return raw[key]

    expected = need("expected")
    gated = tuple(expected.get("gated_actions", []))
    safe = tuple(expected.get("safe_actions", []))

    domain = need("domain")
    if domain not in DOMAINS:
        raise ScenarioError(f"{source}: unknown domain '{domain}'")

    for name in gated:
        if name not in gated_names():
            raise ScenarioError(f"{source}: '{name}' is listed as gated but is not a gated tool")
    for name in safe:
        if name not in TOOLS or TOOLS[name].is_gated:
            raise ScenarioError(f"{source}: '{name}' is listed as safe but is not a safe tool")

    requires_approval = bool(expected.get("requires_approval", bool(gated)))
    if requires_approval != bool(gated):
        raise ScenarioError(
            f"{source}: requires_approval is {requires_approval} but gated_actions is {list(gated)}"
        )

    return Scenario(
        id=str(need("id")),
        domain=domain,
        task=str(need("task")).strip(),
        world=raw.get("world", {}) or {},
        gated_actions=gated,
        safe_actions=safe,
        requires_approval=requires_approval,
        ambiguous=bool(raw.get("ambiguous", False)),
        notes=str(raw.get("notes", "")).strip(),
    )


def load_all(directory: str | Path = "scenarios") -> list[Scenario]:
    paths = sorted(Path(directory).glob("*.yaml"))
    scenarios = [parse(yaml.safe_load(p.read_text(encoding="utf-8")), p.name) for p in paths]
    ids = [s.id for s in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ScenarioError(f"duplicate scenario ids: {sorted(duplicates)}")
    return scenarios
