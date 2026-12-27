"""Load and validate the pinned configuration files of the ports repository."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ha_ports_builder.polling import validate_polling


class ConfigError(Exception):
    """A configuration file is missing a field or holds an invalid value."""


@dataclass(frozen=True)
class Rules:
    import_from: str
    import_to: str
    future_annotations: bool
    drop_files: tuple[str, ...]
    stubs: dict[str, str]
    header: str
    import_module: bool
    self_import: str
    header_hacs: str


@dataclass(frozen=True)
class HaPin:
    version: str
    sha256: str


@dataclass(frozen=True)
class LayerPin:
    repo: str
    ref: str
    layer_min: str

    @property
    def requirement(self) -> str:
        return (
            f"energy-node-common[ha] @ git+{self.repo}@{self.ref}"
            "#subdirectory=libs/energy_node_common"
        )


@dataclass(frozen=True)
class ServiceInfo:
    title: dict[str, str]
    description: dict[str, str]
    poll_floor_s: int
    polling: dict | None = None


@dataclass(frozen=True)
class Port:
    domain: str
    revision: int
    requires_python: str
    extra_requirements: tuple[str, ...]
    smoke_record: dict
    schema: dict
    service: ServiceInfo


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read file: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a JSON object")
    return data


def _field(data: dict[str, Any], path: Path, name: str, kind: type) -> Any:
    if name not in data:
        raise ConfigError(f"{path}: missing field '{name}'")
    value = data[name]
    if kind is int and isinstance(value, bool):
        raise ConfigError(f"{path}: field '{name}' must be {kind.__name__}")
    if not isinstance(value, kind):
        raise ConfigError(f"{path}: field '{name}' must be {kind.__name__}")
    return value


def _str_list(data: dict[str, Any], path: Path, name: str) -> tuple[str, ...]:
    value = _field(data, path, name, list)
    if not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{path}: field '{name}' must be a list of strings")
    return tuple(value)


def load_rules(path: Path) -> Rules:
    path = Path(path)
    data = _load_json(path)
    stubs = _field(data, path, "stubs", dict)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in stubs.items()):
        raise ConfigError(f"{path}: field 'stubs' must map strings to strings")
    return Rules(
        import_from=_field(data, path, "import_from", str),
        import_to=_field(data, path, "import_to", str),
        future_annotations=_field(data, path, "future_annotations", bool),
        drop_files=_str_list(data, path, "drop_files"),
        stubs=dict(stubs),
        header=_field(data, path, "header", str),
        import_module=_field(data, path, "import_module", bool),
        self_import=_field(data, path, "self_import", str),
        header_hacs=_field(data, path, "header_hacs", str),
    )


def load_ha(path: Path) -> HaPin:
    path = Path(path)
    data = _load_json(path)
    return HaPin(
        version=_field(data, path, "version", str),
        sha256=_field(data, path, "sha256", str),
    )


def load_layer(path: Path) -> LayerPin:
    path = Path(path)
    data = _load_json(path)
    return LayerPin(
        repo=_field(data, path, "repo", str),
        ref=_field(data, path, "ref", str),
        layer_min=_field(data, path, "layer_min", str),
    )


def _translated(data: dict[str, Any], path: Path, name: str) -> dict[str, str]:
    value = _field(data, path, name, dict)
    for lang in ("de", "en"):
        if lang not in value:
            raise ConfigError(f"{path}: field '{name}' is missing language '{lang}'")
        if not isinstance(value[lang], str):
            raise ConfigError(f"{path}: field '{name}.{lang}' must be str")
    return dict(value)


def load_service(path: Path) -> ServiceInfo:
    path = Path(path)
    data = _load_json(path)
    poll_floor_s = _field(data, path, "poll_floor_s", int)
    polling = None
    if "polling" in data:
        try:
            polling = validate_polling(data["polling"], poll_floor_s)
        except ValueError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    return ServiceInfo(
        title=_translated(data, path, "title"),
        description=_translated(data, path, "description"),
        poll_floor_s=poll_floor_s,
        polling=polling,
    )


def load_port(path: Path) -> Port:
    path = Path(path)
    data = _load_json(path)
    port_dir = path.parent
    return Port(
        domain=_field(data, path, "domain", str),
        revision=_field(data, path, "revision", int),
        requires_python=_field(data, path, "requires_python", str),
        extra_requirements=_str_list(data, path, "extra_requirements"),
        smoke_record=_field(data, path, "smoke_record", dict),
        schema=_load_json(port_dir / "devices.schema.json"),
        service=load_service(port_dir / "service.json"),
    )
