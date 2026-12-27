"""Command line interface: python -m ha_ports_builder build [--all | <domain> ...]."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from ha_ports_builder import expert, hacs
from ha_ports_builder.catalog import CatalogEntry, make_catalog, write_catalog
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
from ha_ports_builder.deps import ARCHES, DepWheel, MissingHash, MissingWheel, resolve
from ha_ports_builder.polling import coordinator_names
from ha_ports_builder.polling_hint import scan_coordinators
from ha_ports_builder.rewrite import apply_rules
from ha_ports_builder.service import energy_node_manifest
from ha_ports_builder.sign import sign_file, verify_file
from ha_ports_builder.wheel import REPO_ROOT, WheelError, build_port_wheel, port_version

PUBLIC_KEY = REPO_ROOT / "keys" / "ports_signing_key.pub.pem"
DATA_DIR = Path(__file__).resolve().parent / "data"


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
            if port.service.polling is not None:
                known = {c.name for c in scan_coordinators(component)}
                missing = sorted(coordinator_names(port.service.polling) - known)
                if missing:
                    errors.append(
                        f"{port.domain}: polling names coordinators that are not in the code: "
                        + ", ".join(missing)
                    )
                    return None
            ha_requirements = read_requirements(component)
            arches: dict[str, list[DepWheel]] = {}
            try:
                for arch in ARCHES:
                    try:
                        arches[arch] = resolve(
                            [*ha_requirements, *port.extra_requirements], arch
                        )
                    except MissingWheel as exc:
                        print(
                            f"warning: {port.domain} has no {arch} wheel for {exc.package}, "
                            f"{arch} is left out",
                            file=sys.stderr,
                        )
            except MissingHash as exc:
                errors.append(f"{port.domain}: {exc}")
                return None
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
        manifest=energy_node_manifest(port),
        schema=port.schema,
        arches=arches,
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

    builder = None
    if args.builder:
        builder_wheel = Path(args.builder)
        if not builder_wheel.is_file():
            print(f"error: builder wheel {builder_wheel} does not exist", file=sys.stderr)
            return 2
        # ha_ports_builder-<version>-py3-none-any.whl
        builder = {"wheel_path": builder_wheel, "version": builder_wheel.name.split("-")[1]}

    out.mkdir(parents=True, exist_ok=True)
    catalog = make_catalog(entries, ha, layer, tag=args.tag, repo=args.repo, builder=builder)
    write_catalog(catalog, out / "catalog.json")
    print(f"wrote {out / 'catalog.json'}")
    return 0


def _sign(args: argparse.Namespace) -> int:
    catalog = Path(args.catalog)
    sig = sign_file(catalog, Path(args.key))
    if not verify_file(catalog, sig, PUBLIC_KEY):
        print(
            f"error: {sig.name} does not verify against {PUBLIC_KEY}",
            file=sys.stderr,
        )
        return 1
    print(f"signed {catalog} and verified it against the repo key")
    return 0


def _cmd_components(args: argparse.Namespace) -> int:
    try:
        rows = expert.components(Path(args.root))
    except (ConfigError, FetchError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    for row in rows:
        print(f"{row['domain']}  curated" if row["curated"] else row["domain"])
    return 0


def _cmd_expert(args: argparse.Namespace) -> int:
    report_path = Path(args.report)
    try:
        report = expert.run(
            args.domain,
            root=Path(args.root),
            arch=args.arch,
            out=Path(args.out),
            cache=Path(args.cache) if args.cache else None,
            pretest=not args.no_pretest,
        )
    except Exception as exc:  # the report is always written, even for unexpected errors
        report = expert.with_issue(expert.make_report(
            "failed", args.domain, reason="INTERNAL", detail=f"{type(exc).__name__}: {exc}"
        ), args.domain, Path(args.root))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    reason = f" {report['reason']}" if report["reason"] else ""
    print(f"{report['status']}: {args.domain}{reason}")
    return expert.STATUS_EXIT[report["status"]]


def _cmd_hacs(args: argparse.Namespace) -> int:
    report_path = Path(args.report)
    report = hacs.run(
        args.repo,
        root=Path(args.root),
        arch=args.arch,
        out=Path(args.out),
        ref=args.ref,
        domain=args.domain,
        cache=Path(args.cache) if args.cache else None,
        listed=args.listed,
        token=os.environ.get("GITHUB_TOKEN") or None,
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    reason = f" {report['reason']}" if report["reason"] else ""
    print(f"{report['status']}: {report['domain'] or args.repo}{reason}")
    return expert.STATUS_EXIT[report["status"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ha_ports_builder")
    parser.add_argument(
        "--root",
        default=None,
        help="directory with ha.json, rules.json, layer.json and ports/ "
        "(default: the current directory when it holds ha.json, else the built-in data directory)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="build the port wheels and dist/catalog.json")
    build.add_argument("domains", nargs="*", metavar="domain")
    build.add_argument("--all", action="store_true", help="build every port under ports/")
    build.add_argument("--out", default="dist")
    build.add_argument("--cache", default=".cache")
    build.add_argument("--tag", default="dev", help="release tag the wheels are published under")
    build.add_argument(
        "--repo",
        default="https://github.com/Developer-Simon/energy-node-ha-ports",
        help="repository the wheels are downloaded from",
    )
    build.add_argument(
        "--builder",
        help="builder wheel built for the same release, listed as the catalog's builder field",
    )
    sign = commands.add_parser("sign", help="sign a catalog and check it against the repo key")
    sign.add_argument("catalog")
    sign.add_argument("--key", required=True, help="PEM private key (ed25519)")
    components = commands.add_parser("components", help="list the Home Assistant domains and curated ones")
    components.add_argument("--json", action="store_true", help="print a JSON list")
    expert_cmd = commands.add_parser(
        "expert", help="build one integration as an unsigned expert-mode port"
    )
    expert_cmd.add_argument("domain")
    expert_cmd.add_argument("--arch", required=True, choices=expert.ARCHES)
    expert_cmd.add_argument("--out", required=True, help="directory the port is written to")
    expert_cmd.add_argument("--report", required=True, help="JSON report file, always written")
    expert_cmd.add_argument("--cache", help="cache directory for pip downloads")
    expert_cmd.add_argument("--no-pretest", action="store_true", help="skip the static smoke test")
    hacs_cmd = commands.add_parser(
        "hacs", help="build one HACS custom integration as an unsigned local port, never run here"
    )
    hacs_cmd.add_argument("repo", help="GitHub repository, owner/name or its URL")
    hacs_cmd.add_argument("--arch", required=True, choices=expert.ARCHES)
    hacs_cmd.add_argument("--out", required=True, help="directory the port is written to")
    hacs_cmd.add_argument("--report", required=True, help="JSON report file, always written")
    hacs_cmd.add_argument("--ref", help="tag or commit to build instead of the latest release")
    hacs_cmd.add_argument("--domain", help="domain to build when the repository holds several")
    hacs_cmd.add_argument("--cache", help="cache directory for pip downloads")
    listing = hacs_cmd.add_mutually_exclusive_group()
    listing.add_argument("--listed", dest="listed", action="store_true",
                         help="the repository is in the HACS default list")
    listing.add_argument("--not-listed", dest="listed", action="store_false",
                         help="the repository is not in the HACS default list (default)")
    hacs_cmd.set_defaults(listed=False)
    args = parser.parse_args(argv)
    if args.root is None:
        args.root = "." if (Path(".") / "ha.json").is_file() else str(DATA_DIR)
    if args.command == "sign":
        return _sign(args)
    if args.command == "components":
        return _cmd_components(args)
    if args.command == "expert":
        return _cmd_expert(args)
    if args.command == "hacs":
        return _cmd_hacs(args)
    if args.all and args.domains:
        print("error: use either --all or domain names, not both", file=sys.stderr)
        return 2
    return _build(args)


if __name__ == "__main__":
    sys.exit(main())
