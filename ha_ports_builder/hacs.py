"""HACS custom integrations: build one GitHub repository as an unsigned, local port.

The repository is untrusted. Its code is never imported or run here. The files
are read, rewritten, checked by name and packaged, and pip only downloads
finished wheels (``--only-binary``). The real smoke test runs later, sandboxed,
on the node.
"""

from __future__ import annotations

import json
import platform
import re
import subprocess
import tempfile
from pathlib import Path

from ha_ports_builder import expert
from ha_ports_builder.config import ConfigError, load_ha, load_layer, load_rules
from ha_ports_builder.fetch import FetchError, _urlopen
from ha_ports_builder.github_source import (
    Source,
    SourceError,
    fetch,
    parse_repo,
    resolve,
)

# Reasons that point at the layer and therefore get a bug report draft.
ISSUE_REASONS = frozenset({"REWRITE", "MISSING_NAMES", "NO_WHEEL", "BUILD"})
ISSUE_TITLE = "HACS: {repo} ({domain}) fails on layer for HA {ha_version}"
ISSUE_LABEL = "hacs"
# A plain PEP 508 name with optional extras and version specifier. No URL, no path,
# no marker and no option: pip must never fetch or build anything the user did not vet.
_REQUIREMENT_RE = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    r"(?:\[[A-Za-z0-9._,\s-]*\])?"
    r"(?:\s*(?:===|==|!=|~=|>=|<=|<|>)\s*[A-Za-z0-9.*+!_-]+"
    r"(?:\s*,\s*(?:===|==|!=|~=|>=|<=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?"
)


def _report(status: str, domain: str, **kwargs) -> dict:
    return expert.make_report(status, domain, **kwargs)


def _source_dict(source: Source, listed: bool) -> dict:
    return {
        "kind": "hacs",
        "repo": source.repo,
        "listed": listed,
        "ref": source.ref,
        "commit": source.commit,
        "release": source.release,
        "archive_sha256": None,
        "license": source.license,
    }


def _source_error(exc: SourceError, state: dict) -> dict:
    if exc.code == "MULTIPLE_DOMAINS":
        report = _report("rejected", state["domain"], reason=exc.code, detail=exc.detail)
        report["domains"] = list(exc.domains)
        return report
    return _report("failed", state["domain"], reason=exc.code, detail=exc.detail)


def _bad_requirements(requirements) -> list[str]:
    if not isinstance(requirements, list):
        return ["requirements is not a list"]
    return [
        str(item)
        for item in requirements
        if not (isinstance(item, str) and _REQUIREMENT_RE.fullmatch(item.strip()))
    ]


