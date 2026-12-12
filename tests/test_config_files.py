import json
import re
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
    # The bot moves the pin, so only its shape is fixed here.
    assert re.fullmatch(r"\d+(\.\d+)*", ha.version)
    assert re.fullmatch(r"[0-9a-f]{64}", ha.sha256)

    layer = load_layer(ROOT / "layer.json")
    assert layer.repo == "https://github.com/Developer-Simon/energy-node"
    assert layer.ref == "90c9f0d87e86460c5562a2e4c24f0a043dd224d8"
    assert layer.layer_min == "0.6.1-pre.4"


def test_layer_requirement_string():
    layer = LayerPin(
        repo="https://github.com/Developer-Simon/energy-node",
        ref="fb0eb1c4a52af813f7725938985f75f9a7aff813",
        layer_min="0.6.1-pre.1",
    )
    assert layer.requirement == (
        "energy-node-common[ha] @ git+https://github.com/Developer-Simon/energy-node"
        "@fb0eb1c4a52af813f7725938985f75f9a7aff813#subdirectory=libs/energy_node_common"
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
