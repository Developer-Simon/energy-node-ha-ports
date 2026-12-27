import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import ha_ports_builder.expert as expert
from ha_ports_builder import hacs
from ha_ports_builder.github_source import Source, SourceError
from ha_ports_builder.wheel import port_version

REPO = Path(__file__).resolve().parent.parent
HA_VERSION = "2026.12.0"
DOMAIN = "nina"
REPO_NAME = "owner/nina"
COMMIT = "a" * 40
ARCHIVE_SHA = "cd" * 32


def make_root(root: Path, curated: list[str] | None = None) -> Path:
    root.mkdir(parents=True)
    (root / "ha.json").write_text(
        json.dumps({"version": HA_VERSION, "sha256": "ab" * 32}), encoding="utf-8"
    )
    (root / "rules.json").write_text((REPO / "rules.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "layer.json").write_text(
        json.dumps(
            {
                "repo": "https://github.com/Developer-Simon/energy-node",
                "ref": "fb0eb1c4a52af813f7725938985f75f9a7aff813",
                "layer_min": "0.6.1-pre.1",
            }
        ),
        encoding="utf-8",
    )
    if curated is not None:
        (root / "curated.json").write_text(json.dumps(curated), encoding="utf-8")
    return root


def make_resolve(release: bool = True, license: str | None = "MIT"):
    def resolve(repo, ref, opener, token):
        return Source(
            repo=REPO_NAME,
            ref="v1.2.0" if release else None,
            commit=COMMIT,
            release=release,
            license=license,
        )

    return resolve


def make_fetch(manifest: dict, hacs_json: dict | None = None, code: str = "VALUE = 1\n"):
    def fetch(source, dest, domain=None, opener=None):
        component = Path(dest) / DOMAIN
        component.mkdir(parents=True)
        (component / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (component / "__init__.py").write_text(code, encoding="utf-8")
        source.hacs = dict(hacs_json or {})
        return component, ARCHIVE_SHA

    return fetch


def fake_build(rewritten, port, ha, layer, requirements, out_dir, version=None):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    version = version or port_version(ha, port)
    wheel = out_dir / f"energy_node_ha_{port.domain}-{version}-py3-none-any.whl"
    wheel.write_bytes(b"port wheel")
    return wheel


class FakeRunner:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if "download" in cmd:
            target = Path(cmd[cmd.index("-d") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "aiohttp-3.11.0-py3-none-any.whl").write_bytes(b"dep")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture(autouse=True)
def fake_layer(monkeypatch):
    """Without the layer module installed the missing names check is faked, the wheel is not built."""
    monkeypatch.setattr(expert, "_missing_names", lambda path: [])
    monkeypatch.setattr(expert, "build_port_wheel", fake_build)


def run_hacs(tmp_path, manifest=None, *, root=None, hacs_json=None, release=True,
             license="MIT", runner=None, listed=True, **kwargs):
    root = root or make_root(tmp_path / "root")
    options = dict(
        root=root,
        arch="arm64",
        out=tmp_path / "out",
        listed=listed,
        runner=runner or FakeRunner(),
        resolver=make_resolve(release=release, license=license),
        fetcher=make_fetch(
            manifest if manifest is not None else {"domain": DOMAIN, "name": "Nina", "requirements": []},
            hacs_json,
        ),
    )
    options.update(kwargs)
    return hacs.run(REPO_NAME, **options)


def test_hacs_ok_port_json_has_source(tmp_path):
    out = tmp_path / "out"
    report = run_hacs(tmp_path, {"domain": DOMAIN, "name": "Nina", "requirements": ["pynina==0.3.6"]}, out=out)

    assert report["status"] == "ok", report
    assert report["pretest"] == "skipped"
    assert report["port_dir"] == str(out)
    expected_source = {
        "kind": "hacs",
        "repo": REPO_NAME,
        "listed": True,
        "ref": "v1.2.0",
        "commit": COMMIT,
        "release": True,
        "archive_sha256": ARCHIVE_SHA,
        "license": "MIT",
    }
    assert report["source"] == expected_source
    data = json.loads((out / "port.json").read_text(encoding="utf-8"))
    assert data["source"] == expected_source
    assert data["expert"] is True
    assert data["version"] == f"0.0.0+hacs.{COMMIT[:12]}"
    assert data["manifest"]["ha_port"]["expert"] is True
    assert data["manifest"]["ha_port"]["hacs"] is True
    assert data["manifest"]["ha_port"]["title"] == {"de": "Nina", "en": "Nina"}
    assert data["manifest"]["ha_port"]["description"]["de"] == "HACS, experimentell, nicht signiert"
    assert data["manifest"]["ha_port"]["description"]["en"] == "HACS, experimental, not signed"
    assert (out / f"energy_node_ha_{DOMAIN}-0.0.0+hacs.{COMMIT[:12]}-py3-none-any.whl").is_file()
    assert report["devices_hint"] is not None
    assert report["polling_hint"]["suggestion"] == {"interval": None, "diagnostic": None}
    assert (out / "devices_hint.json").is_file()


def test_hacs_never_runs_pretest(tmp_path):
    runner = FakeRunner()
    report = run_hacs(tmp_path, runner=runner)

    assert report["status"] == "ok"
    assert not any("energy_node_common.ha.smoke" in call for call in runner.calls)
    assert not any("install" in call for call in runner.calls)


def test_hacs_rejects_bluetooth(tmp_path):
    report = run_hacs(tmp_path, {"domain": DOMAIN, "name": "Nina", "bluetooth": [{"local_name": "X*"}]})

    assert report["status"] == "rejected"
    assert report["reason"] == "HARDWARE_DISCOVERY"
    assert report["source"]["commit"] == COMMIT
    assert report["port_dir"] is None


def test_hacs_warns_shadows_curated(tmp_path):
    root = make_root(tmp_path / "root", curated=[DOMAIN])
    report = run_hacs(tmp_path, root=root)

    assert report["status"] == "ok"
    assert any(w.startswith("SHADOWS_CURATED") for w in report["warnings"])


def test_hacs_warns_ha_newer(tmp_path):
    report = run_hacs(tmp_path, hacs_json={"homeassistant": "2099.1.0"})

    assert report["status"] == "ok"
    assert any(w.startswith("HA_NEWER") for w in report["warnings"])


def test_hacs_warns_no_release_and_no_license(tmp_path):
    report = run_hacs(tmp_path, release=False, license=None)

    assert report["status"] == "ok"
    assert any(w.startswith("NO_RELEASE") for w in report["warnings"])
    assert any(w.startswith("NO_LICENSE") for w in report["warnings"])
    assert report["source"]["ref"] is None
    assert report["source"]["license"] is None


def test_hacs_warns_not_listed(tmp_path):
    report = run_hacs(tmp_path, listed=False)

    assert report["status"] == "ok"
    assert any(w.startswith("NOT_LISTED") for w in report["warnings"])
    assert report["source"]["listed"] is False


def test_hacs_missing_names_issue_url_label_hacs(tmp_path, monkeypatch):
    monkeypatch.setattr(expert, "_missing_names", lambda path: ["const.NOT_THERE"])
    report = run_hacs(tmp_path)

    assert report["status"] == "failed"
    assert report["reason"] == "MISSING_NAMES"
    assert report["missing_names"] == ["const.NOT_THERE"]
    assert report["source"]["commit"] == COMMIT
    url = urlsplit(report["issue_url"])
    assert url.netloc + url.path == "github.com/Developer-Simon/energy-node-ha-ports/issues/new"
    query = parse_qs(url.query)
    assert query["labels"] == ["hacs"]
    assert query["title"] == [f"HACS: {REPO_NAME} ({DOMAIN}) fails on layer for HA {HA_VERSION}"]
    assert "const.NOT_THERE" in query["body"][0]


@pytest.mark.parametrize(
    "requirement",
    [
        "git+https://example.invalid/pkg.git",
        "pkg @ https://example.invalid/pkg.tar.gz",
        "./local-package",
        "-r other.txt",
        "pkg==1.0; python_version < '3'",
        "--index-url https://example.invalid/simple",
    ],
)
def test_hacs_rejects_url_requirement(tmp_path, requirement):
    runner = FakeRunner()
    report = run_hacs(
        tmp_path,
        {"domain": DOMAIN, "name": "Nina", "requirements": [requirement]},
        runner=runner,
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "REQUIREMENTS"
    assert not any("download" in call for call in runner.calls)
    assert not (tmp_path / "out").exists()


def test_hacs_source_error_maps_to_failed_with_code(tmp_path):
    def rate_limited(repo, ref, opener, token):
        raise SourceError("GITHUB_RATE_LIMIT", "limit reached until 12:00")

    report = run_hacs(tmp_path, resolver=rate_limited)

    assert report["status"] == "failed"
    assert report["reason"] == "GITHUB_RATE_LIMIT"
    assert report["issue_url"] is None
    assert not (tmp_path / "out").exists()


def test_hacs_multiple_domains_is_rejected_with_list(tmp_path):
    def several(source, dest, domain=None, opener=None):
        raise SourceError("MULTIPLE_DOMAINS", "pick one", domains=["a_one", "b_two"])

    report = run_hacs(tmp_path, fetcher=several)

    assert report["status"] == "rejected"
    assert report["reason"] == "MULTIPLE_DOMAINS"
    assert report["domains"] == ["a_one", "b_two"]


def test_hacs_token_is_not_written_to_report(tmp_path):
    secret = "ghp_secrettoken"
    report = run_hacs(tmp_path, token=secret)

    assert report["status"] == "ok"
    assert secret not in json.dumps(report)
    assert secret not in (tmp_path / "out" / "port.json").read_text(encoding="utf-8")


def run_with_code(tmp_path, monkeypatch, code, files=()):
    """Run a HACS build and return the report, the wheel requirements and the pip calls."""
    seen = []

    def build(rewritten, port, ha, layer, requirements, out_dir, version=None):
        seen.extend(requirements)
        return fake_build(rewritten, port, ha, layer, requirements, out_dir, version=version)

    monkeypatch.setattr(expert, "build_port_wheel", build)
    inner = make_fetch({"domain": DOMAIN, "name": "Nina", "requirements": []}, code=code)

    def fetch(source, dest, domain=None, opener=None):
        component, sha = inner(source, dest, domain=domain, opener=opener)
        for name, text in files:
            (component / name).write_text(text, encoding="utf-8")
        return component, sha

    runner = FakeRunner()
    report = run_hacs(tmp_path, runner=runner, fetcher=fetch)
    downloaded = [arg for call in runner.calls if "download" in call for arg in call]
    return report, seen, downloaded


def test_hacs_adds_undeclared_ha_package(tmp_path, monkeypatch):
    report, wheel_reqs, downloaded = run_with_code(tmp_path, monkeypatch, "import async_timeout\n")
    assert report["status"] == "ok"
    assert wheel_reqs == ["async-timeout"]
    assert "async-timeout" in downloaded


def test_hacs_import_only_in_config_flow_adds_nothing(tmp_path, monkeypatch):
    report, wheel_reqs, _ = run_with_code(
        tmp_path, monkeypatch, "VALUE = 1\n", files=[("config_flow.py", "import voluptuous\n")]
    )
    assert report["status"] == "ok"
    assert wheel_reqs == []
