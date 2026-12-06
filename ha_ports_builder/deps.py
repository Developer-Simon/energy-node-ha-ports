"""Resolve the third-party wheels a port needs, per target architecture.

Only finished wheels are accepted. Each result carries the download URL and
the sha256 so the catalog can pin the exact file.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ARCHES: dict[str, tuple[str, ...]] = {
    "arm64": ("manylinux2014_aarch64", "manylinux_2_36_aarch64", "linux_aarch64"),
    "amd64": ("manylinux2014_x86_64", "manylinux_2_36_x86_64", "linux_x86_64"),
}

# Packages the device already ships or that come from the energy-node wheel itself.
BASE_PACKAGES = frozenset({"energy-node-common", "paho-mqtt"})

_NO_MATCH = re.compile(r"No matching distribution found for ([^\s=<>!~\[;]+)")


# Python version the node runs (Debian Trixie ships 3.13.5). A bare "3.13" makes pip
# read 3.13.0 and skip every release that requires 3.13.1 or later.
NODE_PYTHON_VERSION = "3.13.5"


class MissingWheel(Exception):
    """No finished wheel exists for a requirement on the target platform."""

    def __init__(self, package: str, output: str = ""):
        super().__init__(f"no wheel for {package}")
        self.package = package
        self.output = output


class MissingHash(Exception):
    """pip resolved a wheel but the report carries no sha256 for it."""

    def __init__(self, package: str):
        super().__init__(f"no sha256 for {package}")
        self.package = package


@dataclasses.dataclass(frozen=True)
class DepWheel:
    name: str
    version: str
    filename: str
    url: str
    sha256: str


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _target_flags(arch: str) -> list[str]:
    """pip options that select finished CPython 3.13 wheels for ``arch``."""
    flags = [
        "--only-binary=:all:",
        "--python-version", NODE_PYTHON_VERSION,
        "--implementation", "cp",
        "--abi", "cp313",
    ]
    for tag in ARCHES[arch]:
        flags += ["--platform", tag]
    return flags


def _raise_for_pip(result, cmd_error: str) -> None:
    if result.returncode == 0:
        return
    match = _NO_MATCH.search(result.stderr or "")
    if match:
        raise MissingWheel(match.group(1), output=result.stderr or "")
    raise RuntimeError(f"{cmd_error} ({result.returncode}): {result.stderr}")


def download_wheels(
    requirements: list[str],
    arch: str,
    dest: Path,
    runner=subprocess.run,
    cache_dir: Path | None = None,
) -> list[Path]:
    """Download the wheels for ``requirements`` and ``arch`` into ``dest``.

    Dependencies are included. Returns the paths of the downloaded wheels.
    Raises MissingWheel when a requirement has no finished wheel.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [sys.executable, "-m", "pip", "download", "-d", tmp, *_target_flags(arch)]
        if cache_dir is not None:
            cmd += ["--cache-dir", str(cache_dir)]
        cmd += list(requirements)
        result = runner(cmd, capture_output=True, text=True, check=False)
        _raise_for_pip(result, "pip download failed")
        downloaded = []
        for source in sorted(Path(tmp).glob("*.whl")):
            target = dest / source.name
            shutil.move(str(source), target)
            downloaded.append(target)
    return downloaded


def resolve(
    requirements: list[str],
    arch: str,
    runner=subprocess.run,
) -> list[DepWheel]:
    """Return the wheels pip would install for ``arch``, sorted by name."""
    with tempfile.TemporaryDirectory() as tmp:
        report_path = Path(tmp) / "report.json"
        cmd = [
            sys.executable, "-m", "pip", "install",
            "--dry-run", "--ignore-installed",
            "--report", str(report_path),
            *_target_flags(arch),
        ]
        cmd += ["--target", str(Path(tmp) / "t"), *requirements]

        result = runner(cmd, capture_output=True, text=True, check=False)
        _raise_for_pip(result, "pip dry-run failed")
        report = json.loads(report_path.read_text(encoding="utf-8"))

    wheels: list[DepWheel] = []
    for item in report.get("install", []):
        name = _normalize(item["metadata"]["name"])
        if name in BASE_PACKAGES:
            continue
        info = item["download_info"]
        sha256 = (
            info.get("archive_info", {}).get("hashes", {}).get("sha256")
        )
        if not sha256:
            raise MissingHash(name)
        url = info["url"]
        filename = Path(urlsplit(url).path).name
        wheels.append(
            DepWheel(
                name=name,
                version=item["metadata"]["version"],
                filename=filename,
                url=url,
                sha256=sha256,
            )
        )
    return sorted(wheels, key=lambda wheel: wheel.name)
