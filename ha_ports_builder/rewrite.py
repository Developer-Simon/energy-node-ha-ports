"""Apply the rewrite rules to an extracted Home Assistant component."""

from __future__ import annotations

import ast
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ha_ports_builder.config import Rules

FUTURE_LINE = "from __future__ import annotations"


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


def _rewrite_imports(
    rel: str, text: str, rules: Rules, report: RewriteReport
) -> str:
    out = []
    for number, line in enumerate(text.splitlines(keepends=True), start=1):
        stripped = line.lstrip()
        indent = line[: len(line) - len(stripped)]
        if stripped.startswith("import homeassistant") or stripped.startswith(
            "from homeassistant import "
        ):
            body = stripped.rstrip("\r\n")
            report.problems.append(
                f"{rel}:{number}: unsupported import form: {body}"
            )
            out.append(line)
        elif stripped.startswith(f"from {rules.import_from}"):
            rest = stripped[len(f"from {rules.import_from}") :]
            out.append(f"{indent}from {rules.import_to}{rest}")
        else:
            out.append(line)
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


def apply_rules(
    src: Path,
    dst: Path,
    rules: Rules,
    *,
    ha_version: str,
    domain: str,
) -> RewriteReport:
    """Copy src to dst applying drop, stub, import, future and header rules."""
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
                text = _rewrite_imports(rel, text, rules, report)
            if rules.future_annotations:
                try:
                    text = _insert_future(text)
                except SyntaxError as exc:
                    report.problems.append(
                        f"{rel}:{exc.lineno}: syntax not supported by Python "
                        f"{sys.version_info.major}.{sys.version_info.minor}: {exc.msg}"
                    )
            header = rules.header.format(
                ha_version=ha_version, domain=domain, file=rel
            )
            text = header + "\n" + text
            target.write_text(text, encoding="utf-8")
            report.files.append(rel)

    report.files.sort()
    report.dropped.sort()
    report.stubbed.sort()
    return report
