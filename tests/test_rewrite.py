import ast
import json
from pathlib import Path

import pytest

from ha_ports_builder.config import Rules
from ha_ports_builder.rewrite import apply_rules

HA_VERSION = "2026.12.0"
HEADER = "# Derived from Home Assistant core {ha_version}, homeassistant/components/{domain}/{file}. Modified by energy-node-ha-ports (see NOTICE)."
HEADER_HACS = "# Derived from https://github.com/{repo} at {commit}, custom_components/{domain}/{file}. License: {license}. Modified locally by energy-node-ha-ports, not redistributed."
HACS_SOURCE = {
    "kind": "hacs",
    "repo": "owner/name",
    "listed": True,
    "ref": "v1.2.0",
    "commit": "a" * 40,
    "release": True,
    "archive_sha256": "b" * 64,
    "license": "MIT",
}
STUB = '"""Services are not ported."""\n\n\ndef async_setup_services(hass) -> None:\n    """No Home Assistant services in energy-node."""\n'


def make_rules(future=True):
    return Rules(
        import_from="homeassistant.",
        import_to="energy_node_common.ha.",
        future_annotations=future,
        drop_files=("config_flow.py", "diagnostics.py", "repairs.py", "icons.json", "services.yaml", "quality_scale.yaml", "manifest.json", "__pycache__"),
        stubs={"services.py": STUB},
        header=HEADER,
        import_module=True,
        self_import="custom_components.{domain}",
        header_hacs=HEADER_HACS,
    )


def build_src(root: Path) -> Path:
    src = root / "src"
    files = {
        "__init__.py": (
            '"""Demo component."""\n'
            "from homeassistant.core import HomeAssistant\n"
            "from homeassistant.helpers.typing import (\n"
            "    ConfigType,\n"
            ")\n"
            "\n"
            "def setup(hass: HomeAssistant) -> bool:\n"
            "    from homeassistant.util import dt\n"
            "    return True\n"
        ),
        "services.py": "from homeassistant.core import HomeAssistant\n\nasync def old(hass): pass\n",
        "config_flow.py": "from homeassistant.core import HomeAssistant\n",
        "manifest.json": json.dumps({"domain": "demo", "requirements": ["lib==1.0"]}),
        "translations/de.json": '{"a": "b"}\n',
        "strings.json": '{"x": "y"}\n',
        "__pycache__/__init__.cpython-314.pyc": "\x00",
    }
    for name, text in files.items():
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return src


def run(tmp_path, rules=None):
    src = build_src(tmp_path)
    dst = tmp_path / "dst"
    report = apply_rules(src, dst, rules or make_rules(), ha_version=HA_VERSION, domain="demo")
    return dst, report


def test_imports_rewritten(tmp_path):
    dst, report = run(tmp_path)
    text = (dst / "__init__.py").read_text(encoding="utf-8")
    assert "from energy_node_common.ha.core import HomeAssistant" in text
    assert "from energy_node_common.ha.helpers.typing import (" in text
    assert "    from energy_node_common.ha.util import dt" in text
    assert "homeassistant." not in text
    assert report.problems == []


def test_future_after_docstring(tmp_path):
    dst, _ = run(tmp_path)
    tree = ast.parse((dst / "__init__.py").read_text(encoding="utf-8"))
    assert ast.get_docstring(tree) == "Demo component."
    assert isinstance(tree.body[0], ast.Expr)
    assert any(
        isinstance(node, ast.ImportFrom) and node.module == "__future__"
        for node in tree.body
    )


def test_future_not_duplicated(tmp_path):
    rules = make_rules()
    src = build_src(tmp_path)
    (src / "__init__.py").write_text(
        "from __future__ import annotations\n\nx = 1\n", encoding="utf-8"
    )
    dst = tmp_path / "dst"
    apply_rules(src, dst, rules, ha_version=HA_VERSION, domain="demo")
    text = (dst / "__init__.py").read_text(encoding="utf-8")
    assert text.count("from __future__ import annotations") == 1


