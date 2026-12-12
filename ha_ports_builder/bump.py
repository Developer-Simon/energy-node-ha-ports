"""Find the newest stable Home Assistant release, pin it and diff the ported components.

Run as ``python -m ha_ports_builder.bump [--root .] [--diff-out FILE]``. It prints the
new version when ha.json was bumped and nothing otherwise.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from ha_ports_builder.config import ConfigError, load_ha
from ha_ports_builder.fetch import (
    COMPONENTS_PREFIX,
    FetchError,
    _urlopen,
    download_ha_wheel,
    wheel_url,
)

PYPI_ALL_URL = "https://pypi.org/pypi/homeassistant/json"
STABLE_VERSION = re.compile(r"^\d+(\.\d+)*$")
DIFF_LINE_LIMIT = 400
# A change in any other translation is no reason for a new release.
LANGUAGES = ("en", "de")


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def latest_stable(releases: dict) -> str:
    """Return the largest release whose version has only numeric parts."""
    stable = [v for v in releases if STABLE_VERSION.match(v)]
    if not stable:
        raise FetchError("no stable homeassistant release on PyPI")
    return max(stable, key=_key)


def _read_releases(opener) -> dict:
    with opener(PYPI_ALL_URL) as resp:
        data = json.loads(resp.read())
    return data.get("releases", {})


def bump(ha_json: Path, opener=_urlopen) -> str | None:
    """Pin the newest stable release in ha_json. Return it, or None when current."""
    ha_json = Path(ha_json)
    current = load_ha(ha_json)
    latest = latest_stable(_read_releases(opener))
    if _key(latest) <= _key(current.version):
        return None
    _url, sha256 = wheel_url(latest, opener=opener)
    ha_json.write_text(
        json.dumps({"version": latest, "sha256": sha256}) + "\n", encoding="utf-8"
    )
    return latest


def _is_other_language(name: str) -> bool:
    path = PurePosixPath(name)
    return path.parent.name == "translations" and path.stem not in LANGUAGES


def _component_files(wheel: Path, domain: str) -> dict[str, list[str]]:
    prefix = f"{COMPONENTS_PREFIX}{domain}/"
    files: dict[str, list[str]] = {}
    with zipfile.ZipFile(wheel) as zf:
        for info in zf.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            name = info.filename[len(prefix):]
            if _is_other_language(name):
                continue
            text = zf.read(info).decode("utf-8", errors="replace")
            files[name] = text.splitlines()
    return files


def changed_components(old_wheel: Path, new_wheel: Path, domains) -> list[str]:
    """Return the sorted domains whose component files differ between two wheels."""
    changed = [
        domain
        for domain in domains
        if _component_files(Path(old_wheel), domain)
        != _component_files(Path(new_wheel), domain)
    ]
    return sorted(changed)


def component_diff(
    old_wheel: Path, new_wheel: Path, domains, max_lines: int = DIFF_LINE_LIMIT
) -> str:
    """Return a unified diff per component, cut to max_lines lines each."""
    sections: list[str] = []
    for domain in domains:
        old = _component_files(Path(old_wheel), domain)
        new = _component_files(Path(new_wheel), domain)
        lines: list[str] = []
        for name in sorted(set(old) | set(new)):
            lines.extend(
                difflib.unified_diff(
                    old.get(name, []),
                    new.get(name, []),
                    fromfile=f"a/{domain}/{name}",
                    tofile=f"b/{domain}/{name}",
                    lineterm="",
                )
            )
        section = [f"### {domain}"]
        if not lines:
            section.append("(no changes)")
        else:
            section.extend(lines[:max_lines])
            if len(lines) > max_lines:
                section.append(
                    f"... diff for {domain} truncated after {max_lines} lines"
                )
        sections.append("\n".join(section))
    return "\n\n".join(sections) + "\n"


def _discover(root: Path) -> list[str]:
    ports_dir = root / "ports"
    if not ports_dir.is_dir():
        return []
    return sorted(p.name for p in ports_dir.iterdir() if (p / "port.json").is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ha_ports_builder.bump")
    parser.add_argument("--root", default=".", help="repository root with ha.json and ports/")
    parser.add_argument(
        "--diff-out", metavar="FILE",
        help="after a bump, write the component diff of all ports to FILE",
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    ha_json = root / "ha.json"
    cache = root / ".cache"

    try:
        previous = load_ha(ha_json)
        new_version = bump(ha_json)
        if new_version is None:
            return 0
        old_wheel = download_ha_wheel(previous, cache)
        new_wheel = download_ha_wheel(load_ha(ha_json), cache)
        domains = _discover(root)
        if not changed_components(old_wheel, new_wheel, domains):
            ha_json.write_text(
                json.dumps({"version": previous.version, "sha256": previous.sha256})
                + "\n",
                encoding="utf-8",
            )
            print(
                f"no change in the ported components between Home Assistant "
                f"{previous.version} and {new_version}, the pin stays",
                file=sys.stderr,
            )
            return 0
        print(new_version)
        if args.diff_out:
            diff = component_diff(old_wheel, new_wheel, domains)
            Path(args.diff_out).write_text(diff, encoding="utf-8")
    except (ConfigError, FetchError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
