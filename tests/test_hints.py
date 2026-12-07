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


NINA_CONST = """
    CONF_FILTERS = "filters"
    CONF_HEADLINE_FILTER = "headline_filter"
    CONF_AREA_FILTER = "area_filter"
    CONF_MESSAGE_SLOTS = "message_slots"
    NO_MATCH_REGEX: str = "/(?!)/"
    ALL_MATCH_REGEX: str = ".*"
"""

NINA_FLOW = """
    import voluptuous as vol
    from homeassistant.data_entry_flow import section
    from homeassistant.helpers import config_validation as cv
    from .const import (
        ALL_MATCH_REGEX,
        CONF_AREA_FILTER,
        CONF_FILTERS,
        CONF_HEADLINE_FILTER,
        CONF_MESSAGE_SLOTS,
        NO_MATCH_REGEX,
    )

    def create_schema(regions):
        schema_dict = {
            **{vol.Optional(region): cv.multi_select(regions[region]) for region in regions},
            vol.Required(CONF_MESSAGE_SLOTS, default=5): vol.All(int, vol.Range(min=1, max=20)),
            vol.Required(CONF_FILTERS): section(
                vol.Schema({
                    vol.Optional(CONF_HEADLINE_FILTER): cv.string,
                    vol.Optional(CONF_AREA_FILTER): cv.string,
                })
            ),
        }
        return vol.Schema(schema_dict)

    class Flow:
        async def async_step_user(self, user_input=None):
            default_filters = {CONF_FILTERS: {CONF_HEADLINE_FILTER: NO_MATCH_REGEX, CONF_AREA_FILTER: ALL_MATCH_REGEX}}
            return self.add_suggested_values_to_schema(create_schema(self.regions), default_filters)
"""

NINA_INIT = """
    def setup(entry):
        return (
            entry.data["message_slots"],
            entry.data["filters"],
            entry.data.get("regions"),
        )
"""


def test_flow_defaults_from_nina_example(tmp_path):
    root = _component(tmp_path, {
        "const.py": NINA_CONST,
        "config_flow.py": NINA_FLOW,
        "__init__.py": NINA_INIT,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "message_slots")].default == 5
    assert found[("data", "filters")].default == {
        "headline_filter": "/(?!)/", "area_filter": ".*",
    }
    assert found[("data", "regions")].default is None


def test_flow_default_literal_and_const_name(tmp_path):
    root = _component(tmp_path, {
        "const.py": "DEFAULT_INTERVAL = 30\n",
        "config_flow.py": """
            import voluptuous as vol
            from .const import DEFAULT_INTERVAL

            def schema():
                return vol.Schema({
                    vol.Required("interval", default=DEFAULT_INTERVAL): int,
                    vol.Optional("label", default="hello"): str,
                })
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["interval"], entry.data["label"]
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "interval")].default == 30
    assert found[("data", "label")].default == "hello"


def test_flow_suggested_value_in_description_wins_over_default(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol

            def schema():
                return vol.Schema({
                    vol.Optional("host", default="old", description={"suggested_value": "new"}): str,
                    vol.Optional("port", description={"suggested_value": 8080}): int,
                })
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["host"], entry.data["port"]
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "host")].default == "new"
    assert found[("data", "port")].default == 8080


def test_flow_secret_key_keeps_none(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol

            def schema():
                return vol.Schema({vol.Required("api_key", default="abc"): str})
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["api_key"]
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "api_key")].secret is True
    assert found[("data", "api_key")].default is None


def test_flow_secret_sub_key_keeps_none(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol
            from homeassistant.data_entry_flow import section

            def schema():
                return vol.Schema({
                    vol.Required("account"): section(vol.Schema({
                        vol.Optional("user", default="bob"): str,
                        vol.Optional("password", default="pw"): str,
                    })),
                })
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["account"]
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "account")].default == {"user": "bob", "password": None}


def test_flow_form_field_that_is_not_an_entry_key_adds_nothing(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol

            def schema():
                return vol.Schema({vol.Required("extra", default=1): int})
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["host"]
        """,
    })
    keys, _ = scan_entry_keys(root)
    assert [(k.where, k.key, k.default) for k in keys] == [("data", "host", None)]


def test_flow_broken_config_flow_keeps_keys(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": "def broken(:\n",
        "__init__.py": """
            def setup(entry):
                return entry.data.get("port", 80)
        """,
    })
    keys, _ = scan_entry_keys(root)
    assert [(k.where, k.key, k.default) for k in keys] == [("data", "port", 80)]


def test_flow_unresolvable_suggested_dict_is_ignored(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol

            class Flow:
                async def async_step_user(self, user_input=None):
                    return self.add_suggested_values_to_schema(
                        vol.Schema({vol.Optional("port"): int}), self.data,
                    )
        """,
        "__init__.py": """
            def setup(entry):
                return entry.data["port"]
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("data", "port")].default is None


def test_flow_suggested_dict_drops_secret_entries(tmp_path):
    root = _component(tmp_path, {
        "config_flow.py": """
            import voluptuous as vol

            class Flow:
                async def async_step_user(self, user_input=None):
                    suggested = {"settings": {"token": "abc", "mode": "fast", "extra": self.data}}
                    return self.add_suggested_values_to_schema(vol.Schema({}), suggested)
        """,
        "__init__.py": """
            def setup(entry):
                return entry.options.get("settings")
        """,
    })
    found = _by_key(scan_entry_keys(root)[0])
    assert found[("options", "settings")].default == {"mode": "fast"}
