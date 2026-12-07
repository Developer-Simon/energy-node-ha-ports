"""Tests for reading config entry keys from an integration's code."""

from __future__ import annotations

import textwrap
from pathlib import Path

from ha_ports_builder.hints import apply_labels, load_strings, scan_entry_keys


def _component(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "comp"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def _by_key(keys):
    return {(k.where, k.key): k for k in keys}


def test_scan_reads_subscript_and_get(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": """
            def setup(entry):
                host = entry.data["host"]
                port = entry.data.get("port", 80)
                scan = entry.options.get("scan")
        """,
    })
    keys, warnings = scan_entry_keys(root)
    found = _by_key(keys)
    assert warnings == []
    assert found[("data", "host")].required is True
    assert found[("data", "host")].default is None
    assert found[("data", "port")].required is False
    assert found[("data", "port")].default == 80
    assert found[("options", "scan")].required is False
    assert [(k.where, k.key) for k in keys] == [
        ("data", "host"), ("data", "port"), ("options", "scan"),
    ]


def test_scan_resolves_const_names(tmp_path):
    root = _component(tmp_path, {
        "const.py": 'CONF_REGIONS = "regions"\n',
        "config_flow.py": """
            from .const import CONF_REGIONS
            class Flow:
                def run(self):
                    return self.config_entry.data[CONF_REGIONS]
        """,
    })
    keys, _ = scan_entry_keys(root)
    assert [(k.where, k.key, k.required) for k in keys] == [("data", "regions", True)]


def test_scan_known_homeassistant_conf_names(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": """
            from homeassistant.const import CONF_HOST, CONF_PORT
            def setup(entry):
                return entry.data[CONF_HOST], entry.data.get(CONF_PORT)
        """,
    })
    keys, _ = scan_entry_keys(root)
    assert {k.key for k in keys} == {"host", "port"}


def test_scan_dynamic_access_warns(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": """
            def read(entry, key):
                return entry.data[key]
        """,
        "other.py": """
            def spread(entry):
                return dict(**entry.data)
        """,
    })
    keys, warnings = scan_entry_keys(root)
    assert keys == []
    assert warnings.count("dynamic_access") == 1


def test_scan_no_keys_returns_empty(tmp_path):
    root = _component(tmp_path, {"__init__.py": "x = 1\n"})
    assert scan_entry_keys(root) == ([], [])


def test_scan_marks_secret_keys(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": """
            def setup(entry):
                a = entry.data.get("api_key", "abc")
                b = entry.data.get("password", "x")
                c = entry.data.get("region", "eu")
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "api_key")].secret is True
    assert found[("data", "api_key")].default is None
    assert found[("data", "password")].secret is True
    assert found[("data", "password")].default is None
    assert found[("data", "region")].secret is False
    assert found[("data", "region")].default == "eu"


def test_scan_truncates_at_40(tmp_path):
    body = "\n".join(f'v{i} = entry.data["k{i:02d}"]' for i in range(50))
    root = _component(tmp_path, {
        "__init__.py": "def setup(entry):\n" + textwrap.indent(body, "    ") + "\n",
    })
    keys, warnings = scan_entry_keys(root)
    assert len(keys) == 40
    assert "truncated" in warnings


def test_scan_never_imports(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": 'raise RuntimeError("imported")\n',
        "sensor.py": 'def setup(entry):\n    return entry.data["host"]\n',
    })
    keys, _ = scan_entry_keys(root)
    assert [k.key for k in keys] == ["host"]


def test_scan_nina_like_component(tmp_path):
    root = _component(tmp_path, {
        "const.py": """
            CONF_REGIONS = "regions"
            CONF_SLOTS = "slots"
            CONF_FILTERS = "filters"
            CONF_A_TO_D = "_a_to_d"
        """,
        "config_flow.py": """
            from .const import CONF_REGIONS, CONF_SLOTS, CONF_FILTERS
            def step(entry):
                entry.options.get(CONF_REGIONS)
                entry.options.get(CONF_SLOTS)
                entry.options.get(CONF_FILTERS)
        """,
    })
    keys, _ = scan_entry_keys(root)
    names = {k.key for k in keys}
    assert names == {"regions", "slots", "filters"}
    assert "_a_to_d" not in names


