"""Expert mode: build any Home Assistant integration as an unsigned port.

``components`` lists the domains of the pinned Home Assistant wheel. ``run``
builds one domain into a directory the installer copies from. Nothing here
signs, publishes or touches the catalog.

The layer modules ``energy_node_common.ha.surface`` and ``report`` are imported
at run time and never pinned here. The smoke test runs as a subprocess of the
installed layer.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from ha_ports_builder.config import (
    ConfigError,
    HaPin,
    LayerPin,
    Port,
    Rules,
    ServiceInfo,
    load_ha,
    load_layer,
    load_rules,
)
from ha_ports_builder.deps import MissingWheel, download_wheels
from ha_ports_builder.fetch import FetchError, _urlopen
from ha_ports_builder.ha_packages import extra_requirements
from ha_ports_builder.hints import apply_labels, load_strings, scan_entry_keys
from ha_ports_builder.polling_hint import polling_hint
from ha_ports_builder.remote_zip import extract_component_remote, list_components
from ha_ports_builder.rewrite import apply_rules
from ha_ports_builder.service import energy_node_manifest
from ha_ports_builder.wheel import WheelError, build_port_wheel, port_version

ARCHES = ("arm64", "amd64")
PORT_FORMAT = 1
PORT_REQUIRES_PYTHON = ">=3.13"
PRETEST_MIN = (3, 13)
REVISION = 0
POLL_FLOOR_S = 60
DEVICES_SCHEMA = {"type": "array", "items": {"type": "object"}}
DESCRIPTION = {"de": "Expertenmodus, nicht signiert", "en": "Expert mode, not signed"}
HACS_DESCRIPTION = {"de": "HACS, experimentell, nicht signiert", "en": "HACS, experimental, not signed"}
EXTRA_REQUIREMENTS = ("aiohttp",)
# Packages the installer already provides on the node. They never enter a port.
BASE_PACKAGES = ("energy-node-common", "paho-mqtt")
# Discovery keys that need hardware next to the node.
HARDWARE_DISCOVERY_KEYS = ("bluetooth", "usb")
UNSUPPORTED_INTEGRATION_TYPES = ("hardware", "system")
# Home Assistant integrations a port may depend on (plan decision 3).
ALLOWED_DEPENDENCIES: frozenset[str] = frozenset({"http", "network", "zone"})
ISSUE_ERROR_CHARS = 1500

BUILDER_VERSION = "dev"
try:
    BUILDER_VERSION = importlib.metadata.version("ha-ports-builder")
except importlib.metadata.PackageNotFoundError:  # running from a checkout
    pass

STATUS_EXIT = {"ok": 0, "failed": 1, "rejected": 2}


def make_report(
    status: str,
    domain: str,
    *,
    reason: str | None = None,
    detail: str = "",
    warnings: list[str] | None = None,
    missing: list[str] | None = None,
    pretest: str = "skipped",
    issue: str | None = None,
    port_dir: str | None = None,
    devices_hint: dict | None = None,
    polling_hint: dict | None = None,
) -> dict:
    """The report the installer reads, see the contract in the energy-node specification."""
    return {
        "status": status,
        "domain": domain,
        "reason": reason,
        "detail": detail,
        "warnings": list(warnings or []),
        "missing_names": list(missing or []),
        "pretest": pretest,
        "issue_url": issue,
        "port_dir": port_dir,
        "devices_hint": devices_hint,
        "polling_hint": polling_hint,
    }


def curated_domains(root: Path) -> set[str]:
    """Domains shipped by the release: every port under ports/ plus curated.json."""
    root = Path(root)
    found: set[str] = set()
    ports = root / "ports"
    if ports.is_dir():
        found.update(p.name for p in ports.iterdir() if (p / "port.json").is_file())
    curated = root / "curated.json"
    if curated.is_file():
        try:
            data = json.loads(curated.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{curated}: invalid JSON: {exc}") from exc
        if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
            raise ConfigError(f"{curated}: must be a JSON list of domain names")
        found.update(data)
    return found


def components(root: Path, opener=_urlopen) -> list[dict]:
    """All domains of the pinned Home Assistant wheel with their curated flag."""
    root = Path(root)
    ha = load_ha(root / "ha.json")
    curated = curated_domains(root)
    return [
        {"domain": domain, "curated": domain in curated}
        for domain in list_components(ha, opener=opener)
    ]


def _missing_names(path: Path) -> list[str]:
    from energy_node_common.ha.surface import missing_names_in_dir

    return missing_names_in_dir(path)


def _issue_url(domain: str, ha_version: str, python_version: str, missing: list[str], error: str) -> str:
    from energy_node_common.ha.report import issue_url

    return issue_url(domain, ha_version, python_version, missing, error)


def _devices_hint(component: Path) -> dict:
    """Config entry keys of the unwritten component. A scan error never fails the build."""
    try:
        keys, warnings = scan_entry_keys(component)
        keys = apply_labels(keys, load_strings(component))
        return {"keys": [asdict(key) for key in keys], "warnings": warnings}
    except Exception:
        return {"keys": [], "warnings": ["scan_failed"]}


def _polling_hint(component: Path) -> dict | None:
    """Requests that can follow config.json. A scan error never fails the build."""
    try:
        keys, _ = scan_entry_keys(component)
        return polling_hint(component, keys, POLL_FLOOR_S)
    except Exception:
        return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _without_base(requirements: list[str]) -> list[str]:
    kept = []
    for requirement in requirements:
        name = re.split(r"[\s<>=!~\[;@(]", requirement.strip(), maxsplit=1)[0]
        if _normalize(name) not in BASE_PACKAGES:
            kept.append(requirement)
    return kept


def _read_manifest(component: Path) -> dict:
    manifest = Path(component) / "manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FetchError(f"cannot read {manifest}: {exc}") from exc
    if not isinstance(data, dict):
        raise FetchError(f"{manifest}: top level must be a JSON object")
    return data


def _check_manifest(manifest: dict) -> tuple[str, str] | None:
    """Return (reason, detail) when the integration must be rejected, else None."""
    hardware = [key for key in HARDWARE_DISCOVERY_KEYS if key in manifest]
    if hardware:
        return "HARDWARE_DISCOVERY", "manifest keys: " + ", ".join(hardware)
    integration_type = manifest.get("integration_type")
    if integration_type in UNSUPPORTED_INTEGRATION_TYPES:
        return "UNSUPPORTED_TYPE", f"integration_type: {integration_type}"
    # after_dependencies only orders the setup in Home Assistant when the other
    # integration is there, so it never rejects. See _warnings.
    outside = [
        dep for dep in manifest.get("dependencies", []) if dep not in ALLOWED_DEPENDENCIES
    ]
    if outside:
        return "DEPENDENCIES", "dependencies outside the allowlist: " + ", ".join(outside)
    return None


def _warnings(manifest: dict) -> list[str]:
    warnings = []
    iot_class = str(manifest.get("iot_class", ""))
    if "push" in iot_class:
        warnings.append(f"iot_class {iot_class}: push updates are not used by energy-node")
    optional = [
        str(dep) for dep in manifest.get("after_dependencies", []) if dep not in ALLOWED_DEPENDENCIES
    ]
    if optional:
        warnings.append(
            f"OPTIONAL_DEPENDENCIES: {', '.join(optional)} is not available on the node, "
            "the integration runs without it"
        )
    return warnings


def _pretest(domain: str, port_wheel: Path, requirements: list[str], runner) -> tuple[bool, str]:
    """Install the port on this machine and run the static smoke test."""
    python = sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "site"
        install_port = [
            python, "-m", "pip", "install", "--no-deps",
            "--target", str(target), str(port_wheel),
        ]
        result = runner(install_port, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            return False, f"pip install of the port failed: {result.stderr}"[-ISSUE_ERROR_CHARS:]
        deps = _without_base(requirements)
        if deps:
            install_deps = [python, "-m", "pip", "install", "--target", str(target), *deps]
            result = runner(install_deps, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                return False, f"pip install of the dependencies failed: {result.stderr}"[-ISSUE_ERROR_CHARS:]
        path = os.pathsep.join(filter(None, [str(target), os.environ.get("PYTHONPATH", "")]))
        smoke = [
            python, "-m", "energy_node_common.ha.smoke", domain,
            "--static-only", "--package", f"energy_node_ha_{domain}",
        ]
        result = runner(
            smoke, capture_output=True, text=True, check=False,
            env={**os.environ, "PYTHONPATH": path},
        )
        if result.returncode != 0:
            output = f"{result.stdout or ''}{result.stderr or ''}"
            return False, output[-ISSUE_ERROR_CHARS:]
    return True, ""


@dataclass
class Staged:
    """A port built into a staging folder. The folder holds the wheel, deps and port.json."""

    wheel: Path
    requirements: list[str]


def _hacs_version(source: dict) -> str:
    """HACS ports are versioned by their pinned commit, they are not HA releases."""
    return f"0.0.0+hacs.{source['commit'][:12]}"


def stage_port(
    component: Path,
    manifest: dict,
    domain: str,
    *,
    ha: HaPin,
    rules: Rules,
    layer: LayerPin,
    arch: str,
    stage: Path,
    runner=subprocess.run,
    cache: Path | None = None,
    warnings: list[str] | None = None,
    source: dict | None = None,
) -> Staged | dict:
    """Rewrite, check, build and download one integration into ``stage``.

    The steps are shared by expert ports and HACS ports. Returns a failed or
    rejected report, or a Staged port. The caller publishes the stage only
    after every later step has succeeded.
    """
    warnings = list(warnings or [])
    stage = Path(stage)
    with tempfile.TemporaryDirectory() as tmp:
        rewritten = Path(tmp) / "rewritten"
        rewrite = apply_rules(
            component, rewritten, rules, ha_version=ha.version, domain=domain, source=source
        )
        if rewrite.problems:
            return make_report(
                "failed", domain, reason="REWRITE", detail="\n".join(rewrite.problems),
                warnings=warnings,
            )

        if not any(rewritten.rglob("*.py")):
            return make_report(
                "rejected", domain, reason="NO_CODE",
                detail="the integration has no Python files to run", warnings=warnings,
            )

        missing = _missing_names(rewritten)
        if missing:
            error = "missing names: " + ", ".join(missing)
            return make_report(
                "failed", domain, reason="MISSING_NAMES", detail=error, warnings=warnings,
                missing=missing,
            )

        requirements = list(manifest.get("requirements", []))
        if source is not None:
            # HACS ports only. They install into their own folder, so an added
            # package cannot replace a system package.
            requirements += extra_requirements(rewritten, requirements)
        title = str(manifest.get("name") or domain)
        description = dict(HACS_DESCRIPTION if source else DESCRIPTION)
        port = Port(
            domain=domain,
            revision=REVISION,
            requires_python=PORT_REQUIRES_PYTHON,
            extra_requirements=(),
            smoke_record={},
            schema=DEVICES_SCHEMA,
            service=ServiceInfo(
                title={"de": title, "en": title},
                description=description,
                poll_floor_s=POLL_FLOOR_S,
            ),
        )
        version = _hacs_version(source) if source else port_version(ha, port)
        try:
            wheel = build_port_wheel(
                rewritten, port, ha, layer, requirements, stage, version=version
            )
        except WheelError as exc:
            return make_report("failed", domain, reason="BUILD", detail=str(exc), warnings=warnings)

        download_reqs = _without_base([*requirements, *EXTRA_REQUIREMENTS])
        try:
            deps = download_wheels(
                download_reqs, arch, stage, runner=runner,
                cache_dir=(cache / "pip") if cache else None,
            )
        except MissingWheel as exc:
            pip_output = exc.output[-ISSUE_ERROR_CHARS:]
            return make_report(
                "failed", domain, reason=f"NO_WHEEL {exc.package}",
                detail=pip_output or f"no finished {arch} wheel for {exc.package}",
                warnings=warnings,
            )
        except RuntimeError as exc:
            return make_report("failed", domain, reason="DOWNLOAD", detail=str(exc), warnings=warnings)

    port_json = {
        "format": PORT_FORMAT,
        "expert": True,
        "domain": domain,
        "version": version,
        "ha_version": ha.version,
        "requires_python": PORT_REQUIRES_PYTHON,
        "layer_min": layer.layer_min,
        "wheel": {"filename": wheel.name, "sha256": _sha256(wheel)},
        "deps": [
            {"filename": dep.name, "sha256": _sha256(dep)}
            for dep in sorted(deps, key=lambda path: path.name)
        ],
        "manifest": energy_node_manifest(port, expert=True, hacs=source is not None),
        "built": {
            "python": platform.python_version(),
            "builder": BUILDER_VERSION,
            "arch": arch,
        },
    }
    if source is not None:
        port_json["source"] = dict(source)
    (stage / "port.json").write_text(json.dumps(port_json, indent=2) + "\n", encoding="utf-8")
    return Staged(wheel=wheel, requirements=requirements)


def publish(stage: Path, out: Path) -> None:
    """Move every staged file into ``out``."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for item in sorted(Path(stage).iterdir()):
        shutil.move(str(item), str(out / item.name))


