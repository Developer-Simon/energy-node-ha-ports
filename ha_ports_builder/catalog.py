"""Catalog of the built port wheels, written as dist/catalog.json."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from ha_ports_builder.config import HaPin, LayerPin


@dataclass(frozen=True)
class CatalogEntry:
    domain: str
    package: str
    version: str
    wheel_path: Path
    requires_python: str
    requirements: list[str]


def make_catalog(entries: list[CatalogEntry], ha: HaPin, layer: LayerPin) -> dict:
    ports = []
    for entry in sorted(entries, key=lambda e: e.domain):
        wheel = Path(entry.wheel_path)
        ports.append(
            {
                "domain": entry.domain,
                "package": entry.package,
                "version": entry.version,
                "wheel": wheel.name,
                "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                "requires_python": entry.requires_python,
                "requirements": list(entry.requirements),
            }
        )
    return {
        "format": 1,
        "ha_version": ha.version,
        "layer": {"ref": layer.ref, "layer_min": layer.layer_min},
        "ports": ports,
    }
