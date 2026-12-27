import json
import subprocess
from pathlib import Path

import pytest

import ha_ports_builder.expert as expert
from ha_ports_builder.fetch import FetchError
from ha_ports_builder.wheel import port_version

REPO = Path(__file__).resolve().parent.parent
HA_VERSION = "2026.12.0"


def make_root(root: Path, ports: tuple[str, ...] = ()) -> Path:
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
    for domain in ports:
        port_dir = root / "ports" / domain
        port_dir.mkdir(parents=True)
        (port_dir / "port.json").write_text("{}", encoding="utf-8")
    return root


def make_fetch(manifest: dict, code: str = "VALUE = 1\n"):
    def fetch(pin, domain, dest):
        component = Path(dest) / domain
        component.mkdir(parents=True)
        (component / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (component / "__init__.py").write_text(code, encoding="utf-8")
        return component

    return fetch


def fake_build(rewritten, port, ha, layer, requirements, out_dir, version=None):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel = out_dir / f"energy_node_ha_{port.domain}-{version or port_version(ha, port)}-py3-none-any.whl"
    wheel.write_bytes(b"port wheel")
    return wheel


class FakeRunner:
    """Stands in for subprocess.run: pip download writes wheels, smoke returns a code."""

    def __init__(self, download_fails: str | None = None, smoke_code: int = 0):
        self.download_fails = download_fails
        self.smoke_code = smoke_code
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if "download" in cmd:
            if self.download_fails:
                stderr = f"ERROR: No matching distribution found for {self.download_fails}"
                return subprocess.CompletedProcess(cmd, 1, "", stderr)
            target = Path(cmd[cmd.index("-d") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "pynina-0.3.6-py3-none-any.whl").write_bytes(b"dep")
            (target / "aiohttp-3.11.0-py3-none-any.whl").write_bytes(b"dep2")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "energy_node_common.ha.smoke" in cmd:
            return subprocess.CompletedProcess(cmd, self.smoke_code, "smoke output", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture(autouse=True)
def no_layer(monkeypatch):
    """The builder imports the layer lazily. Tests fake it so they run without energy_node_common."""
    monkeypatch.setattr(expert, "_missing_names", lambda path: [])
    monkeypatch.setattr(
        expert, "_issue_url", lambda domain, ha_version, python_version, missing, error: "https://issues.test/new"
    )
    monkeypatch.setattr(expert, "build_port_wheel", fake_build)


def run_expert(tmp_path, root, manifest, runner=None, **kwargs):
    options = dict(
        root=root,
        arch="arm64",
        out=tmp_path / "out",
        pretest=False,
        runner=runner or FakeRunner(),
        fetch=make_fetch(manifest),
    )
    options.update(kwargs)
    return expert.run("nina", **options)


def test_expert_rejects_curated(tmp_path):
    root = make_root(tmp_path / "root", ports=("forecast_solar",))

    def never_fetch(pin, domain, dest):
        raise AssertionError("curated domains are not fetched")

    report = expert.run(
        "forecast_solar",
        root=root,
        arch="arm64",
        out=tmp_path / "out",
        pretest=False,
        runner=FakeRunner(),
        fetch=never_fetch,
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "CURATED"
    assert report["issue_url"] is None


def test_expert_rejects_dependency_has_issue_url(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "dependencies": ["mqtt"], "requirements": []},
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "DEPENDENCIES"
    assert report["issue_url"] == "https://issues.test/new"


def test_expert_rejects_bluetooth(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(tmp_path, root, {"domain": "nina", "name": "Nina", "bluetooth": [{"local_name": "X*"}]})

    assert report["status"] == "rejected"
    assert report["reason"] == "HARDWARE_DISCOVERY"
    assert "bluetooth" in report["detail"]
    assert report["issue_url"] == "https://issues.test/new"


def test_expert_rejects_unsupported_type_has_issue_url(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "integration_type": "hardware", "requirements": []},
    )

    assert report["reason"] == "UNSUPPORTED_TYPE"
    assert report["issue_url"] == "https://issues.test/new"


def test_expert_rejects_dependency_outside_allowlist(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "dependencies": ["mqtt"], "requirements": []},
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "DEPENDENCIES"
    assert "mqtt" in report["detail"]


def test_expert_warns_on_push(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "iot_class": "local_push", "requirements": []},
    )

    assert report["status"] == "ok"
    assert any("push" in warning for warning in report["warnings"])


def test_expert_missing_names_has_issue_url(tmp_path, monkeypatch):
    root = make_root(tmp_path / "root")
    monkeypatch.setattr(expert, "_missing_names", lambda path: ["const.NOT_THERE"])
    report = run_expert(tmp_path, root, {"domain": "nina", "name": "Nina", "requirements": []})

    assert report["status"] == "failed"
    assert report["reason"] == "MISSING_NAMES"
    assert report["missing_names"] == ["const.NOT_THERE"]
    assert report["issue_url"] == "https://issues.test/new"


def test_expert_no_wheel_fails_with_package(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": ["pynina==0.3.6"]},
        runner=FakeRunner(download_fails="pynina"),
    )

    assert report["status"] == "failed"
    assert report["reason"] == "NO_WHEEL pynina"
    assert report["issue_url"] == "https://issues.test/new"
    assert "No matching distribution found for pynina" in report["detail"]


def test_expert_ok_writes_port_json(tmp_path):
    root = make_root(tmp_path / "root")
    out = tmp_path / "out"
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": ["pynina==0.3.6"]},
        out=out,
        pretest=True,
        python_version=(3, 13),
    )

    assert report["status"] == "ok"
    assert report["pretest"] == "ok"
    assert report["port_dir"] == str(out)
    assert report["issue_url"] is None
    data = json.loads((out / "port.json").read_text(encoding="utf-8"))
    assert data["format"] == 1
    assert data["expert"] is True
    assert data["domain"] == "nina"
    assert data["version"] == f"{HA_VERSION}.post0"
    assert data["ha_version"] == HA_VERSION
    assert data["requires_python"] == ">=3.13"
    assert data["layer_min"] == "0.6.1-pre.1"
    assert data["wheel"]["filename"] == f"energy_node_ha_nina-{HA_VERSION}.post0-py3-none-any.whl"
    assert len(data["wheel"]["sha256"]) == 64
    assert [dep["filename"] for dep in data["deps"]] == [
        "aiohttp-3.11.0-py3-none-any.whl",
        "pynina-0.3.6-py3-none-any.whl",
    ]
    assert data["manifest"]["ha_port"]["expert"] is True
    assert data["manifest"]["ha_port"]["domain"] == "nina"
    assert data["manifest"]["ha_port"]["title"] == {"de": "Nina", "en": "Nina"}
    assert data["built"]["arch"] == "arm64"
    assert "devices_sha256" not in data


def test_expert_pretest_skipped_on_old_python(tmp_path):
    root = make_root(tmp_path / "root")
    runner = FakeRunner()
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": []},
        runner=runner,
        pretest=True,
        python_version=(3, 12),
    )

    assert report["status"] == "ok"
    assert report["pretest"] == "skipped"
    assert not any("energy_node_common.ha.smoke" in call for call in runner.calls)


def test_components_marks_curated(tmp_path, monkeypatch):
    root = make_root(tmp_path / "root", ports=("forecast_solar",))
    monkeypatch.setattr(expert, "list_components", lambda pin, opener=None: ["abode", "forecast_solar"])

    rows = expert.components(root)

    assert rows == [
        {"domain": "abode", "curated": False},
        {"domain": "forecast_solar", "curated": True},
    ]


def test_expert_after_dependencies_are_optional(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "after_dependencies": ["ha_washdata", "zone"], "requirements": []},
    )

    assert report["status"] == "ok", report
    assert report["warnings"] == [
        "OPTIONAL_DEPENDENCIES: ha_washdata is not available on the node, the integration runs without it"
    ]


