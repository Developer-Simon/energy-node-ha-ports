import hashlib
import io
import json
import zipfile

from ha_ports_builder.bump import bump, component_diff, latest_stable, main

PYPI_ALL = "https://pypi.org/pypi/homeassistant/json"


def _version_url(version):
    return f"https://pypi.org/pypi/homeassistant/{version}/json"


class _Response:
    def __init__(self, data):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._data


class FakeOpener:
    """Serves the PyPI release list and the per-version JSON from a dict."""

    def __init__(self, releases, version_json=None):
        self.releases = releases
        self.version_json = version_json or {}
        self.calls = []

    def __call__(self, url, *args, **kwargs):
        self.calls.append(url)
        if url == PYPI_ALL:
            return _Response(json.dumps({"releases": self.releases}).encode())
        if url in self.version_json:
            return _Response(json.dumps(self.version_json[url]).encode())
        raise AssertionError(f"unexpected url {url}")


def _wheel_entry(version, digest):
    name = f"homeassistant-{version}-py3-none-any.whl"
    return {
        "filename": name,
        "url": f"https://files.pythonhosted.org/packages/aa/{name}",
        "digests": {"sha256": digest},
    }


def _zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_latest_stable_ignores_prereleases():
    releases = {"2026.12.0": [], "2027.1.0b1": [], "2026.11.3": []}
    assert latest_stable(releases) == "2026.12.0"


def test_latest_stable_skips_rc_and_dev_and_compares_numerically():
    releases = {
        "2026.9.0": [],
        "2026.10.0": [],
        "2026.10.1rc1": [],
        "2026.10.2.dev3": [],
        "2026.10.1a2": [],
    }
    assert latest_stable(releases) == "2026.10.0"


def test_bump_noop_when_current(tmp_path):
    ha_json = tmp_path / "ha.json"
    original = json.dumps({"version": "2026.12.0", "sha256": "abc"}) + "\n"
    ha_json.write_text(original, encoding="utf-8")
    opener = FakeOpener({"2026.12.0": [], "2027.1.0b1": []})

    assert bump(ha_json, opener=opener) is None
    assert ha_json.read_text(encoding="utf-8") == original


def test_bump_writes_version_and_sha(tmp_path):
    ha_json = tmp_path / "ha.json"
    ha_json.write_text(
        json.dumps({"version": "2026.11.3", "sha256": "old"}) + "\n", encoding="utf-8"
    )
    digest = "f" * 64
    opener = FakeOpener(
        {"2026.11.3": [], "2026.12.0": [], "2027.1.0b1": []},
        version_json={
            _version_url("2026.12.0"): {"urls": [_wheel_entry("2026.12.0", digest)]}
        },
    )

    assert bump(ha_json, opener=opener) == "2026.12.0"
    assert json.loads(ha_json.read_text(encoding="utf-8")) == {
        "version": "2026.12.0",
        "sha256": digest,
    }
    assert ha_json.read_text(encoding="utf-8").endswith("}\n")


def test_component_diff_shows_changed_lines(tmp_path):
    old = _zip_bytes({"homeassistant/components/demo/a.py": b"x = 1\n"})
    new = _zip_bytes({"homeassistant/components/demo/a.py": b"x = 2\n"})
    old_path = tmp_path / "old.whl"
    new_path = tmp_path / "new.whl"
    old_path.write_bytes(old)
    new_path.write_bytes(new)

    text = component_diff(old_path, new_path, ["demo"])

    assert "### demo" in text
    assert "-x = 1" in text
    assert "+x = 2" in text


def test_component_diff_truncates(tmp_path):
    old = _zip_bytes({"homeassistant/components/big/a.py": b""})
    body = "".join(f"line {i}\n" for i in range(1000)).encode()
    new = _zip_bytes({"homeassistant/components/big/a.py": body})
    old_path = tmp_path / "old.whl"
    new_path = tmp_path / "new.whl"
    old_path.write_bytes(old)
    new_path.write_bytes(new)

    text = component_diff(old_path, new_path, ["big"])

    assert "... diff for big truncated after 400 lines" in text
    diff_lines = [
        line for line in text.splitlines()
        if line and not line.startswith("... diff for big")
        and not line.startswith("###")
    ]
    assert len(diff_lines) <= 400


def test_main_prints_nothing_when_current(tmp_path, capsys, monkeypatch):
    (tmp_path / "ha.json").write_text(
        json.dumps({"version": "2026.12.0", "sha256": "abc"}), encoding="utf-8"
    )
    opener = FakeOpener({"2026.12.0": []})
    monkeypatch.setattr("ha_ports_builder.bump.urllib.request.urlopen", opener)

    assert main(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""
