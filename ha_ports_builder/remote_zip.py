"""Read single Home Assistant components from the pinned wheel with HTTP range requests.

The wheel is a zip file. Its central directory sits at the end, so the reader
fetches only the blocks that zipfile asks for instead of the whole wheel.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import re
import tempfile
import zipfile
from collections import OrderedDict
from pathlib import Path

from ha_ports_builder.config import HaPin
from ha_ports_builder.fetch import (
    COMPONENTS_PREFIX,
    FetchError,
    _urlopen,
    download_ha_wheel,
    extract_component,
    wheel_url,
)

BLOCK_SIZE = 1024 * 1024
CACHE_BLOCKS = 16
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)$")


class RangeUnsupported(FetchError):
    """The server did not answer a range request with 206 and a Content-Range header."""


class RangeReader(io.RawIOBase):
    """A seekable, read-only file on top of a URL that serves HTTP byte ranges."""

    def __init__(self, url: str, opener=_urlopen):
        self._url = url
        self._opener = opener
        self._pos = 0
        self._blocks: OrderedDict[int, bytes] = OrderedDict()
        self._size = self._probe()

    def _probe(self) -> int:
        """Fetch the first block and take the total size from its Content-Range."""
        with self._opener(self._url, headers={"Range": f"bytes=0-{BLOCK_SIZE - 1}"}) as resp:
            status = getattr(resp, "status", None)
            content_range = resp.headers.get("Content-Range") if status == 206 else None
            if status != 206 or not content_range:
                raise RangeUnsupported(f"range requests not supported by {self._url}")
            match = _CONTENT_RANGE.match(content_range.strip())
            if not match or int(match.group(1)) != 0:
                raise RangeUnsupported(f"unexpected Content-Range '{content_range}'")
            total = int(match.group(3))
            self._store(0, resp.read())
        return total

    def _store(self, index: int, data: bytes) -> bytes:
        self._blocks[index] = data
        self._blocks.move_to_end(index)
        while len(self._blocks) > CACHE_BLOCKS:
            self._blocks.popitem(last=False)
        return data

    def _block(self, index: int) -> bytes:
        if index in self._blocks:
            self._blocks.move_to_end(index)
            return self._blocks[index]
        start = index * BLOCK_SIZE
        end = start + BLOCK_SIZE - 1
        with self._opener(self._url, headers={"Range": f"bytes={start}-{end}"}) as resp:
            if getattr(resp, "status", None) != 206:
                raise RangeUnsupported(f"range request for bytes {start}-{end} was not answered with 206")
            return self._store(index, resp.read())

    # io.RawIOBase interface

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self._size + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        if target < 0:
            raise ValueError(f"negative seek position {target}")
        self._pos = target
        return self._pos

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self._size - self._pos
        end = min(self._pos + size, self._size)
        chunks = []
        pos = self._pos
        while pos < end:
            index, offset = divmod(pos, BLOCK_SIZE)
            data = self._block(index)
            take = min(len(data) - offset, end - pos)
            if take <= 0:
                break
            chunks.append(data[offset : offset + take])
            pos += take
        self._pos = pos
        return b"".join(chunks)

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def _open_wheel(pin: HaPin, opener) -> zipfile.ZipFile:
    url, _ = wheel_url(pin.version, opener=opener)
    return zipfile.ZipFile(RangeReader(url, opener=opener))


def _domains(names: list[str]) -> list[str]:
    domains = set()
    for name in names:
        if not name.startswith(COMPONENTS_PREFIX):
            continue
        parts = name[len(COMPONENTS_PREFIX):].split("/")
        if len(parts) == 2 and parts[1] == "manifest.json" and parts[0]:
            domains.add(parts[0])
    return sorted(domains)


def list_components(pin: HaPin, opener=_urlopen) -> list[str]:
    """Return the sorted domains of the components in the pinned Home Assistant wheel."""
    with _open_wheel(pin, opener) as zf:
        return _domains(zf.namelist())


def _record_hashes(zf: zipfile.ZipFile, pin: HaPin) -> dict[str, str]:
    record_name = f"homeassistant-{pin.version}.dist-info/RECORD"
    try:
        text = zf.read(record_name).decode("utf-8")
    except KeyError as exc:
        raise FetchError(f"{record_name} missing in homeassistant {pin.version}") from exc
    hashes = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2 or not row[1].startswith("sha256="):
            continue
        hashes[row[0]] = row[1][len("sha256="):]
    return hashes


def _urlsafe_sha256(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def extract_component_remote(
    pin: HaPin, domain: str, dest: Path, opener=_urlopen
) -> Path:
    """Extract homeassistant/components/<domain>/ into dest/<domain>, reading only what it needs.

    Each file is checked against the urlsafe base64 SHA-256 listed in the wheel's RECORD.
    When the server does not support range requests, the whole wheel is downloaded
    and extracted instead.
    """
    dest = Path(dest)
    try:
        zf = _open_wheel(pin, opener)
    except RangeUnsupported:
        with tempfile.TemporaryDirectory() as tmp:
            wheel = download_ha_wheel(pin, Path(tmp), opener=opener)
            return extract_component(wheel, domain, dest)

    component_dir = dest / domain
    with zf:
        if domain not in _domains(zf.namelist()):
            raise FetchError(f"HA_COMPONENT_UNKNOWN {domain}")
        hashes = _record_hashes(zf, pin)
        prefix = f"{COMPONENTS_PREFIX}{domain}/"
        for info in zf.infolist():
            name = info.filename
            if not name.startswith(prefix) or info.is_dir():
                continue
            relative = name[len(prefix):]
            if "__pycache__" in relative.split("/"):
                continue
            data = zf.read(info)
            if hashes.get(name) != _urlsafe_sha256(data):
                raise FetchError(f"HA_FILE_HASH_MISMATCH {name}")
            target = component_dir / relative
            if not target.resolve().is_relative_to(component_dir.resolve()):
                raise FetchError(f"unsafe path in wheel: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return component_dir