def test_expert_allows_allowlisted_dependencies(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "dependencies": ["http"], "after_dependencies": ["zone"], "requirements": []},
    )

    assert report["status"] == "ok"


def test_expert_manifest_only_component_is_rejected_without_crash(tmp_path):
    root = make_root(tmp_path / "root")

    def manifest_only(pin, domain, dest):
        component = Path(dest) / domain
        component.mkdir(parents=True)
        (component / "manifest.json").write_text(
            json.dumps({"domain": domain, "name": "Blinds"}), encoding="utf-8"
        )
        return component

    report = expert.run(
        "nina", root=root, arch="arm64", out=tmp_path / "out",
        pretest=False, runner=FakeRunner(), fetch=manifest_only,
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "NO_CODE"
    assert report["issue_url"] == "https://issues.test/new"


def _fetch_raising(exc):
    def fetch(pin, domain, dest):
        raise exc
    return fetch


@pytest.mark.parametrize(
    "reason, setup",
    [
        ("INTERNAL", lambda mp, root: {"fetch": _fetch_raising(RuntimeError("boom"))}),
        ("FETCH", lambda mp, root: {"fetch": _fetch_raising(FetchError("cannot read the wheel"))}),
        ("CONFIG", lambda mp, root: _broken_ha_json(root)),
        ("REWRITE", lambda mp, root: {"fetch": make_fetch({"domain": "nina", "requirements": []}, "import homeassistant\n")}),
        ("DOWNLOAD", lambda mp, root: {"runner": _failing_download("network unreachable")}),
        ("NO_WHEEL", lambda mp, root: {"runner": FakeRunner(download_fails="pynina")}),
        ("PRETEST", lambda mp, root: {"runner": FakeRunner(smoke_code=1), "pretest": True, "python_version": (3, 13)}),
        ("BUILD", lambda mp, root: (mp.setattr(expert, "build_port_wheel", _raising_build) or {})),
        ("MISSING_NAMES", lambda mp, root: (mp.setattr(expert, "_missing_names", lambda path: ["const.X"]) or {})),
    ],
)
def test_every_failure_offers_an_issue_draft(tmp_path, monkeypatch, reason, setup):
    root = make_root(tmp_path / "root")
    options = setup(monkeypatch, root) or {}
    options.setdefault("fetch", make_fetch({"domain": "nina", "name": "Nina", "requirements": ["pynina==0.3.6"]}))
    options.setdefault("runner", FakeRunner())
    options.setdefault("pretest", False)

    report = expert.run("nina", root=root, arch="arm64", out=tmp_path / "out", **options)

    assert report["status"] == "failed", report
    assert report["reason"].startswith(reason), report
    assert report["issue_url"] == "https://issues.test/new"
    assert report["port_dir"] is None


def _failing_download(stderr):
    def runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", stderr)
    return runner


def _raising_build(*args, **kwargs):
    from ha_ports_builder.wheel import WheelError
    raise WheelError("pip wheel failed")


def _broken_ha_json(root):
    (root / "ha.json").write_text("not json", encoding="utf-8")
    return {}


HINT_CODE = '''
from homeassistant.const import CONF_HOST

async def async_setup_entry(hass, entry):
    host = entry.data[CONF_HOST]
    interval = entry.options.get("interval", 60)
    return host, interval
'''


def test_expert_ok_report_has_devices_hint(tmp_path):
    root = make_root(tmp_path / "root")
    out = tmp_path / "out"
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": []},
        out=out,
        fetch=make_fetch({"domain": "nina", "name": "Nina", "requirements": []}, HINT_CODE),
    )

    assert report["status"] == "ok"
    hint = report["devices_hint"]
    assert [(k["key"], k["where"], k["required"]) for k in hint["keys"]] == [
        ("host", "data", True),
        ("interval", "options", False),
    ]
    assert hint["keys"][1]["default"] == 60
    assert hint["warnings"] == []
    assert json.loads((out / "devices_hint.json").read_text(encoding="utf-8")) == hint


