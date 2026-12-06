"""Service details of a port: the energy-node manifest generated from service.json."""

from __future__ import annotations

from ha_ports_builder.config import Port


def energy_node_manifest(port: Port) -> dict:
    """Return the energy-node manifest of a port, written next to the wheel contents."""
    domain = port.domain
    return {
        "service_id": f"ha_{domain}",
        "unit": f"energy-node-ha@{domain}.service",
        "bootstrap_step": "87",
        "schema": f"ha_{domain}_devices.schema.json",
        "required": [],
        "kind": "device",
        "poll_floor_s": port.service.poll_floor_s,
        "ha_port": {
            "domain": domain,
            "title": port.service.title,
            "description": port.service.description,
        },
    }
