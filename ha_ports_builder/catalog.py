"""Catalog of the built port wheels, written as dist/catalog.json (format 2)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from ha_ports_builder.config import HaPin, LayerPin
from ha_ports_builder.deps import DepWheel


@dataclass(frozen=True)
class CatalogEntry:
    domain: str
    package: str
    version: str
    wheel_path: Path
    requires_python: str
    requirements: list[str]
    manifest: dict
    schema: dict
    arches: dict[str, list[DepWheel]]


def make_catalog(
    entries: list[CatalogEntry],
    ha: HaPin,
    layer: LayerPin,
    *,
    tag: str,
    repo: str,
    builder: dict | None = None,
) -> dict:
    ports = []
    for entry in sorted(entries, key=lambda e: e.domain):
        wheel = Path(entry.wheel_path)
        ports.append(
            {
                "domain": entry.domain,
                "package": entry.package,
                "version": entry.version,
                "requires_python": entry.requires_python,
                "layer_min": layer.layer_min,
                "manifest": entry.manifest,
                "schema": entry.schema,
                "wheel": {
                    "filename": wheel.name,
                    "url": f"{repo}/releases/download/{tag}/{wheel.name}",
                    "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                },
                "arches": {
                    arch: [dataclasses.asdict(d) for d in wheels]
                    for arch, wheels in entry.arches.items()
                },
            }
        )
    catalog = {
        "format": 2,
        "tag": tag,
        "ha_version": ha.version,
        "layer": {"ref": layer.ref, "layer_min": layer.layer_min},
        "ports": ports,
    }
    if builder is not None:
        catalog["builder"] = _builder_entry(builder, tag=tag, repo=repo)
    return catalog


def _builder_entry(builder: dict, *, tag: str, repo: str) -> dict:
    """The builder wheel: builder = {"wheel_path": Path, "version": str}."""
    wheel = Path(builder["wheel_path"])
    return {
        "filename": wheel.name,
        "url": f"{repo}/releases/download/{tag}/{wheel.name}",
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "version": builder["version"],
    }


def write_catalog(catalog: dict, path: Path) -> bytes:
    """Write the catalog as deterministic UTF-8 JSON and return the written bytes."""
    data = (
        json.dumps(catalog, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    path.write_bytes(data)
    return data