def test_expert_ok_without_keys_has_empty_hint(tmp_path):
    root = make_root(tmp_path / "root")
    out = tmp_path / "out"
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": []},
        out=out,
    )

    assert report["status"] == "ok"
    assert report["devices_hint"] == {"keys": [], "warnings": []}
    assert json.loads((out / "devices_hint.json").read_text(encoding="utf-8")) == {"keys": [], "warnings": []}


def test_expert_rejected_has_no_hint(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "dependencies": ["mqtt"], "requirements": []},
    )

    assert report["status"] == "rejected"
    assert report["devices_hint"] is None


def test_expert_hint_scan_error_does_not_fail_build(tmp_path, monkeypatch):
    root = make_root(tmp_path / "root")

    def broken_scan(component_dir):
        raise RuntimeError("scanner broke")

    monkeypatch.setattr(expert, "scan_entry_keys", broken_scan)
    out = tmp_path / "out"
    report = run_expert(
        tmp_path,
        root,
        {"domain": "nina", "name": "Nina", "requirements": []},
        out=out,
    )

    assert report["status"] == "ok"
    assert report["devices_hint"] == {"keys": [], "warnings": ["scan_failed"]}
    assert json.loads((out / "devices_hint.json").read_text(encoding="utf-8")) == report["devices_hint"]