def test_header_first_line(tmp_path):
    dst, _ = run(tmp_path)
    expected = HEADER.format(ha_version=HA_VERSION, domain="demo", file="__init__.py")
    assert (dst / "__init__.py").read_text(encoding="utf-8").splitlines()[0] == expected


def test_stub_and_drop(tmp_path):
    dst, report = run(tmp_path)
    assert not (dst / "config_flow.py").exists()
    assert not (dst / "manifest.json").exists()
    assert not (dst / "__pycache__").exists()
    assert report.dropped == ["__pycache__", "config_flow.py", "manifest.json"]
    assert report.stubbed == ["services.py"]
    text = (dst / "services.py").read_text(encoding="utf-8")
    assert text.splitlines()[0] == HEADER.format(ha_version=HA_VERSION, domain="demo", file="services.py")
    assert "async_setup_services" in text
    assert "from homeassistant" not in text
    assert "async def old" not in text


def test_unsupported_import_forms(tmp_path):
    rules = make_rules()
    src = build_src(tmp_path)
    (src / "other.py").write_text(
        "import os\n"
        "import homeassistant.core\n"
        "from homeassistant import const\n",
        encoding="utf-8",
    )
    dst = tmp_path / "dst"
    report = apply_rules(src, dst, rules, ha_version=HA_VERSION, domain="demo")
    assert report.problems == [
        "other.py:2: unsupported import form: import homeassistant.core",
    ]
    text = (dst / "other.py").read_text(encoding="utf-8")
    assert "import homeassistant.core" in text
    assert "from energy_node_common.ha import const" in text


def test_translations_copied_unchanged(tmp_path):
    dst, report = run(tmp_path)
    assert (dst / "translations" / "de.json").read_bytes() == b'{"a": "b"}\n'
    assert (dst / "strings.json").read_bytes() == b'{"x": "y"}\n'
    assert "translations/de.json" in report.files


def test_result_parses_on_this_python(tmp_path):
    dst, report = run(tmp_path)
    py_files = [p for p in dst.rglob("*.py")]
    assert py_files
    for path in py_files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    assert sorted(report.files) == report.files


def test_unparsable_syntax_is_a_problem(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "broken.py").write_text("x = (\n", encoding="utf-8")
    report = apply_rules(
        src, tmp_path / "dst", make_rules(), ha_version=HA_VERSION, domain="demo"
    )
    assert len(report.problems) == 1
    assert report.problems[0].startswith("broken.py:")
    assert "syntax not supported" in report.problems[0]


