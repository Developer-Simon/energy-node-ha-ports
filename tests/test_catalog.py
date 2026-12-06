import hashlib
import json
from pathlib import Path

from ha_ports_builder.catalog import CatalogEntry, make_catalog
from ha_ports_builder.config import HaPin, LayerPin


def test_catalog_shape(tmp_path):
    wheel_b = tmp_path / "energy_node_ha_zeta-2026.12.0.post1-py3-none-any.whl"
    wheel_a = tmp_path / "energy_node_ha_alpha-2026.12.0.post3-py3-none-any.whl"
    wheel_b.write_bytes(b"zeta wheel bytes")
    wheel_a.write_bytes(b"alpha wheel bytes")
    entries = [
        CatalogEntry(
            domain="zeta",
            package="energy-node-ha-zeta",
            version="2026.12.0.post1",
            wheel_path=wheel_b,
            requires_python=">=3.12",
            requirements=["lib==1.0", "energy-node-common[ha]>=0.6.1-pre.1"],
        ),
        CatalogEntry(
            domain="alpha",
            package="energy-node-ha-alpha",
            version="2026.12.0.post3",
            wheel_path=wheel_a,
            requires_python=">=3.12",
            requirements=["energy-node-common[ha]>=0.6.1-pre.1"],
        ),
    ]
    ha = HaPin(version="2026.12.0", sha256="e" * 64)
    layer = LayerPin(
        repo="https://github.com/Developer-Simon/energy-node",
        ref="8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
        layer_min="0.6.1-pre.1",
    )

    catalog = make_catalog(entries, ha, layer)

    assert catalog["format"] == 1
    assert catalog["ha_version"] == "2026.12.0"
    assert catalog["layer"] == {
        "ref": "8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
        "layer_min": "0.6.1-pre.1",
    }
    assert [p["domain"] for p in catalog["ports"]] == ["alpha", "zeta"]
    alpha, zeta = catalog["ports"]
    assert set(alpha) == {
        "domain", "package", "version", "wheel", "sha256", "requires_python", "requirements",
    }
    assert alpha["package"] == "energy-node-ha-alpha"
    assert alpha["version"] == "2026.12.0.post3"
    assert alpha["wheel"] == wheel_a.name
    assert alpha["sha256"] == hashlib.sha256(b"alpha wheel bytes").hexdigest()
    assert zeta["sha256"] == hashlib.sha256(b"zeta wheel bytes").hexdigest()
    assert zeta["requirements"] == ["lib==1.0", "energy-node-common[ha]>=0.6.1-pre.1"]
    json.dumps(catalog)
