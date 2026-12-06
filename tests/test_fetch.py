import hashlib
import io
import json
import zipfile

import pytest

from ha_ports_builder.config import HaPin
from ha_ports_builder.fetch import (
    FetchError,
    download_ha_wheel,
    extract_component,
    read_requirements,
    wheel_url,
)

WHEEL_NAME = "homeassistant-1.0.0-py3-none-any.whl"
WHEEL_URL = f"https://files.pythonhosted.org/packages/xx/yy/{WHEEL_NAME}"


def build_wheel(path):
    files = {
        "homeassistant/components/demo/__init__.py": b"x = 1\n",
        "homeassistant/components/demo/manifest.json": json.dumps(
            {"domain": "demo", "requirements": ["lib==1.0"]}
        ).encode(),
        "homeassistant/components/demo/translations/de.json": b"{}",
        "homeassistant/components/demo/__pycache__/__init__.cpython-314.pyc": b"\x00",
        "homeassistant/components/other/x.py": b"y = 2\n",
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path.read_bytes()


class FakeOpener:
    """Serves the PyPI JSON for the version URL and the wheel bytes for the file URL."""

    def __init__(self, wheel_bytes, digest):
        self.wheel_bytes = wheel_bytes
        self.digest = digest
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if url.endswith("/json"):
            body = json.dumps(
                {
                    "urls": [
                        {
                            "filename": "homeassistant-1.0.0.tar.gz",
                            "url": "https://files.pythonhosted.org/x.tar.gz",
                            "digests": {"sha256": "0" * 64},
                            "packagetype": "sdist",
                        },
                        {
                            "filename": WHEEL_NAME,
                            "url": WHEEL_URL,
                            "digests": {"sha256": self.digest},
                            "packagetype": "bdist_wheel",
                        },
                    ]
                }
            ).encode()
        else:
            body = self.wheel_bytes
        return io.BytesIO(body)


@pytest.fixture
def wheel_bytes(tmp_path):
    return build_wheel(tmp_path / WHEEL_NAME)


@pytest.fixture
def digest(wheel_bytes):
    return hashlib.sha256(wheel_bytes).hexdigest()


def test_wheel_url_picks_py3_none_any_wheel(digest):
    opener = FakeOpener(b"", digest)
    url, sha = wheel_url("1.0.0", opener=opener)
    assert url == WHEEL_URL
    assert sha == digest
    assert opener.calls == ["https://pypi.org/pypi/homeassistant/1.0.0/json"]


def test_download_verifies_sha(tmp_path, wheel_bytes, digest):
    opener = FakeOpener(wheel_bytes, digest)
    pin = HaPin(version="1.0.0", sha256=digest)
    cache = tmp_path / "cache"

    path = download_ha_wheel(pin, cache, opener=opener)
    assert path == cache / WHEEL_NAME
    assert path.read_bytes() == wheel_bytes

    calls_after_first = len(opener.calls)
    again = download_ha_wheel(pin, cache, opener=opener)
    assert again == path
    assert len(opener.calls) == calls_after_first


def test_download_rejects_mismatch(tmp_path, wheel_bytes, digest):
    wrong = "f" * 64
    opener = FakeOpener(wheel_bytes, digest)
    pin = HaPin(version="1.0.0", sha256=wrong)
    cache = tmp_path / "cache"

    with pytest.raises(FetchError) as excinfo:
        download_ha_wheel(pin, cache, opener=opener)
    message = str(excinfo.value)
    assert wrong in message
    assert digest in message
    assert not (cache / WHEEL_NAME).exists()


def test_extract_only_the_component(tmp_path, wheel_bytes):
    wheel = tmp_path / WHEEL_NAME
    wheel.write_bytes(wheel_bytes)
    dest = tmp_path / "out"

    component = extract_component(wheel, "demo", dest)
    assert component == dest / "demo"
    assert (component / "__init__.py").read_bytes() == b"x = 1\n"
    assert (component / "manifest.json").exists()
    assert (component / "translations" / "de.json").exists()
    assert not (component / "__pycache__").exists()
    assert not any("other" in p.parts for p in dest.rglob("*"))


def test_missing_component(tmp_path, wheel_bytes):
    wheel = tmp_path / WHEEL_NAME
    wheel.write_bytes(wheel_bytes)
    with pytest.raises(FetchError) as excinfo:
        extract_component(wheel, "nope", tmp_path / "out")
    assert str(excinfo.value) == "component 'nope' not found in homeassistant 1.0.0"


def test_read_requirements(tmp_path, wheel_bytes):
    wheel = tmp_path / WHEEL_NAME
    wheel.write_bytes(wheel_bytes)
    component = extract_component(wheel, "demo", tmp_path / "out")
    assert read_requirements(component) == ["lib==1.0"]