def test_apply_labels_from_step_data(tmp_path):
    strings = {"config": {"step": {"user": {
        "data": {"host": "Host name"},
        "data_description": {"host": "IP address of the device"},
    }}}}
    keys, _ = scan_entry_keys(_component(tmp_path, {
        "__init__.py": 'def setup(entry):\n    return entry.data["host"]\n',
    }))
    labelled = apply_labels(keys, strings)
    assert labelled[0].label == "Host name"
    assert labelled[0].description == "IP address of the device"


def test_apply_labels_from_sections(tmp_path):
    strings = {"config": {"step": {"filters": {
        "sections": {"filters": {
            "data": {"slots": "Time slots"},
            "data_description": {"slots": "Which slots to use"},
        }},
    }}}}
    keys, _ = scan_entry_keys(_component(tmp_path, {
        "__init__.py": 'def setup(entry):\n    return entry.options.get("slots")\n',
    }))
    labelled = apply_labels(keys, strings)
    assert labelled[0].label == "Time slots"
    assert labelled[0].description == "Which slots to use"


def test_apply_labels_missing_leaves_none(tmp_path):
    keys, _ = scan_entry_keys(_component(tmp_path, {
        "__init__.py": 'def setup(entry):\n    return entry.data["host"]\n',
    }))
    labelled = apply_labels(keys, {"config": {"step": {"user": {"data": {}}}}})
    assert labelled[0].label is None
    assert labelled[0].description is None


def test_apply_labels_ignores_key_references(tmp_path):
    strings = {"config": {"step": {"user": {"data": {"host": "[%key:common::config_flow::data::host%]"}}}}}
    keys, _ = scan_entry_keys(_component(tmp_path, {
        "__init__.py": 'def setup(entry):\n    return entry.data["host"]\n',
    }))
    assert apply_labels(keys, strings)[0].label is None


def test_load_strings_prefers_translations_then_strings(tmp_path):
    root = _component(tmp_path, {
        "strings.json": '{"from": "strings"}',
        "translations/en.json": '{"from": "translations"}',
    })
    assert load_strings(root) == {"from": "translations"}


def test_load_strings_fallback_and_broken_json(tmp_path):
    root = _component(tmp_path, {"strings.json": '{"from": "strings"}'})
    assert load_strings(root) == {"from": "strings"}
    broken = _component(tmp_path / "b", {"translations/en.json": "{nope"})
    assert load_strings(broken) == {}
    assert load_strings(tmp_path / "missing") == {}


def test_scan_resolves_annotated_constants(tmp_path):
    root = _component(tmp_path, {
        "const.py": 'CONF_REGIONS: str = "regions"\n',
        "config_flow.py": """
            from .const import CONF_REGIONS
            def step(entry):
                return entry.data[CONF_REGIONS]
        """,
    })
    keys, warnings = scan_entry_keys(root)
    assert warnings == []
    assert [(k.where, k.key) for k in keys] == [("data", "regions")]


def test_scan_ignores_migration_code(tmp_path):
    root = _component(tmp_path, {
        "__init__.py": """
            async def async_migrate_entry(hass, entry):
                old = entry.data[CONF_HEADLINE_FILTER]
                corona = entry.data.get(CONF_FILTER_CORONA, None)
                return {**entry.data, "x": old, "y": corona}

            def _migrate(entry):
                return entry.options[LEGACY]

            def setup(entry):
                return entry.data["host"]
        """,
    })
    keys, warnings = scan_entry_keys(root)
    assert [(k.where, k.key) for k in keys] == [("data", "host")]
    assert warnings == []


def test_apply_labels_section_key_uses_section_name(tmp_path):
    strings = {"config": {"step": {"user": {
        "data": {"host": "Host name"},
        "sections": {"filters": {
            "name": "Filters",
            "description": "Which filters to use",
        }},
    }}}}
    keys, _ = scan_entry_keys(_component(tmp_path, {
        "__init__.py": 'def setup(entry):\n    return entry.options.get("filters")\n',
    }))
    labelled = apply_labels(keys, strings)
    assert labelled[0].label == "Filters"
    assert labelled[0].description == "Which filters to use"
