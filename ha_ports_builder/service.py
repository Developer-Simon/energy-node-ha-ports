"""Service details of a port: the energy-node manifest generated from service.json."""

from __future__ import annotations

from ha_ports_builder.config import Port


def energy_node_manifest(port: Port, *, expert: bool = False, hacs: bool = False) -> dict:
    """Return the energy-node manifest of a port, written next to the wheel contents.

    Expert ports are unsigned and carry ``ha_port.expert = true``. HACS ports
    also carry ``ha_port.hacs = true``.
    """
    domain = port.domain
    ha_port = {
        "domain": domain,
        "title": port.service.title,
        "description": port.service.description,
    }
    if expert:
        ha_port["expert"] = True
    if hacs:
        ha_port["hacs"] = True
    manifest = {
        "service_id": f"ha_{domain}",
        "unit": f"energy-node-ha@{domain}.service",
        "bootstrap_step": "87",
        "schema": f"ha_{domain}_devices.schema.json",
        "required": [],
        "kind": "device",
        "poll_floor_s": port.service.poll_floor_s,
        "ha_port": ha_port,
    }
    if port.service.polling is not None:
        manifest["polling"] = port.service.polling
    return manifest