def _run(
    domain: str,
    *,
    root: Path,
    arch: str,
    out: Path,
    cache: Path | None = None,
    pretest: bool = True,
    opener=_urlopen,
    runner=subprocess.run,
    python_version: tuple[int, int] | None = None,
    fetch=None,
) -> dict:
    """Build ``domain`` as an unsigned expert port into ``out`` and return the report.

    ``python_version`` and ``fetch`` are seams for tests. Without them the host
    Python and the range-reading fetch are used.
    """
    if arch not in ARCHES:
        raise ValueError(f"unsupported arch: {arch}")
    root = Path(root)
    out = Path(out)
    host_python = tuple(python_version or sys.version_info[:2])
    host_version = platform.python_version()
    if fetch is None:
        def fetch(pin, name, dest):
            return extract_component_remote(pin, name, dest, opener=opener)

    try:
        ha: HaPin = load_ha(root / "ha.json")
        rules = load_rules(root / "rules.json")
        layer: LayerPin = load_layer(root / "layer.json")
        if domain in curated_domains(root):
            return make_report(
                "rejected", domain, reason="CURATED",
                detail=f"{domain} is curated and built by the release",
            )
    except ConfigError as exc:
        return make_report("failed", domain, reason="CONFIG", detail=str(exc))

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        try:
            component = fetch(ha, domain, work / "extract")
            manifest = _read_manifest(component)
        except FetchError as exc:
            if "HA_COMPONENT_UNKNOWN" in str(exc):
                return make_report("rejected", domain, reason="UNKNOWN_DOMAIN", detail=str(exc))
            return make_report("failed", domain, reason="FETCH", detail=str(exc))

        rejection = _check_manifest(manifest)
        if rejection is not None:
            return make_report(
                "rejected", domain, reason=rejection[0], detail=rejection[1],
            )
        warnings = _warnings(manifest)
        devices_hint = _devices_hint(component)
        polling = _polling_hint(component)

        stage = work / "port"
        stage.mkdir()
        staged = stage_port(
            component, manifest, domain, ha=ha, rules=rules, layer=layer, arch=arch,
            stage=stage, runner=runner, cache=cache, warnings=warnings,
        )
        if isinstance(staged, dict):
            return staged

        pretest_status = "skipped"
        if pretest and host_python >= PRETEST_MIN:
            ok, detail = _pretest(domain, staged.wheel, staged.requirements, runner)
            if not ok:
                return make_report(
                    "failed", domain, reason="PRETEST", detail=detail, warnings=warnings,
                    pretest="failed",
                    issue=_issue_url(domain, ha.version, host_version, [], detail),
                )
            pretest_status = "ok"
        publish(stage, out)

    (out / "devices_hint.json").write_text(json.dumps(devices_hint, indent=2) + "\n", encoding="utf-8")
    return make_report(
        "ok", domain, warnings=warnings, pretest=pretest_status, port_dir=str(out),
        devices_hint=devices_hint, polling_hint=polling,
    )


