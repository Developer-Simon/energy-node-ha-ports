"""Apply the rewrite rules to an extracted Home Assistant component."""

from __future__ import annotations

import ast
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ha_ports_builder.config import Rules

FUTURE_LINE = "from __future__ import annotations"
SELF_TARGET = "energy_node_ha_{domain}"
_FROM_RE = re.compile(r"from ([\w.]+) import (.*)")
_IMPORT_RE = re.compile(r"import ([\w.]+)(?: as (\w+))?")
_IMPORT_OR_FROM_RE = re.compile(r"(?:import|from)\s")


@dataclass
class RewriteReport:
    files: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    stubbed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _is_dropped(rel: str, drop_files: tuple[str, ...]) -> bool:
    return any(part in drop_files for part in rel.split("/"))


def _stub_for(rel: str, stubs: dict[str, str]) -> str | None:
    """Stub keys match the full relative path or the bare file name."""
    if rel in stubs:
        return stubs[rel]
    return stubs.get(rel.rsplit("/", 1)[-1])


def _target_module(module: str, rules: Rules, domain: str) -> tuple[str, bool] | None:
    """Return the rewritten module name and whether it came from Home Assistant."""
    ha = rules.import_from.rstrip(".")
    if module == ha or module.startswith(ha + "."):
        return rules.import_to.rstrip(".") + module[len(ha) :], True
    own = rules.self_import.format(domain=domain)
    if module == own or module.startswith(own + "."):
        return SELF_TARGET.format(domain=domain) + module[len(own) :], False
    return None


def _rewrite_line(
    rel: str, number: int, line: str, rules: Rules, domain: str, report: RewriteReport
) -> str:
    stripped = line.lstrip()
    indent = line[: len(line) - len(stripped)]
    body = stripped.rstrip("\r\n")
    ending = stripped[len(body) :]
    ha = rules.import_from.rstrip(".")

    match = _FROM_RE.fullmatch(body)
    if match:
        module, names = match.groups()
        found = _target_module(module, rules, domain)
        if found is None:
            return line
        target, from_ha = found
        if from_ha and module == ha and not rules.import_module:
            report.problems.append(f"{rel}:{number}: unsupported import form: {body}")
            return line
        return f"{indent}from {target} import {names}{ending}"

    code, comment = _split_comment(body)
    match = _IMPORT_RE.fullmatch(code)
    if match:
        module, alias = match.groups()
        found = _target_module(module, rules, domain)
        if found is not None:
            target, from_ha = found
            if alias is not None and not (from_ha and not rules.import_module):
                return f"{indent}import {target} as {alias}{comment}{ending}"
        elif not _is_own_root(module, rules):
            return line
        report.problems.append(f"{rel}:{number}: unsupported import form: {body}")
        return line

    if _IMPORT_OR_FROM_RE.match(body) and _ha_name_re(rules).search(code):
        report.problems.append(f"{rel}:{number}: unsupported import form: {body}")
    return line


def _split_comment(body: str) -> tuple[str, str]:
    """Split an import line into its code and trailing comment (imports hold no strings)."""
    if "#" not in body:
        return body, ""
    code = body[: body.index("#")].rstrip()
    return code, body[len(code) :]


def _is_own_root(module: str, rules: Rules) -> bool:
    root = rules.self_import.split(".")[0]
    return module == root or module.startswith(root + ".")


def _ha_name_re(rules: Rules) -> re.Pattern[str]:
    names = [rules.import_from.rstrip("."), rules.self_import.split(".")[0]]
    alternatives = "|".join(re.escape(name) for name in names)
    return re.compile(rf"(?<![\w.])(?:{alternatives})(?=[.\s,;]|$)")


def _rewrite_imports(
    rel: str, text: str, rules: Rules, domain: str, report: RewriteReport
) -> str:
    out = []
    for number, line in enumerate(text.splitlines(keepends=True), start=1):
        out.append(_rewrite_line(rel, number, line, rules, domain, report))
    return "".join(out)


def _insert_future(text: str) -> str:
    if FUTURE_LINE in text:
        return text
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    at = 0
    first = tree.body[0] if tree.body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        at = first.end_lineno
    insert = f"\n{FUTURE_LINE}\n" if at else f"{FUTURE_LINE}\n\n"
    lines.insert(at, insert)
    return "".join(lines)


def _header_value(key: str, value: str, rel: str, report: RewriteReport) -> str:
    """Return a value for the header comment, or the literal invalid when it is not printable."""
    if value.isprintable():
        return value
    report.problems.append(f"{rel}: header value {key} is not printable")
    return "invalid"


def apply_rules(
    src: Path,
    dst: Path,
    rules: Rules,
    *,
    ha_version: str,
    domain: str,
    source: dict | None = None,
) -> RewriteReport:
    """Copy src to dst applying drop, stub, import, future and header rules.

    A HACS source (``source["kind"] == "hacs"``) gets the HACS header instead.
    """
    is_hacs = source is not None and source.get("kind") == "hacs"
    src = Path(src)
    dst = Path(dst)
    # Create the target even when every file is dropped (manifest-only components).
    dst.mkdir(parents=True, exist_ok=True)
    report = RewriteReport()

    for dirpath, dirnames, filenames in os.walk(src):
        base = Path(dirpath)
        kept = []
        for dirname in sorted(dirnames):
            rel_dir = (base / dirname).relative_to(src).as_posix()
            if _is_dropped(rel_dir, rules.drop_files):
                report.dropped.append(rel_dir)
            else:
                kept.append(dirname)
        dirnames[:] = kept

        for filename in sorted(filenames):
            rel = (base / filename).relative_to(src).as_posix()
            if _is_dropped(rel, rules.drop_files):
                report.dropped.append(rel)
                continue
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not rel.endswith(".py"):
                shutil.copyfile(base / filename, target)
                report.files.append(rel)
                continue

            stub = _stub_for(rel, rules.stubs)
            if stub is not None:
                text = stub
                report.stubbed.append(rel)
            else:
                text = (base / filename).read_text(encoding="utf-8")
                text = _rewrite_imports(rel, text, rules, domain, report)
            if rules.future_annotations:
                try:
                    text = _insert_future(text)
                except SyntaxError as exc:
                    report.problems.append(
                        f"{rel}:{exc.lineno}: syntax not supported by Python "
                        f"{sys.version_info.major}.{sys.version_info.minor}: {exc.msg}"
                    )
            if is_hacs:
                header = rules.header_hacs.format(
                    repo=_header_value("repo", source["repo"], rel, report),
                    commit=_header_value("commit", source["commit"], rel, report),
                    domain=domain,
                    file=_header_value("file", rel, rel, report),
                    license=_header_value(
                        "license", source.get("license") or "none", rel, report
                    ),
                )
            else:
                header = rules.header.format(
                    ha_version=ha_version,
                    domain=domain,
                    file=_header_value("file", rel, rel, report),
                )
            text = header + "\n" + text
            target.write_text(text, encoding="utf-8")
            report.files.append(rel)

    report.files.sort()
    report.dropped.sort()
    report.stubbed.sort()
    return report
