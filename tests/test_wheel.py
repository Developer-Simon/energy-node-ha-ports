import json
import zipfile
from pathlib import Path

import pytest

from ha_ports_builder.config import HaPin, LayerPin, Port, ServiceInfo
from ha_ports_builder.wheel import build_port_wheel, port_version

HA = HaPin(version="1.0.0", sha256="0" * 64)
LAYER = LayerPin(
    repo="https://github.com/Developer-Simon/energy-node",
    ref="8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
    layer_min="0.6.0",
)
PORT = Port(
    domain="demo",
    revision=2,
    requires_python=">=3.12",
    extra_requirements=("extra==2",),
    smoke_record={"ok": True},
    schema={"type": "array", "items": {"type": "object"}},
    service=ServiceInfo(
        title={"de": "Demo", "en": "Demo"},
        description={"de": "Demo.", "en": "Demo."},
        poll_floor_s=60,
    ),
)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("wheel")
    rewritten = root / "rewritten"
    (rewritten / "translations").mkdir(parents=True)
    (rewritten / "__init__.py").write_text(
        "# Derived header\nx = 1\n", encoding="utf-8"
    )
    (rewritten / "translations" / "de.json").write_text("{}\n", encoding="utf-8")
    out = root / "out"
    wheel = build_port_wheel(
        rewritten, PORT, HA, LAYER, ["lib==1.0"], out
    )
    return wheel


def read_member(wheel: Path, suffix: str) -> str:
    with zipfile.ZipFile(wheel) as zf:
        name = next(n for n in zf.namelist() if n.endswith(suffix))
        return zf.read(name).decode("utf-8")


def test_wheel_name_and_version(built):
    assert port_version(HA, PORT) == "1.0.0.post2"
    assert built.name == "energy_node_ha_demo-1.0.0.post2-py3-none-any.whl"


def test_wheel_metadata(built):
    metadata = read_member(built, "METADATA")
    assert "Requires-Dist: lib==1.0" in metadata
    assert "Requires-Dist: extra==2" in metadata
    assert "Requires-Dist: energy-node-common[ha]>=0.6.0" in metadata
    assert "Requires-Python: >=3.12" in metadata


def test_wheel_contents(built):
    with zipfile.ZipFile(built) as zf:
        names = set(zf.namelist())
    for expected in [
        "energy_node_ha_demo/__init__.py",
        "energy_node_ha_demo/translations/de.json",
        "energy_node_ha_demo/NOTICE",
        "energy_node_ha_demo/LICENSE",
        "energy_node_ha_demo/port.json",
        "energy_node_ha_demo/devices.schema.json",
        "energy_node_ha_demo/service.json",
        "energy_node_ha_demo/energy_node_manifest.json",
    ]:
        assert expected in names


def test_port_json_keeps_only_the_port_fields(built):
    port_json = json.loads(read_member(built, "port.json"))
    assert set(port_json) == {
        "domain",
        "revision",
        "requires_python",
        "extra_requirements",
        "smoke_record",
    }


def test_energy_node_manifest_in_wheel(built):
    manifest = json.loads(read_member(built, "energy_node_manifest.json"))
    assert manifest["service_id"] == "ha_demo"
    assert manifest["poll_floor_s"] == 60


def test_legal_files_fall_back_to_package_data(tmp_path, monkeypatch):
    import ha_ports_builder.wheel as wheel_module

    empty_root = tmp_path / "no-legal-files"
    empty_root.mkdir()
    monkeypatch.setattr(wheel_module, "REPO_ROOT", empty_root)
    rewritten = tmp_path / "rewritten"
    rewritten.mkdir()
    (rewritten / "__init__.py").write_text("x = 1\n", encoding="utf-8")

    wheel = build_port_wheel(rewritten, PORT, HA, LAYER, [], tmp_path / "out")

    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        notice = zf.read("energy_node_ha_demo/NOTICE").decode("utf-8")
    assert "energy_node_ha_demo/NOTICE" in names
    assert "energy_node_ha_demo/LICENSE" in names
    assert "energy-node-ha-ports" in notice
