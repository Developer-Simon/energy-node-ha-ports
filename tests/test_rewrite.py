import ast
import json
from pathlib import Path

from ha_ports_builder.config import Rules
from ha_ports_builder.rewrite import apply_rules

HA_VERSION = "2026.12.0"
HEADER = "# Derived from Home Assistant core {ha_version}, homeassistant/components/{domain}/{file}. Modified by energy-node-ha-ports (see NOTICE)."
STUB = '"""Services are not ported."""\n\n\ndef async_setup_services(hass) -> None:\n    """No Home Assistant services in energy-node."""\n'


def make_rules(future=True):
    return Rules(
        import_from="homeassistant.",
        import_to="energy_node_common.ha.",
        future_annotations=future,
        drop_files=("config_flow.py", "diagnostics.py", "repairs.py", "icons.json", "services.yaml", "quality_scale.yaml", "manifest.json", "__pycache__"),
        stubs={"services.py": STUB},
        header=HEADER,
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
        "other.py:3: unsupported import form: from homeassistant import const",
    ]
    text = (dst / "other.py").read_text(encoding="utf-8")
    assert "import homeassistant.core" in text
    assert "from homeassistant import const" in text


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
