import json
import sys
import textwrap

import pytest

from ha_ports_builder.smoke import main

PACKAGE = "energy_node_ha_fake"

PORT_JSON = {
    "domain": "fake",
    "revision": 1,
    "requires_python": ">=3.12",
    "extra_requirements": [],
    "smoke_record": {"id": "smoke", "name": "Smoke", "data": {}, "options": {}},
}


@pytest.fixture(autouse=True)
def clean_modules():
    def drop():
        for name in list(sys.modules):
            if name == PACKAGE or name.startswith(PACKAGE + "."):
                del sys.modules[name]

    drop()
    yield
    drop()


def make_package(root, init_text, extra=None):
    package = root / PACKAGE
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(textwrap.dedent(init_text), encoding="utf-8")
    (package / "port.json").write_text(json.dumps(PORT_JSON), encoding="utf-8")
    for name, text in (extra or {}).items():
        (package / name).write_text(textwrap.dedent(text), encoding="utf-8")


@pytest.fixture
def pkg(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))

    def install(init_text, extra=None):
        make_package(tmp_path, init_text, extra)

    return install


OK_SETUP = """
    import json

    async def async_setup_entry(hass, entry):
        client = hass.config_entries.writer.client
        client.publish(
            "homeassistant/sensor/fake/x/config",
            payload=json.dumps({"state_topic": "smoke/fake/x"}),
        )
        client.publish("smoke/fake/x", payload="1")
        return True
"""


def test_static_ok(pkg, capsys):
    pkg("x = 1\n")
    assert main(["fake", "--static-only"]) == 0


def test_static_import_error_names_module(pkg, capsys):
    pkg(
        "x = 1\n",
        extra={"broken.py": "from energy_node_common.ha.nope import x\n"},
    )
    assert main(["fake", "--static-only"]) == 1
    err = capsys.readouterr().err
    assert "energy_node_ha_fake.broken" in err


def test_live_network_error_exit_3(pkg, capsys):
    pkg(
        """
        import aiohttp
        from energy_node_common.ha.exceptions import ConfigEntryNotReady

        async def async_setup_entry(hass, entry):
            try:
                raise aiohttp.ClientConnectionError("no route to host")
            except aiohttp.ClientError as exc:
                raise ConfigEntryNotReady("forecast unavailable") from exc
        """
    )
    assert main(["fake", "--timeout", "2"]) == 3
    assert "network error" in capsys.readouterr().err


def test_live_key_error_exit_1(pkg, capsys):
    pkg(
        """
        async def async_setup_entry(hass, entry):
            return {}["missing"]
        """
    )
    assert main(["fake", "--timeout", "2"]) == 1


def test_live_ok(pkg, capsys):
    pkg(OK_SETUP)
    assert main(["fake", "--timeout", "5"]) == 0


def test_live_timeout_without_state_exit_1(pkg, capsys):
    pkg(
        """
        async def async_setup_entry(hass, entry):
            return True
        """
    )
    assert main(["fake", "--timeout", "0.5"]) == 1
    assert "timed out" in capsys.readouterr().err


def test_live_file_not_found_is_port_error(pkg, capsys):
    pkg(
        """
        async def async_setup_entry(hass, entry):
            raise FileNotFoundError("translations/en.json")
        """
    )
    assert main(["fake", "--timeout", "2"]) == 1


def test_live_http_404_is_port_error(pkg, capsys):
    pkg(
        """
        import types
        import aiohttp
        from energy_node_common.ha.exceptions import ConfigEntryNotReady

        async def async_setup_entry(hass, entry):
            try:
                raise aiohttp.ClientResponseError(request_info=types.SimpleNamespace(real_url="https://example.invalid/api"), history=(), status=404)
            except aiohttp.ClientError as exc:
                raise ConfigEntryNotReady("x") from exc
        """
    )
    assert main(["fake", "--timeout", "2"]) == 1


def test_live_http_503_is_network(pkg, capsys):
    pkg(
        """
        import types
        import aiohttp
        from energy_node_common.ha.exceptions import ConfigEntryNotReady

        async def async_setup_entry(hass, entry):
            try:
                raise aiohttp.ClientResponseError(request_info=types.SimpleNamespace(real_url="https://example.invalid/api"), history=(), status=503)
            except aiohttp.ClientError as exc:
                raise ConfigEntryNotReady("x") from exc
        """
    )
    assert main(["fake", "--timeout", "2"]) == 3