def _version_tuple(text) -> tuple[int, ...] | None:
    text = str(text).strip()
    if not re.fullmatch(r"\d+(?:\.\d+)*", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _warnings(root: Path, domain: str, manifest: dict, source: Source, ha_version: str, listed: bool) -> list[str]:
    warnings = list(expert._warnings(manifest))
    minimum = _version_tuple(source.hacs.get("homeassistant", ""))
    have = _version_tuple(ha_version)
    if minimum is not None and have is not None and minimum > have:
        warnings.append(
            f"HA_NEWER: hacs.json needs Home Assistant {source.hacs['homeassistant']}, "
            f"the builder uses {ha_version}"
        )
    if domain in expert.curated_domains(root):
        warnings.append(
            f"SHADOWS_CURATED: {domain} is also built by the release, "
            "the custom integration replaces that core domain"
        )
    if not source.release:
        warnings.append("NO_RELEASE: the repository has no release, the port follows the default branch")
    if not source.license:
        warnings.append("NO_LICENSE: no license given")
    if not listed:
        warnings.append("NOT_LISTED: the repository is not in the HACS default list")
    return warnings


def _issue_url(repo: str, domain: str, ha_version: str, missing: list[str], error: str) -> str:
    from energy_node_common.ha.report import issue_url

    title = ISSUE_TITLE.format(repo=repo, domain=domain, ha_version=ha_version)
    return issue_url(
        domain, ha_version, platform.python_version(), missing, error,
        title=title, label=ISSUE_LABEL,
    )


def _finish(report: dict, state: dict) -> dict:
    """Attach the source known so far and, for layer failures, the bug report draft."""
    report["source"] = dict(state["source"]) if state["source"] else None
    base_reason = (report["reason"] or "").split(" ", 1)[0]
    if (
        report["status"] != "ok"
        and report["issue_url"] is None
        and base_reason in ISSUE_REASONS
        and state["source"] is not None
    ):
        error = f"{report['reason']}\n{report['detail']}"
        report["issue_url"] = _issue_url(
            state["source"]["repo"], report["domain"], state["ha_version"],
            report["missing_names"], error,
        )
    return report


def _run(
    repo: str,
    *,
    root: Path,
    arch: str,
    out: Path,
    ref: str | None,
    domain: str | None,
    cache: Path | None,
    listed: bool,
    token: str | None,
    opener,
    runner,
    resolver,
    fetcher,
    state: dict,
) -> dict:
    try:
        ha = load_ha(root / "ha.json")
        rules = load_rules(root / "rules.json")
        layer = load_layer(root / "layer.json")
    except ConfigError as exc:
        return _report("failed", state["domain"], reason="CONFIG", detail=str(exc))
    state["ha_version"] = ha.version

    try:
        name = parse_repo(repo)
    except ValueError as exc:
        return _report("failed", state["domain"], reason="FETCH", detail=str(exc))

    try:
        source = resolver(name, ref, opener, token)
    except SourceError as exc:
        return _source_error(exc, state)
    state["source"] = _source_dict(source, listed)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        try:
            component, archive_sha = fetcher(source, work / "extract", domain=domain, opener=opener)
        except SourceError as exc:
            return _source_error(exc, state)
        state["source"]["archive_sha256"] = archive_sha
        found = component.name
        state["domain"] = found

        try:
            manifest = expert._read_manifest(component)
        except FetchError as exc:
            return _report("failed", found, reason="FETCH", detail=str(exc))

        rejection = expert._check_manifest(manifest)
        if rejection is not None:
            return _report("rejected", found, reason=rejection[0], detail=rejection[1])

        bad = _bad_requirements(manifest.get("requirements", []))
        if bad:
            return _report(
                "rejected", found, reason="REQUIREMENTS",
                detail="not a plain name with an optional version: " + ", ".join(bad),
            )

        try:
            warnings = _warnings(root, found, manifest, source, ha.version, listed)
        except ConfigError as exc:
            return _report("failed", found, reason="CONFIG", detail=str(exc))

        devices_hint = expert._devices_hint(component)
        polling = expert._polling_hint(component)
        stage = work / "port"
        stage.mkdir()
        staged = expert.stage_port(
            component, manifest, found, ha=ha, rules=rules, layer=layer, arch=arch,
            stage=stage, runner=runner, cache=cache, warnings=warnings,
            source=state["source"],
        )
        if isinstance(staged, dict):
            return staged
        expert.publish(stage, out)

    (out / "devices_hint.json").write_text(json.dumps(devices_hint, indent=2) + "\n", encoding="utf-8")
    return _report(
        "ok", found, warnings=warnings, port_dir=str(out), devices_hint=devices_hint,
        polling_hint=polling,
    )


def run(
    repo: str,
    *,
    root: Path,
    arch: str,
    out: Path,
    ref: str | None = None,
    domain: str | None = None,
    cache: Path | None = None,
    listed: bool = False,
    token: str | None = None,
    opener=_urlopen,
    runner=subprocess.run,
    resolver=resolve,
    fetcher=fetch,
) -> dict:
    """Build the HACS repository ``repo`` as an unsigned port into ``out`` and return the report.

    ``token`` is only sent to the GitHub API and never written anywhere.
    Every unexpected error becomes INTERNAL, the report is always returned.
    """
    if arch not in expert.ARCHES:
        raise ValueError(f"unsupported arch: {arch}")
    state: dict = {"source": None, "domain": domain or "", "ha_version": None}
    try:
        report = _run(
            repo, root=Path(root), arch=arch, out=Path(out), ref=ref, domain=domain,
            cache=cache, listed=listed, token=token, opener=opener, runner=runner,
            resolver=resolver, fetcher=fetcher, state=state,
        )
    except Exception as exc:  # the report is always returned, never a traceback
        report = _report(
            "failed", state["domain"], reason="INTERNAL",
            detail=f"{type(exc).__name__}: {exc}",
        )
    return _finish(report, state)
