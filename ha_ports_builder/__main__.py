"""Command line interface: python -m ha_ports_builder build [--all | <domain> ...]."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from ha_ports_builder.catalog import CatalogEntry, make_catalog
from ha_ports_builder.config import (
    ConfigError,
    HaPin,
    LayerPin,
    Port,
    Rules,
    load_ha,
    load_layer,
    load_port,
    load_rules,
)
from ha_ports_builder.fetch import (
    FetchError,
    download_ha_wheel,
    extract_component,
    read_requirements,
)
from ha_ports_builder.rewrite import apply_rules
from ha_ports_builder.wheel import WheelError, build_port_wheel, port_version


def _discover(root: Path) -> list[str]:
    ports_dir = root / "ports"
    if not ports_dir.is_dir():
        return []
    return sorted(p.name for p in ports_dir.iterdir() if (p / "port.json").is_file())


def _package_name(domain: str) -> str:
    return f"energy-node-ha-{domain.replace('_', '-')}"


def _build_port(
    port: Port,
    wheel: Path,
    ha: HaPin,
    rules: Rules,
    layer: LayerPin,
    out: Path,
    errors: list[str],
) -> CatalogEntry | None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        try:
            component = extract_component(wheel, port.domain, work / "extract")
            report = apply_rules(
                component,
                work / "rewritten",
                rules,
                ha_version=ha.version,
                domain=port.domain,
            )
            if report.problems:
                errors.extend(f"{port.domain}: {problem}" for problem in report.problems)
                return None
            ha_requirements = read_requirements(component)
            wheel_path = build_port_wheel(
                work / "rewritten", port, ha, layer, ha_requirements, out
            )
        except (FetchError, WheelError) as exc:
            errors.append(f"{port.domain}: {exc}")
            return None
    requirements = [
        *ha_requirements,
        *port.extra_requirements,
        f"energy-node-common[ha]>={layer.layer_min}",
    ]
    return CatalogEntry(
        domain=port.domain,
        package=_package_name(port.domain),
        version=port_version(ha, port),
        wheel_path=wheel_path,
        requires_python=port.requires_python,
        requirements=requirements,
    )


def _build(args: argparse.Namespace) -> int:
    root = Path(args.root)
    try:
        ha = load_ha(root / "ha.json")
        rules = load_rules(root / "rules.json")
        layer = load_layer(root / "layer.json")
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    domains = _discover(root) if args.all else list(args.domains)
    if not domains:
        print("error: no ports to build (give --all or a domain)", file=sys.stderr)
        return 2
    for domain in domains:
        if not (root / "ports" / domain / "port.json").is_file():
            print(f"error: unknown domain '{domain}'", file=sys.stderr)
            return 2

    try:
        ports = [load_port(root / "ports" / d / "port.json") for d in domains]
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = Path(args.out)
    try:
        wheel = download_ha_wheel(ha, Path(args.cache))
    except FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    errors: list[str] = []
    entries: list[CatalogEntry] = []
    for port in ports:
        entry = _build_port(port, wheel, ha, rules, layer, out, errors)
        if entry is not None:
            entries.append(entry)
            print(f"built {entry.wheel_path.name}")

    if errors:
        for message in errors:
            print(message, file=sys.stderr)
        return 1

    out.mkdir(parents=True, exist_ok=True)
    catalog = make_catalog(entries, ha, layer)
    (out / "catalog.json").write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {out / 'catalog.json'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ha_ports_builder")
    parser.add_argument("--root", default=".", help="directory with ha.json, rules.json, layer.json and ports/")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="build the port wheels and dist/catalog.json")
    build.add_argument("domains", nargs="*", metavar="domain")
    build.add_argument("--all", action="store_true", help="build every port under ports/")
    build.add_argument("--out", default="dist")
    build.add_argument("--cache", default=".cache")
    args = parser.parse_args(argv)
    if args.all and args.domains:
        print("error: use either --all or domain names, not both", file=sys.stderr)
        return 2
    return _build(args)


if __name__ == "__main__":
    sys.exit(main())
