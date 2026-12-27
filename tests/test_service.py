import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from ha_ports_builder.config import ConfigError, load_port
from ha_ports_builder.service import energy_node_manifest

ROOT = Path(__file__).resolve().parent.parent
DOMAINS = ["forecast_solar", "nordpool"]
POLL_FLOORS = {"forecast_solar": 1800, "nordpool": 900}


def _load(domain: str):
    return load_port(ROOT / "ports" / domain / "port.json")


@pytest.mark.parametrize("domain", DOMAINS)
def test_schema_is_a_valid_json_schema(domain):
    port = _load(domain)
    jsonschema.Draft202012Validator.check_schema(port.schema)
    assert port.schema["type"] == "array"


@pytest.mark.parametrize("domain", DOMAINS)
def test_smoke_record_validates_against_schema(domain):
    port = _load(domain)
    jsonschema.validate(
        [port.smoke_record], port.schema, cls=jsonschema.Draft202012Validator
    )


def test_forecast_solar_rejects_record_without_subentry():
    port = _load("forecast_solar")
    record = json.loads(json.dumps(port.smoke_record))
    record["subentries"] = []
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate([record], port.schema, cls=jsonschema.Draft202012Validator)


def test_nordpool_rejects_unknown_area():
    port = _load("nordpool")
    record = json.loads(json.dumps(port.smoke_record))
    record["data"]["areas"] = ["NOWHERE"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate([record], port.schema, cls=jsonschema.Draft202012Validator)


@pytest.mark.parametrize("domain", DOMAINS)
def test_service_details_are_loaded(domain):
    port = _load(domain)
    assert port.service.poll_floor_s == POLL_FLOORS[domain]
    assert set(port.service.title) == {"de", "en"}
    assert set(port.service.description) == {"de", "en"}


@pytest.mark.parametrize("domain", DOMAINS)
def test_energy_node_manifest_fields(domain):
    port = _load(domain)
    assert energy_node_manifest(port) == {
        "service_id": f"ha_{domain}",
        "unit": f"energy-node-ha@{domain}.service",
        "bootstrap_step": "87",
        "schema": f"ha_{domain}_devices.schema.json",
        "required": [],
        "kind": "device",
        "poll_floor_s": port.service.poll_floor_s,
        "polling": {"interval": {"default_s": 3600, "targets": ["coordinator:*"]}},
        "ha_port": {
            "domain": domain,
            "title": port.service.title,
            "description": port.service.description,
        },
    }


def _copy_port(tmp_path: Path, domain: str) -> Path:
    src = ROOT / "ports" / domain
    dst = tmp_path / domain
    dst.mkdir()
    for name in ("port.json", "devices.schema.json", "service.json"):
        shutil.copyfile(src / name, dst / name)
    return dst


def test_missing_service_json_raises_config_error(tmp_path):
    port_dir = _copy_port(tmp_path, "nordpool")
    (port_dir / "service.json").unlink()
    with pytest.raises(ConfigError) as excinfo:
        load_port(port_dir / "port.json")
    assert "service.json" in str(excinfo.value)


def test_service_json_without_english_raises_config_error(tmp_path):
    port_dir = _copy_port(tmp_path, "nordpool")
    service = json.loads((port_dir / "service.json").read_text(encoding="utf-8"))
    del service["title"]["en"]
    (port_dir / "service.json").write_text(json.dumps(service), encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_port(port_dir / "port.json")
    assert "service.json" in str(excinfo.value)
    assert "en" in str(excinfo.value)


def test_manifest_without_polling_has_no_polling_field(tmp_path):
    port_dir = _copy_port(tmp_path, "nordpool")
    service = json.loads((port_dir / "service.json").read_text(encoding="utf-8"))
    del service["polling"]
    (port_dir / "service.json").write_text(json.dumps(service), encoding="utf-8")
    port = load_port(port_dir / "port.json")
    assert port.service.polling is None
    assert "polling" not in energy_node_manifest(port)


def test_polling_below_the_floor_raises_config_error(tmp_path):
    port_dir = _copy_port(tmp_path, "nordpool")
    service = json.loads((port_dir / "service.json").read_text(encoding="utf-8"))
    service["polling"]["interval"]["default_s"] = 899
    (port_dir / "service.json").write_text(json.dumps(service), encoding="utf-8")
    with pytest.raises(ConfigError, match="service.json.*default_s.*900"):
        load_port(port_dir / "port.json")
