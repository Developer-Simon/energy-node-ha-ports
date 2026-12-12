import hashlib
import io
import json
import zipfile

import pytest

from ha_ports_builder.bump import (
    bump,
    changed_components,
    component_diff,
    latest_stable,
    main,
)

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


def _write_wheels(tmp_path, old_files, new_files):
    old_path = tmp_path / "old.whl"
    new_path = tmp_path / "new.whl"
    old_path.write_bytes(_zip_bytes(old_files))
    new_path.write_bytes(_zip_bytes(new_files))
    return old_path, new_path


def test_changed_components_detects_changed_line(tmp_path):
    old_path, new_path = _write_wheels(
        tmp_path,
        {"homeassistant/components/demo/a.py": b"x = 1\n"},
        {"homeassistant/components/demo/a.py": b"x = 2\n"},
    )

    assert changed_components(old_path, new_path, ["demo"]) == ["demo"]


def test_changed_components_detects_added_file(tmp_path):
    old_path, new_path = _write_wheels(
        tmp_path,
        {"homeassistant/components/demo/a.py": b"x = 1\n"},
        {
            "homeassistant/components/demo/a.py": b"x = 1\n",
            "homeassistant/components/demo/b.py": b"y = 1\n",
        },
    )

    assert changed_components(old_path, new_path, ["demo"]) == ["demo"]


def test_changed_components_empty_when_identical(tmp_path):
    files = {
        "homeassistant/components/demo/a.py": b"x = 1\n",
        "homeassistant/components/demo/manifest.json": b'{"domain": "demo"}\n',
    }
    old_path, new_path = _write_wheels(tmp_path, files, dict(files))

    assert changed_components(old_path, new_path, ["demo"]) == []


def test_changed_components_only_considers_listed_domains(tmp_path):
    old_path, new_path = _write_wheels(
        tmp_path,
        {
            "homeassistant/components/demo/a.py": b"x = 1\n",
            "homeassistant/components/other/a.py": b"x = 1\n",
        },
        {
            "homeassistant/components/demo/a.py": b"x = 1\n",
            "homeassistant/components/other/a.py": b"x = 2\n",
        },
    )

    assert changed_components(old_path, new_path, ["demo"]) == []
    assert changed_components(old_path, new_path, ["other", "demo"]) == ["other"]


@pytest.mark.parametrize(
    "name",
    ["translations/en.json", "translations/de.json", "strings.json", "a.py"],
)
def test_changed_components_detects_files_that_matter(tmp_path, name):
    path = f"homeassistant/components/demo/{name}"
    old_path, new_path = _write_wheels(tmp_path, {path: b"1\n"}, {path: b"2\n"})

    assert changed_components(old_path, new_path, ["demo"]) == ["demo"]


def test_changed_components_ignores_other_languages(tmp_path):
    prefix = "homeassistant/components/demo/translations/"
    old_path, new_path = _write_wheels(
        tmp_path,
        {f"{prefix}ja.json": b"1\n"},
        {f"{prefix}ja.json": b"2\n", f"{prefix}ko.json": b"3\n"},
    )

    assert changed_components(old_path, new_path, ["demo"]) == []


def test_component_diff_leaves_out_other_languages(tmp_path):
    prefix = "homeassistant/components/demo/"
    old_path, new_path = _write_wheels(
        tmp_path,
        {f"{prefix}a.py": b"x = 1\n", f"{prefix}translations/ja.json": b"old\n"},
        {f"{prefix}a.py": b"x = 2\n", f"{prefix}translations/ja.json": b"new\n"},
    )

    text = component_diff(old_path, new_path, ["demo"])

    assert "+x = 2" in text
    assert "ja.json" not in text


def _setup_bump_root(tmp_path, monkeypatch, old_files, new_files, ports=("demo",)):
    """Pin 2026.11.3, offer 2026.12.0 and serve the given wheel contents offline."""
    digest = "f" * 64
    ha_json = tmp_path / "ha.json"
    ha_json.write_text(
        json.dumps({"version": "2026.11.3", "sha256": "old"}) + "\n", encoding="utf-8"
    )
    for port in ports:
        port_dir = tmp_path / "ports" / port
        port_dir.mkdir(parents=True)
        (port_dir / "port.json").write_text("{}", encoding="utf-8")
    opener = FakeOpener(
        {"2026.11.3": [], "2026.12.0": []},
        version_json={
            _version_url("2026.12.0"): {"urls": [_wheel_entry("2026.12.0", digest)]}
        },
    )
    monkeypatch.setattr("ha_ports_builder.bump.urllib.request.urlopen", opener)

    old_path, new_path = _write_wheels(tmp_path, old_files, new_files)

    def fake_download(pin, cache_dir, opener=None):
        return old_path if pin.version == "2026.11.3" else new_path

    monkeypatch.setattr("ha_ports_builder.bump.download_ha_wheel", fake_download)
    return ha_json, digest


def test_main_keeps_pin_when_ported_components_unchanged(tmp_path, capsys, monkeypatch):
    files = {"homeassistant/components/demo/a.py": b"x = 1\n"}
    ha_json, _digest = _setup_bump_root(tmp_path, monkeypatch, files, dict(files))
    original = json.dumps({"version": "2026.11.3", "sha256": "old"}) + "\n"

    assert main(["--root", str(tmp_path)]) == 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no change in the ported components" in captured.err
    assert ha_json.read_text(encoding="utf-8") == original


def test_main_bumps_when_a_ported_component_changed(tmp_path, capsys, monkeypatch):
    old_files = {"homeassistant/components/demo/a.py": b"x = 1\n"}
    new_files = {"homeassistant/components/demo/a.py": b"x = 2\n"}
    ha_json, digest = _setup_bump_root(tmp_path, monkeypatch, old_files, new_files)

    assert main(["--root", str(tmp_path)]) == 0

    assert capsys.readouterr().out == "2026.12.0\n"
    assert json.loads(ha_json.read_text(encoding="utf-8")) == {
        "version": "2026.12.0",
        "sha256": digest,
    }

