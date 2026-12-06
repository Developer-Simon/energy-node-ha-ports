"""Fetch a pinned Home Assistant wheel from PyPI and extract single components."""

from __future__ import annotations

import hashlib
import json
import urllib.request
import zipfile
from pathlib import Path

from ha_ports_builder.config import HaPin

PYPI_JSON_URL = "https://pypi.org/pypi/homeassistant/{version}/json"
COMPONENTS_PREFIX = "homeassistant/components/"


class FetchError(Exception):
    """The Home Assistant wheel could not be fetched, verified or extracted."""


def _urlopen(url: str, headers: dict[str, str] | None = None):
    target = urllib.request.Request(url, headers=headers) if headers else url
    return urllib.request.urlopen(target, timeout=60)


def _wheel_name(version: str) -> str:
    return f"homeassistant-{version}-py3-none-any.whl"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wheel_url(version: str, opener=_urlopen) -> tuple[str, str]:
    """Return the download URL and SHA-256 of the py3-none-any wheel from PyPI."""
    with opener(PYPI_JSON_URL.format(version=version)) as resp:
        data = json.loads(resp.read())
    for entry in data.get("urls", []):
        if entry.get("filename", "").endswith("-py3-none-any.whl"):
            return entry["url"], entry["digests"]["sha256"]
    raise FetchError(f"no py3-none-any wheel for homeassistant {version} on PyPI")


def download_ha_wheel(
    pin: HaPin, cache_dir: Path, opener=_urlopen
) -> Path:
    """Return the cached wheel for the pin, downloading it only when needed.

    The file is only kept in the cache when its SHA-256 matches the pin.
    """
    cache_dir = Path(cache_dir)
    cached = cache_dir / _wheel_name(pin.version)
    if cached.exists():
        if _sha256(cached.read_bytes()) == pin.sha256:
            return cached
        cached.unlink()

    url, _ = wheel_url(pin.version, opener=opener)
    with opener(url) as resp:
        data = resp.read()
    actual = _sha256(data)
    if actual != pin.sha256:
        raise FetchError(f"sha256 mismatch: expected {pin.sha256}, got {actual}")

    cache_dir.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return cached


def extract_component(wheel: Path, domain: str, dest: Path) -> Path:
    """Extract homeassistant/components/<domain>/ from the wheel into dest/<domain>.

    Returns the component directory. __pycache__ folders are skipped.
    """
    wheel = Path(wheel)
    dest = Path(dest)
    prefix = f"{COMPONENTS_PREFIX}{domain}/"
    component_dir = dest / domain
    found = False
    with zipfile.ZipFile(wheel) as zf:
        for info in zf.infolist():
            name = info.filename
            if not name.startswith(prefix) or info.is_dir():
                continue
            relative = name[len(prefix):]
            if "__pycache__" in relative.split("/"):
                continue
            found = True
            target = component_dir / relative
            if not target.resolve().is_relative_to(component_dir.resolve()):
                raise FetchError(f"unsafe path in wheel: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
    if not found:
        version = wheel.name.split("-")[1]
        raise FetchError(f"component '{domain}' not found in homeassistant {version}")
    return component_dir


def read_requirements(component_dir: Path) -> list[str]:
    """Return the requirements listed in the component's manifest.json."""
    manifest = Path(component_dir) / "manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        raise FetchError(f"cannot read {manifest}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise FetchError(f"invalid JSON in {manifest}: {exc}") from exc
    return list(data.get("requirements", []))
