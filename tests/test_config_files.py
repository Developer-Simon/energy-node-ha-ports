import json
from pathlib import Path

import pytest

from ha_ports_builder.config import (
    ConfigError,
    LayerPin,
    load_ha,
    load_layer,
    load_port,
    load_rules,
)

ROOT = Path(__file__).resolve().parent.parent


def test_real_config_files_load():
    rules = load_rules(ROOT / "rules.json")
    assert rules.import_from == "homeassistant."
    assert rules.import_to == "energy_node_common.ha."
    assert rules.future_annotations is True
    assert "manifest.json" in rules.drop_files
    assert "services.py" in rules.stubs
    assert "{ha_version}" in rules.header

    ha = load_ha(ROOT / "ha.json")
    assert ha.version == "2026.12.0"
    assert ha.sha256 == "e7ed81f2a9e6176b7258ba1866291a6577a9dc1ae44ce191d6be512fe2dc232c"

    layer = load_layer(ROOT / "layer.json")
    assert layer.repo == "https://github.com/Developer-Simon/energy-node"
    assert layer.ref == "8da817bc7c8a25bb7f199b0e6ab5c86021acd60b"
    assert layer.layer_min == "0.6.1-pre.1"


def test_layer_requirement_string():
    layer = LayerPin(
        repo="https://github.com/Developer-Simon/energy-node",
        ref="8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
        layer_min="0.6.1-pre.1",
    )
    assert layer.requirement == (
        "energy-node-common[ha] @ git+https://github.com/Developer-Simon/energy-node"
        "@8da817bc7c8a25bb7f199b0e6ab5c86021acd60b#subdirectory=libs/energy_node_common"
    )


def test_port_without_domain_raises_config_error(tmp_path):
    path = tmp_path / "port.json"
    path.write_text(
        json.dumps(
            {
                "revision": 1,
                "requires_python": ">=3.12",
                "extra_requirements": [],
                "smoke_record": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_port(path)
    assert "domain" in str(excinfo.value)
    assert str(path) in str(excinfo.value)
