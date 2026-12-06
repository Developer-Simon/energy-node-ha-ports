import base64
import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ha_ports_builder.config import HaPin
from ha_ports_builder.fetch import FetchError, PYPI_JSON_URL
from ha_ports_builder.fetch import _urlopen
from ha_ports_builder.remote_zip import (
    RangeReader,
    RangeUnsupported,
    extract_component_remote,
    list_components,
)

VERSION = "1.0.0"
WHEEL_NAME = f"homeassistant-{VERSION}-py3-none-any.whl"
DIST_INFO = f"homeassistant-{VERSION}.dist-info"


def _record_hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def build_files(record_overrides=None):
    files = {
        "homeassistant/components/demo/__init__.py": b"x = 1\n",
        "homeassistant/components/demo/manifest.json": json.dumps(
            {"domain": "demo", "requirements": ["lib==1.0"]}
        ).encode(),
        "homeassistant/components/demo/translations/de.json": b"{}",
        "homeassistant/components/demo/__pycache__/__init__.cpython-314.pyc": b"\x00",
        "homeassistant/components/other/manifest.json": b'{"domain": "other"}',
        "homeassistant/components/other/x.py": b"y = 2\n",
        "homeassistant/components/alpha/manifest.json": b'{"domain": "alpha"}',
        "homeassistant/components/alpha/__init__.py": b"z = 3\n",
        "homeassistant/const.py": b"VERSION = 1\n",
    }
    overrides = record_overrides or {}
    lines = []
    for name, data in files.items():
        if "__pycache__" in name:
            continue
        digest = overrides.get(name, _record_hash(data))
        lines.append(f"{name},{digest},{len(data)}")
    lines.append(f"{DIST_INFO}/RECORD,,")
    files[f"{DIST_INFO}/RECORD"] = ("\n".join(lines) + "\n").encode()
    return files


def build_wheel_bytes(files) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buffer.getvalue()


class _RangeHandler(BaseHTTPRequestHandler):
    body = b""
    ranges = True

    def do_GET(self):
        header = self.headers.get("Range")
        if not self.ranges or not header:
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.body)))
            self.end_headers()
            self.wfile.write(self.body)
            return
        start_s, end_s = header.removeprefix("bytes=").split("-")
        start = int(start_s)
        end = min(int(end_s), len(self.body) - 1)
        chunk = self.body[start : end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.body)}")
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, *args):
        pass


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(body: bytes, ranges: bool = True) -> str:
        handler = type("H", (_RangeHandler,), {"body": body, "ranges": ranges})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/{WHEEL_NAME}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


class PypiOpener:
    """Answers the PyPI JSON lookup locally and forwards everything else to urllib."""

    def __init__(self, wheel_url: str, digest: str):
        self.wheel_url = wheel_url
        self.digest = digest
        self.calls = []

    def __call__(self, url, headers=None):
        self.calls.append((url, headers))
        if url == PYPI_JSON_URL.format(version=VERSION):
            body = json.dumps(
                {
                    "urls": [
                        {
                            "filename": WHEEL_NAME,
                            "url": self.wheel_url,
                            "digests": {"sha256": self.digest},
                            "packagetype": "bdist_wheel",
                        }
                    ]
                }
            ).encode()
            return io.BytesIO(body)
        return _urlopen(url, headers=headers)

    def range_calls(self):
        return [c for c in self.calls if c[1] and "Range" in c[1]]


def make_pin(wheel_bytes: bytes) -> HaPin:
    return HaPin(version=VERSION, sha256=hashlib.sha256(wheel_bytes).hexdigest())


def test_range_reader_reads_and_seeks(serve):
    body = bytes(range(256)) * 10
    url = serve(body)
    reader = RangeReader(url, opener=_urlopen)
    assert reader.seek(0, 2) == len(body)
    assert reader.seek(10) == 10
    assert reader.read(5) == body[10:15]
    assert reader.tell() == 15
    assert reader.seek(-4, 2) == len(body) - 4
    assert reader.read() == body[-4:]


def test_list_components(serve):
    wheel = build_wheel_bytes(build_files())
    url = serve(wheel)
    opener = PypiOpener(url, hashlib.sha256(wheel).hexdigest())
    assert list_components(make_pin(wheel), opener=opener) == ["alpha", "demo", "other"]


def test_extract_component_remote_ok(serve, tmp_path):
    wheel = build_wheel_bytes(build_files())
    url = serve(wheel)
    opener = PypiOpener(url, hashlib.sha256(wheel).hexdigest())
    dest = tmp_path / "out"

    component = extract_component_remote(make_pin(wheel), "demo", dest, opener=opener)

    assert component == dest / "demo"
    assert (component / "__init__.py").read_bytes() == b"x = 1\n"
    assert (component / "translations" / "de.json").read_bytes() == b"{}"
    assert not (component / "__pycache__").exists()
    assert not (dest / "other").exists()
    assert opener.range_calls()


def test_extract_component_hash_mismatch(serve, tmp_path):
    bad = "sha256=" + "A" * 43
    files = build_files({"homeassistant/components/demo/__init__.py": bad})
    wheel = build_wheel_bytes(files)
    url = serve(wheel)
    opener = PypiOpener(url, hashlib.sha256(wheel).hexdigest())

    with pytest.raises(FetchError) as exc:
        extract_component_remote(make_pin(wheel), "demo", tmp_path / "out", opener=opener)
    assert str(exc.value) == "HA_FILE_HASH_MISMATCH homeassistant/components/demo/__init__.py"


def test_range_unsupported_falls_back(serve, tmp_path):
    wheel = build_wheel_bytes(build_files())
    url = serve(wheel, ranges=False)
    opener = PypiOpener(url, hashlib.sha256(wheel).hexdigest())
    dest = tmp_path / "out"

    with pytest.raises(RangeUnsupported):
        RangeReader(url, opener=opener)

    component = extract_component_remote(make_pin(wheel), "demo", dest, opener=opener)

    assert (component / "__init__.py").read_bytes() == b"x = 1\n"
    # The fallback downloads the whole wheel without a Range header and checks its pin.
    assert any(
        call[0] == url and not call[1] for call in opener.calls
    )


def test_unknown_domain(serve, tmp_path):
    wheel = build_wheel_bytes(build_files())
    url = serve(wheel)
    opener = PypiOpener(url, hashlib.sha256(wheel).hexdigest())

    with pytest.raises(FetchError) as exc:
        extract_component_remote(make_pin(wheel), "nope", tmp_path / "out", opener=opener)
    assert str(exc.value) == "HA_COMPONENT_UNKNOWN nope"
