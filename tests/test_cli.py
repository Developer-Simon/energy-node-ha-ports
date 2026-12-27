import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from ha_ports_builder.__main__ import main
from ha_ports_builder.catalog import write_catalog

REPO = Path(__file__).resolve().parent.parent
HA_VERSION = "2026.12.0"
WHEEL_NAME = f"homeassistant-{HA_VERSION}-py3-none-any.whl"


def make_root(root: Path, wheel_bytes: bytes) -> None:
    root.mkdir(parents=True)
    sha = hashlib.sha256(wheel_bytes).hexdigest()
    (root / "ha.json").write_text(
        json.dumps({"version": HA_VERSION, "sha256": sha}), encoding="utf-8"
    )
    shutil.copyfile(REPO / "rules.json", root / "rules.json")
    (root / "layer.json").write_text(
        json.dumps(
            {
                "repo": "https://github.com/Developer-Simon/energy-node",
                "ref": "8da817bc7c8a25bb7f199b0e6ab5c86021acd60b",
                "layer_min": "0.6.1-pre.1",
            }
        ),
        encoding="utf-8",
    )
    port_dir = root / "ports" / "demo"
    port_dir.mkdir(parents=True)
    (port_dir / "port.json").write_text(
        json.dumps(
            {
                "domain": "demo",
                "revision": 1,
                "requires_python": ">=3.12",
                "extra_requirements": [],
                "smoke_record": {},
            }
        ),
        encoding="utf-8",
    )
    (port_dir / "devices.schema.json").write_text(
        json.dumps({"type": "array", "items": {"type": "object"}}), encoding="utf-8"
    )
    (port_dir / "service.json").write_text(
        json.dumps(
            {
                "title": {"de": "Demo", "en": "Demo"},
                "description": {"de": "Demo.", "en": "Demo."},
                "poll_floor_s": 60,
            }
        ),
        encoding="utf-8",
    )


def make_wheel(path: Path, init_text: str) -> bytes:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("homeassistant/components/demo/__init__.py", init_text)
        zf.writestr(
            "homeassistant/components/demo/manifest.json",
            json.dumps({"domain": "demo", "requirements": []}),
        )
    return path.read_bytes()


@pytest.fixture
def no_network(monkeypatch):
    monkeypatch.setattr("ha_ports_builder.__main__.resolve", lambda reqs, arch: [])


def test_cli_reports_rewrite_problems(tmp_path, capsys, no_network):
    cache = tmp_path / "cache"
    cache.mkdir()
    wheel_bytes = make_wheel(
        cache / WHEEL_NAME, "import homeassistant.x\n"
    )
    root = tmp_path / "root"
    make_root(root, wheel_bytes)
    out = tmp_path / "out"

    code = main(
        [
            "--root", str(root),
            "build", "demo",
            "--out", str(out),
            "--cache", str(cache),
        ]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "__init__.py:1" in err
    assert "unsupported import form" in err
    assert not (out / "catalog.json").exists()


def test_cli_rejects_polling_for_unknown_coordinator(tmp_path, capsys, no_network):
    cache = tmp_path / "cache"
    cache.mkdir()
    wheel_bytes = make_wheel(cache / WHEEL_NAME, "VALUE = 1\n")
    root = tmp_path / "root"
    make_root(root, wheel_bytes)
    service_path = root / "ports" / "demo" / "service.json"
    service = json.loads(service_path.read_text(encoding="utf-8"))
    service["polling"] = {"interval": {"default_s": 300, "targets": ["coordinator:Gone"]}}
    service_path.write_text(json.dumps(service), encoding="utf-8")

    code = main(
        ["--root", str(root), "build", "demo", "--out", str(tmp_path / "out"), "--cache", str(cache)]
    )

    assert code == 1
    assert "demo: polling names coordinators that are not in the code: Gone" in capsys.readouterr().err


def test_cli_unknown_domain_exits_2(tmp_path, capsys, no_network):
    cache = tmp_path / "cache"
    cache.mkdir()
    wheel_bytes = make_wheel(cache / WHEEL_NAME, "x = 1\n")
    root = tmp_path / "root"
    make_root(root, wheel_bytes)

    code = main(
        ["--root", str(root), "build", "missing", "--cache", str(cache), "--out", str(tmp_path / "out")]
    )

    assert code == 2
    assert "missing" in capsys.readouterr().err


def _keypair(tmp_path: Path, name: str) -> tuple[Path, Path]:
    key = tmp_path / f"{name}.pem"
    pub = tmp_path / f"{name}.pub.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )
    return key, pub


def test_cli_sign_checks_against_repo_key(tmp_path, monkeypatch, capsys):
    signer_key, signer_pub = _keypair(tmp_path, "signer")
    _, other_pub = _keypair(tmp_path, "other")
    catalog = tmp_path / "catalog.json"
    write_catalog({"format": 2, "ports": []}, catalog)

    monkeypatch.setattr("ha_ports_builder.__main__.PUBLIC_KEY", other_pub)
    code = main(["sign", str(catalog), "--key", str(signer_key)])

    assert code == 1
    assert "does not verify" in capsys.readouterr().err
    assert (tmp_path / "catalog.json.sig").is_file()

    monkeypatch.setattr("ha_ports_builder.__main__.PUBLIC_KEY", signer_pub)
    code = main(["sign", str(catalog), "--key", str(signer_key)])

    assert code == 0
    assert "verified" in capsys.readouterr().out