def test_expert_adds_no_ha_package(tmp_path, monkeypatch):
    seen = []

    def build(rewritten, port, ha, layer, requirements, out_dir, version=None):
        seen.extend(requirements)
        return fake_build(rewritten, port, ha, layer, requirements, out_dir, version=version)

    monkeypatch.setattr(expert, "build_port_wheel", build)
    root = make_root(tmp_path / "root")
    options = dict(
        root=root,
        arch="arm64",
        out=tmp_path / "out",
        pretest=False,
        runner=FakeRunner(),
        fetch=make_fetch({"domain": "nina", "name": "Nina", "requirements": []}, code="import async_timeout\n"),
    )
    report = expert.run("nina", **options)
    assert report["status"] == "ok"
    assert "async-timeout" not in seen


COORDINATOR_CODE = """
from datetime import timedelta
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator


class LiveCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass):
        super().__init__(hass, None, name="x", update_interval=timedelta(minutes=5))
"""


def test_expert_ok_report_has_polling_hint(tmp_path):
    root = make_root(tmp_path / "root")
    manifest = {"domain": "nina", "name": "Nina", "requirements": []}
    report = run_expert(tmp_path, root, manifest, fetch=make_fetch(manifest, COORDINATOR_CODE))

    assert report["status"] == "ok"
    assert report["polling_hint"] == {
        "coordinators": [{"name": "LiveCoordinator", "interval_s": 300}],
        "keys": [],
        "suggestion": {
            "interval": {"target": "coordinator:*", "default_s": 300},
            "diagnostic": None,
        },
    }
    # The mapping is the user's choice, the installer writes it into the manifest.
    port_json = json.loads((tmp_path / "out" / "port.json").read_text(encoding="utf-8"))
    assert "polling" not in port_json["manifest"]


def test_expert_rejected_has_no_polling_hint(tmp_path):
    root = make_root(tmp_path / "root")
    report = run_expert(tmp_path, root, {"domain": "nina", "name": "Nina", "usb": []})
    assert report["status"] == "rejected"
    assert report["polling_hint"] is None


def test_expert_polling_scan_error_does_not_fail_build(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(expert, "polling_hint", broken)
    root = make_root(tmp_path / "root")
    report = run_expert(tmp_path, root, {"domain": "nina", "name": "Nina", "requirements": []})
    assert report["status"] == "ok"
    assert report["polling_hint"] is None
