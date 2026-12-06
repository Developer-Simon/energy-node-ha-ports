import json
import subprocess

import pytest

from ha_ports_builder.deps import ARCHES, NODE_PYTHON_VERSION, DepWheel, MissingHash, MissingWheel, resolve


def _entry(name, version, url, sha256=None, hash_kind="sha256"):
    info = {"url": url}
    if sha256 is not None:
        info["archive_info"] = {"hashes": {hash_kind: sha256}}
    return {
        "metadata": {"name": name, "version": version},
        "download_info": info,
    }


class FakeRunner:
    """Stands in for subprocess.run: writes a prepared pip report or fails."""

    def __init__(self, report=None, returncode=0, stderr=""):
        self.report = report
        self.returncode = returncode
        self.stderr = stderr
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if self.report is not None:
            path = cmd[cmd.index("--report") + 1]
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(self.report, handle)
        return subprocess.CompletedProcess(cmd, self.returncode, "", self.stderr)


def test_resolve_reads_report():
    runner = FakeRunner(
        report={
            "install": [
                _entry(
                    "numpy", "2.1.0",
                    "https://files.example/numpy-2.1.0-cp313.whl",
                    "aa" * 32,
                ),
                _entry(
                    "aiohttp", "3.11.0",
                    "https://files.example/aiohttp-3.11.0-cp313.whl",
                    "bb" * 32,
                ),
            ]
        }
    )

    wheels = resolve(["aiohttp==3.11.0", "numpy==2.1.0"], "arm64", runner=runner)

    assert wheels == [
        DepWheel(
            name="aiohttp",
            version="3.11.0",
            filename="aiohttp-3.11.0-cp313.whl",
            url="https://files.example/aiohttp-3.11.0-cp313.whl",
            sha256="bb" * 32,
        ),
        DepWheel(
            name="numpy",
            version="2.1.0",
            filename="numpy-2.1.0-cp313.whl",
            url="https://files.example/numpy-2.1.0-cp313.whl",
            sha256="aa" * 32,
        ),
    ]


def test_excludes_base_packages():
    runner = FakeRunner(
        report={
            "install": [
                _entry("paho_mqtt", "2.1.0", "https://files.example/paho-2.1.0.whl", "cc" * 32),
                _entry(
                    "Energy-Node-Common", "1.0.0",
                    "https://files.example/energy_node_common-1.0.0.whl", "dd" * 32,
                ),
                _entry("aiohttp", "3.11.0", "https://files.example/aiohttp.whl", "ee" * 32),
            ]
        }
    )

    wheels = resolve(["aiohttp==3.11.0"], "amd64", runner=runner)

    assert [wheel.name for wheel in wheels] == ["aiohttp"]


def test_missing_wheel():
    runner = FakeRunner(
        returncode=1,
        stderr="ERROR: No matching distribution found for foo==1.0\n",
    )

    with pytest.raises(MissingWheel) as excinfo:
        resolve(["foo==1.0"], "arm64", runner=runner)

    assert excinfo.value.package == "foo"


def test_missing_sha256():
    runner = FakeRunner(
        report={
            "install": [
                _entry("aiohttp", "3.11.0", "https://files.example/aiohttp.whl", "ff" * 16, hash_kind="md5"),
            ]
        }
    )

    with pytest.raises(MissingHash) as excinfo:
        resolve(["aiohttp==3.11.0"], "amd64", runner=runner)

    assert excinfo.value.package == "aiohttp"


def test_command_has_platform_tags():
    runner = FakeRunner(report={"install": []})

    resolve(["aiohttp==3.11.0"], "arm64", runner=runner)

    cmd = runner.calls[0]
    platforms = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--platform"]
    assert platforms == list(ARCHES["arm64"])
    assert "--only-binary=:all:" in cmd
    assert cmd[cmd.index("--python-version") + 1] == NODE_PYTHON_VERSION
    assert cmd[cmd.index("--implementation") + 1] == "cp"
    assert cmd[cmd.index("--abi") + 1] == "cp313"
    assert cmd[-1] == "aiohttp==3.11.0"


def _write_pure_wheel(folder, name, version, requires_python):
    """A minimal py3-none-any wheel, enough for pip to read its metadata."""
    import zipfile

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    dist = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            f"{dist}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            f"Requires-Python: {requires_python}\n",
        )
        zf.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        zf.writestr(f"{dist}/RECORD", "")
    return path


def test_download_accepts_pure_wheel_requiring_later_patch(tmp_path, monkeypatch):
    """Regression: pynina 1.0.x requires Python >=3.13.2, which a bare 3.13 target rejected."""
    from ha_ports_builder.deps import download_wheels

    index = tmp_path / "index"
    _write_pure_wheel(index, "tinypkg", "1.0", ">=3.13.2")
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(index))

    downloaded = download_wheels(["tinypkg"], "arm64", tmp_path / "out")

    assert [path.name for path in downloaded] == ["tinypkg-1.0-py3-none-any.whl"]
    assert downloaded[0].exists()


def test_download_targets_node_python_patch_version(tmp_path):
    from ha_ports_builder.deps import NODE_PYTHON_VERSION, download_wheels

    runner = FakeRunner()
    download_wheels(["tinypkg"], "arm64", tmp_path / "out", runner=runner)

    cmd = runner.calls[0]
    assert NODE_PYTHON_VERSION == "3.13.5"
    assert cmd[cmd.index("--python-version") + 1] == "3.13.5"


def test_missing_wheel_keeps_pip_output(tmp_path):
    from ha_ports_builder.deps import MissingWheel, download_wheels

    stderr = (
        "ERROR: Ignored the following versions that require a different python version: 1.0.4 Requires-Python >=3.13.2\n"
        "ERROR: No matching distribution found for pynina==1.0.4\n"
    )
    runner = FakeRunner(returncode=1, stderr=stderr)

    with pytest.raises(MissingWheel) as info:
        download_wheels(["pynina==1.0.4"], "arm64", tmp_path / "out", runner=runner)

    assert info.value.package == "pynina"
    assert "Requires-Python >=3.13.2" in info.value.output
