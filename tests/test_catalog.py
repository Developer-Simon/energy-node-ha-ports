import dataclasses
import hashlib
import json
from pathlib import Path

from ha_ports_builder.catalog import CatalogEntry, make_catalog, write_catalog
from ha_ports_builder.config import HaPin, LayerPin
from ha_ports_builder.deps import DepWheel

TAG = "ha-2026.12.0-ports-1"
REPO = "https://github.com/Developer-Simon/energy-node-ha-ports"
HA = HaPin(version="2026.12.0", sha256="e" * 64)
LAYER = LayerPin(
    repo="https://github.com/Developer-Simon/energy-node",
    ref="8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
    layer_min="0.6.1-pre.1",
)
SCHEMA = {"type": "array", "items": {"type": "object"}}


def _dep(name: str, arch_tag: str) -> DepWheel:
    filename = f"{name}-1.0-py3-none-{arch_tag}.whl"
    return DepWheel(
        name=name,
        version="1.0",
        filename=filename,
        url=f"https://files.example/{filename}",
        sha256="a" * 64,
    )


def _entries(tmp_path: Path, arches_zeta: dict) -> list[CatalogEntry]:
    wheel_b = tmp_path / "energy_node_ha_zeta-2026.12.0.post1-py3-none-any.whl"
    wheel_a = tmp_path / "energy_node_ha_alpha-2026.12.0.post3-py3-none-any.whl"
    wheel_b.write_bytes(b"zeta wheel bytes")
    wheel_a.write_bytes(b"alpha wheel bytes")
    return [
        CatalogEntry(
            domain="zeta",
            package="energy-node-ha-zeta",
            version="2026.12.0.post1",
            wheel_path=wheel_b,
            requires_python=">=3.12",
            requirements=["lib==1.0", "energy-node-common[ha]>=0.6.1-pre.1"],
            manifest={"service_id": "ha_zeta"},
            schema=SCHEMA,
            arches=arches_zeta,
        ),
        CatalogEntry(
            domain="alpha",
            package="energy-node-ha-alpha",
            version="2026.12.0.post3",
            wheel_path=wheel_a,
            requires_python=">=3.12",
            requirements=["energy-node-common[ha]>=0.6.1-pre.1"],
            manifest={"service_id": "ha_alpha"},
            schema=SCHEMA,
            arches={},
        ),
    ]


def test_catalog_format_2(tmp_path):
    arches = {
        "arm64": [_dep("lib", "aarch64")],
        "amd64": [_dep("lib", "x86_64")],
    }
    catalog = make_catalog(_entries(tmp_path, arches), HA, LAYER, tag=TAG, repo=REPO)

    assert catalog["format"] == 2
    assert catalog["tag"] == TAG
    assert catalog["ha_version"] == "2026.12.0"
    assert catalog["layer"] == {
        "ref": "8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
        "layer_min": "0.6.1-pre.1",
    }
    assert [p["domain"] for p in catalog["ports"]] == ["alpha", "zeta"]
    alpha, zeta = catalog["ports"]
    assert set(alpha) == {
        "domain", "package", "version", "requires_python", "layer_min",
        "manifest", "schema", "wheel", "arches",
    }
    assert alpha["package"] == "energy-node-ha-alpha"
    assert alpha["version"] == "2026.12.0.post3"
    assert alpha["layer_min"] == "0.6.1-pre.1"
    assert alpha["manifest"] == {"service_id": "ha_alpha"}
    assert alpha["schema"] == SCHEMA
    assert alpha["arches"] == {}
    assert zeta["manifest"] == {"service_id": "ha_zeta"}
    assert zeta["wheel"] == {
        "filename": "energy_node_ha_zeta-2026.12.0.post1-py3-none-any.whl",
        "url": (
            f"{REPO}/releases/download/{TAG}/"
            "energy_node_ha_zeta-2026.12.0.post1-py3-none-any.whl"
        ),
        "sha256": hashlib.sha256(b"zeta wheel bytes").hexdigest(),
    }
    assert zeta["arches"] == {
        "arm64": [dataclasses.asdict(_dep("lib", "aarch64"))],
        "amd64": [dataclasses.asdict(_dep("lib", "x86_64"))],
    }
    assert "requirements" not in zeta
    assert "latest" not in zeta["wheel"]["url"]
    json.dumps(catalog)


def test_arch_without_full_resolution_is_omitted(tmp_path):
    arches = {"arm64": [_dep("lib", "aarch64")]}
    catalog = make_catalog(_entries(tmp_path, arches), HA, LAYER, tag=TAG, repo=REPO)

    zeta = next(p for p in catalog["ports"] if p["domain"] == "zeta")
    assert set(zeta["arches"]) == {"arm64"}


def test_write_catalog_is_deterministic(tmp_path):
    arches = {"amd64": [_dep("lib", "x86_64")], "arm64": [_dep("lib", "aarch64")]}
    catalog = make_catalog(_entries(tmp_path, arches), HA, LAYER, tag=TAG, repo=REPO)
    target = tmp_path / "catalog.json"

    first = write_catalog(catalog, target)
    second = write_catalog(catalog, target)

    assert first == second
    assert target.read_bytes() == first
    assert first.endswith(b"\n")
    assert json.loads(first.decode("utf-8")) == catalog
