"""Build one installable wheel per port from a rewritten Home Assistant component."""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ha_ports_builder.config import HaPin, LayerPin, Port
from ha_ports_builder.service import energy_node_manifest

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"


class WheelError(Exception):
    """The port wheel could not be built."""


def port_version(ha: HaPin, port: Port) -> str:
    return f"{ha.version}.post{port.revision}"


def _legal_source(name: str) -> Path:
    """NOTICE or LICENSE from the repository root, or the copy shipped in the package."""
    for candidate in (REPO_ROOT / name, DATA_DIR / name):
        if candidate.is_file():
            return candidate
    raise WheelError(f"{name} is neither in the repository root nor in the package data")


def _dist_name(domain: str) -> str:
    return f"energy-node-ha-{domain.replace('_', '-')}"


def _import_name(domain: str) -> str:
    return f"energy_node_ha_{domain}"


def _toml_list(items: list[str]) -> str:
    return "[" + ", ".join(json.dumps(item) for item in items) + "]"


def _packages(package_dir: Path, import_name: str) -> list[str]:
    packages = [import_name]
    for init in sorted(package_dir.rglob("__init__.py")):
        rel = init.parent.relative_to(package_dir)
        if rel.parts:
            packages.append(".".join([import_name, *rel.parts]))
    return packages


def _pyproject(
    dist: str,
    version: str,
    port: Port,
    ha: HaPin,
    layer: LayerPin,
    requirements: list[str],
    packages: list[str],
) -> str:
    dependencies = [
        *requirements,
        *port.extra_requirements,
        f"energy-node-common[ha]>={layer.layer_min}",
    ]
    package_data = {
        package: ["*.json", "translations/*.json", "NOTICE", "LICENSE"]
        for package in packages
    }
    lines = [
        "[build-system]",
        'requires = ["setuptools", "wheel"]',
        'build-backend = "setuptools.build_meta"',
        "",
        "[project]",
        f"name = {json.dumps(dist)}",
        f"version = {json.dumps(version)}",
        f"description = {json.dumps(f'Home Assistant {ha.version} {port.domain} port for energy-node.')}",
        f"requires-python = {json.dumps(port.requires_python)}",
        f"dependencies = {_toml_list(dependencies)}",
        f"license = {json.dumps('Apache-2.0')}",
        "",
        "[tool.setuptools]",
        f"packages = {_toml_list(packages)}",
        "",
        "[tool.setuptools.package-data]",
    ]
    for package, patterns in package_data.items():
        lines.append(f"{json.dumps(package)} = {_toml_list(patterns)}")
    return "\n".join(lines) + "\n"


def build_port_wheel(
    rewritten: Path,
    port: Port,
    ha: HaPin,
    layer: LayerPin,
    requirements: list[str],
    out_dir: Path,
    version: str | None = None,
) -> Path:
    """Build the port wheel into out_dir and return its path.

    ``version`` overrides the default version of the port, used for HACS sources.
    """
    rewritten = Path(rewritten)
    out_dir = Path(out_dir)
    version = version or port_version(ha, port)
    dist = _dist_name(port.domain)
    import_name = _import_name(port.domain)
    wheel_name = f"{import_name}-{version}-py3-none-any.whl"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        build_dir = Path(tmp)
        package_dir = build_dir / import_name
        shutil.copytree(rewritten, package_dir)
        shutil.copyfile(_legal_source("NOTICE"), package_dir / "NOTICE")
        shutil.copyfile(_legal_source("LICENSE"), package_dir / "LICENSE")
        port_data = {
            key: value
            for key, value in dataclasses.asdict(port).items()
            if key not in ("schema", "service")
        }
        (package_dir / "port.json").write_text(
            json.dumps(port_data, indent=2) + "\n",
            encoding="utf-8",
        )
        (package_dir / "devices.schema.json").write_text(
            json.dumps(port.schema, indent=2) + "\n", encoding="utf-8"
        )
        (package_dir / "service.json").write_text(
            json.dumps(dataclasses.asdict(port.service), indent=2) + "\n",
            encoding="utf-8",
        )
        (package_dir / "energy_node_manifest.json").write_text(
            json.dumps(energy_node_manifest(port), indent=2) + "\n",
            encoding="utf-8",
        )
        packages = _packages(package_dir, import_name)
        (build_dir / "pyproject.toml").write_text(
            _pyproject(dist, version, port, ha, layer, requirements, packages),
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                str(build_dir),
                "--no-deps",
                "--no-build-isolation",
                "-w",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
        )
    if result.returncode != 0:
        raise WheelError(
            f"pip wheel failed for {dist} {version} (exit {result.returncode}):\n"
            f"{result.stderr}"
        )
    wheel = out_dir / wheel_name
    if not wheel.exists():
        raise WheelError(f"expected wheel {wheel_name} was not produced in {out_dir}")
    return wheel