# Reasons that get no issue draft: a curated domain is built by the release, an unknown
# domain does not exist in the pinned Home Assistant release.
NO_ISSUE_REASONS = frozenset({"CURATED", "UNKNOWN_DOMAIN"})


def _ha_version_hint(root: Path) -> str:
    try:
        return load_ha(Path(root) / "ha.json").version
    except (ConfigError, OSError):
        return "unknown"


def with_issue(report: dict, domain: str, root: Path) -> dict:
    """Attach a prefilled issue draft to every failed or rejected report that lacks one."""
    if report["status"] == "ok" or report["issue_url"] is not None:
        return report
    if report["reason"] in NO_ISSUE_REASONS:
        return report
    error = f"{report['reason']}\n{report['detail']}"
    report["issue_url"] = _issue_url(
        domain, _ha_version_hint(root), platform.python_version(), report["missing_names"], error
    )
    return report


def run(domain: str, *, root: Path, arch: str, out: Path, **options) -> dict:
    """Build ``domain`` and return the report. Every unexpected error becomes INTERNAL."""
    root = Path(root)
    try:
        report = _run(domain, root=root, arch=arch, out=out, **options)
    except Exception as exc:  # the report is always returned, never a traceback
        report = make_report(
            "failed", domain, reason="INTERNAL", detail=f"{type(exc).__name__}: {exc}"
        )
    return with_issue(report, domain, root)