def test_manifest_only_component_creates_target(tmp_path):
    """Regression: a component whose only file is manifest.json left no rewritten folder."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps({"domain": "demo"}), encoding="utf-8")
    dst = tmp_path / "rewritten"

    report = apply_rules(src, dst, make_rules(), ha_version=HA_VERSION, domain="demo")

    assert dst.is_dir()
    assert report.files == []
    assert report.problems == []


def rewrite_text(tmp_path, text, rules=None, source=None, domain="demo"):
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "mod.py").write_text(text, encoding="utf-8")
    dst = tmp_path / "dst"
    report = apply_rules(
        src, dst, rules or make_rules(future=False),
        ha_version=HA_VERSION, domain=domain, source=source,
    )
    return (dst / "mod.py").read_text(encoding="utf-8"), report


def test_rewrite_import_as(tmp_path):
    text, report = rewrite_text(
        tmp_path, "import homeassistant.components.x as z\n"
    )
    assert "import energy_node_common.ha.components.x as z\n" in text
    assert report.problems == []


def test_rewrite_from_package_import(tmp_path):
    text, report = rewrite_text(tmp_path, "from homeassistant import x\n")
    assert "from energy_node_common.ha import x\n" in text
    assert report.problems == []


def test_rewrite_plain_import_is_problem(tmp_path):
    text, report = rewrite_text(tmp_path, "import homeassistant.x\n")
    assert report.problems == ["mod.py:1: unsupported import form: import homeassistant.x"]
    assert "import homeassistant.x\n" in text


def test_rewrite_self_import(tmp_path):
    text, report = rewrite_text(
        tmp_path,
        "from custom_components.demo.sensor import S\n"
        "import custom_components.demo.helpers as h\n",
    )
    assert "from energy_node_ha_demo.sensor import S\n" in text
    assert "import energy_node_ha_demo.helpers as h\n" in text
    assert "custom_components" not in text
    assert report.problems == []


def test_rewrite_hacs_header(tmp_path):
    text, _ = rewrite_text(
        tmp_path, "x = 1\n", source=HACS_SOURCE
    )
    assert text.splitlines()[0] == (
        "# Derived from https://github.com/owner/name at " + "a" * 40
        + ", custom_components/demo/mod.py. License: MIT. Modified locally by "
        "energy-node-ha-ports, not redistributed."
    )
    no_license = dict(HACS_SOURCE, license=None)
    text, _ = rewrite_text(tmp_path / "again", "x = 1\n", source=no_license)
    assert "License: none." in text.splitlines()[0]


def test_core_ports_unchanged(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "__init__.py").write_text(
        '"""Invented core port."""\n'
        "from homeassistant.core import HomeAssistant\n"
        "\n"
        "def setup(hass: HomeAssistant) -> bool:\n"
        "    return True\n",
        encoding="utf-8",
    )
    dst = tmp_path / "dst"
    report = apply_rules(
        src, dst, make_rules(), ha_version=HA_VERSION, domain="demo"
    )
    expected = (
        HEADER.format(ha_version=HA_VERSION, domain="demo", file="__init__.py")
        + "\n"
        + '"""Invented core port."""\n'
        + "\nfrom __future__ import annotations\n"
        + "from energy_node_common.ha.core import HomeAssistant\n"
        + "\n"
        + "def setup(hass: HomeAssistant) -> bool:\n"
        + "    return True\n"
    )
    assert (dst / "__init__.py").read_text(encoding="utf-8") == expected
    assert report.problems == []


@pytest.mark.parametrize(
    "key, bad",
    [("repo", "owner/na\nme"), ("commit", "a" * 39 + "\r"), ("license", "MIT ")],
)
def test_header_value_with_unprintable_char_is_invalid(tmp_path, key, bad):
    source = dict(HACS_SOURCE, **{key: bad})
    text, report = rewrite_text(tmp_path, "x = 1\n", source=source)
    header = text.splitlines()[0]
    assert "\n" not in header and "\r" not in header and " " not in header
    assert header.count("invalid") == 1
    assert text.splitlines()[1] == "x = 1"
    assert any(f"header value {key} is not printable" in p for p in report.problems)


def test_file_name_with_newline_is_invalid_in_header(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "bad\nname.py").write_text("x = 1\n", encoding="utf-8")
    dst = tmp_path / "dst"
    report = apply_rules(
        src, dst, make_rules(future=False),
        ha_version=HA_VERSION, domain="demo", source=HACS_SOURCE,
    )
    target = dst / "bad\nname.py"
    text = target.read_text(encoding="utf-8")
    assert text.splitlines()[0].endswith("custom_components/demo/invalid. License: MIT. Modified locally by energy-node-ha-ports, not redistributed.")
    assert text.splitlines()[1] == "x = 1"
    assert any("header value file is not printable" in p for p in report.problems)


def test_import_as_keeps_trailing_comment(tmp_path):
    text, report = rewrite_text(
        tmp_path, "import homeassistant.x.y as z  # noqa\n"
    )
    assert text.splitlines()[1] == "import energy_node_common.ha.x.y as z  # noqa"
    assert report.problems == []


@pytest.mark.parametrize(
    "line",
    [
        "import homeassistant.x, os",
        "import os, homeassistant.x",
        "import homeassistant.x; y = 1",
        "import custom_components.demo.x as z; y = 1",
        "import custom_components.other as z",
    ],
)
def test_unsupported_import_variants_are_problems(tmp_path, line):
    text, report = rewrite_text(tmp_path, line + "\n")
    assert report.problems == [f"mod.py:1: unsupported import form: {line}"]
    assert text.splitlines()[1] == line
