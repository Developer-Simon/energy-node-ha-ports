import json
from pathlib import Path

from ha_ports_builder.hints import scan_entry_keys
from ha_ports_builder.polling_hint import CoordinatorInfo, polling_hint, scan_coordinators

IMPORTS = """
from datetime import timedelta
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
"""


def component(tmp_path: Path, code: str, const: str = "") -> Path:
    path = tmp_path / "demo"
    path.mkdir()
    (path / "coordinator.py").write_text(IMPORTS + code, encoding="utf-8")
    (path / "const.py").write_text("from datetime import timedelta\n" + const, encoding="utf-8")
    return path


def coordinator(name: str, interval: str, base: str = "DataUpdateCoordinator[dict]") -> str:
    return f"""
class {name}({base}):
    def __init__(self, hass):
        super().__init__(hass, None, name="x", update_interval={interval})
"""


def hint(path: Path) -> dict:
    return polling_hint(path, scan_entry_keys(path)[0], 60)


def test_interval_forms_are_resolved(tmp_path):
    code = (
        "LOCAL = timedelta(minutes=5)\n"
        + coordinator("ALiteral", "timedelta(hours=1, seconds=30)")
        + coordinator("BLocal", "LOCAL")
        + coordinator("CImported", "SCAN_INTERVAL")
        + coordinator("DNumber", "timedelta(seconds=DEFAULT_SECONDS)")
        + coordinator("EProduct", "timedelta(seconds=2 * 60)")
        + coordinator("FDynamic", "timedelta(seconds=hass.value)")
        + coordinator("GPositional", "timedelta(0, 90)")
    )
    path = component(tmp_path, code, "SCAN_INTERVAL = timedelta(minutes=15)\nDEFAULT_SECONDS = 45\n")
    assert [(c.name, c.interval_s) for c in scan_coordinators(path)] == [
        ("ALiteral", 3630), ("BLocal", 300), ("CImported", 900), ("DNumber", 45),
        ("EProduct", 120), ("FDynamic", None), ("GPositional", 90),
    ]


def test_bases_direct_use_and_switched_off_polling(tmp_path):
    code = (
        coordinator("Base", "timedelta(minutes=1)")
        + "\nclass Child(Base):\n    pass\n"
        + coordinator("PushOnly", "None")
        + "\nclass NotOne(object):\n    pass\n"
        + "\ndef setup(hass):\n"
        + "    return DataUpdateCoordinator(hass, None, name='x', update_interval=timedelta(minutes=2))\n"
    )
    assert scan_coordinators(component(tmp_path, code)) == [
        CoordinatorInfo("Child", 60), CoordinatorInfo("DataUpdateCoordinator", 120),
    ]


def test_unreadable_file_and_class_cycle_do_not_crash(tmp_path):
    path = component(tmp_path, "class A(B):\n    pass\n\nclass B(A):\n    pass\n")
    (path / "broken.py").write_text("def (", encoding="utf-8")
    assert scan_coordinators(path) == []


def test_component_is_never_executed(tmp_path):
    path = component(tmp_path, "raise RuntimeError('executed')\n")
    assert scan_coordinators(path) == []


def test_suggests_an_interval_key_first(tmp_path):
    code = coordinator("Live", "timedelta(minutes=5)") + """
def read(entry):
    return (entry.options.get("firmware_interval", 60), entry.options.get("scan_interval", 30),
            entry.data["interval_token"])
"""
    result = hint(component(tmp_path, code))
    assert result["keys"] == [
        {"key": "scan_interval", "where": "options", "default": 30},
        {"key": "firmware_interval", "where": "options", "default": 60},
    ]
    assert result["suggestion"] == {
        "interval": {"target": "options:scan_interval", "default_s": None}, "diagnostic": None,
    }


def test_suggests_the_only_coordinator(tmp_path):
    result = hint(component(tmp_path, coordinator("Live", "timedelta(seconds=10)")))
    # 10 s is below the floor of 60 s.
    assert result["suggestion"] == {
        "interval": {"target": "coordinator:*", "default_s": 60}, "diagnostic": None,
    }


def test_suggests_the_only_coordinator_without_known_interval(tmp_path):
    result = hint(component(tmp_path, coordinator("Live", "hass.value")))
    assert result["suggestion"]["interval"] == {"target": "coordinator:*", "default_s": None}


def test_suggests_fastest_and_slowest_coordinator(tmp_path):
    code = (
        coordinator("Daily", "timedelta(days=1)") + coordinator("Live", "timedelta(minutes=5)")
        + coordinator("Hourly", "timedelta(hours=1)") + coordinator("Odd", "hass.value")
    )
    result = hint(component(tmp_path, code))
    assert result["suggestion"] == {
        "interval": {"target": "coordinator:Live", "default_s": 300},
        "diagnostic": {"target": "coordinator:Daily", "default_multiplier": 288},
    }


def test_equal_intervals_share_one_target(tmp_path):
    code = coordinator("A", "timedelta(minutes=5)") + coordinator("B", "timedelta(minutes=5)")
    result = hint(component(tmp_path, code))
    assert result["suggestion"] == {
        "interval": {"target": "coordinator:*", "default_s": 300}, "diagnostic": None,
    }


def test_no_suggestion_when_too_little_is_known(tmp_path):
    code = coordinator("A", "timedelta(minutes=5)") + coordinator("B", "hass.value")
    result = hint(component(tmp_path, code))
    assert result["suggestion"] == {"interval": None, "diagnostic": None}
    json.dumps(result)
