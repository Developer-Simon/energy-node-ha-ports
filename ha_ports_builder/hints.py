"""Read the config entry keys of a Home Assistant integration from its code.

The scanner only parses source with ``ast``. It never imports or executes
the integration.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

MAX_KEYS = 40
_SECRET_MARKERS = ("password", "token", "api_key", "secret")
_ENTRY_NAMES = frozenset({"entry", "config_entry"})
_ENTRY_ATTRS = frozenset({"data", "options"})
# Functions that read legacy keys to migrate old entries. Their bodies are
# not part of the current config entry format, so they are skipped.
_MIGRATION_PREFIXES = ("async_migrate", "_async_migrate", "migrate", "_migrate")
_KNOWN_CONF = {
    "CONF_HOST": "host",
    "CONF_API_KEY": "api_key",
    "CONF_USERNAME": "username",
    "CONF_PASSWORD": "password",
    "CONF_PORT": "port",
    "CONF_NAME": "name",
    "CONF_LATITUDE": "latitude",
    "CONF_LONGITUDE": "longitude",
    "CONF_TOKEN": "token",
    "CONF_REGION": "region",
    "CONF_SCAN_INTERVAL": "scan_interval",
    "CONF_URL": "url",
}


@dataclass
class EntryKey:
    key: str
    where: Literal["data", "options"]
    required: bool
    default: object | None
    secret: bool
    label: str | None
    description: str | None


def _string_constants(tree: ast.Module) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target: ast.expr | None = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        value = node.value
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            out[target.id] = value.value
    return out


def _const_table(component_dir: Path) -> dict[str, str]:
    path = component_dir / "const.py"
    if not path.is_file():
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, ValueError, OSError):
        return {}
    return _string_constants(tree)


def _default_of(call: ast.Call) -> tuple[object, bool]:
    """Return the simple JSON default of a ``.get`` call, if it has one."""
    node: ast.expr | None = None
    if len(call.args) >= 2:
        node = call.args[1]
    else:
        for kw in call.keywords:
            if kw.arg == "default":
                node = kw.value
    if node is None:
        return None, False
    try:
        value = ast.literal_eval(node)
        json.dumps(value)
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return None, False
    return value, True


class _Scanner(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.found: dict[tuple[str, str], dict] = {}
        self.dynamic = False

    def _resolve(self, node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in self.names:
                return self.names[node.id]
            return _KNOWN_CONF.get(node.id)
        return None

    @staticmethod
    def _where(node: ast.expr) -> str | None:
        """Return ``data`` or ``options`` if ``node`` is an entry's attribute."""
        if not isinstance(node, ast.Attribute) or node.attr not in _ENTRY_ATTRS:
            return None
        base = node.value
        if isinstance(base, ast.Name) and base.id in _ENTRY_NAMES:
            return node.attr
        if (
            isinstance(base, ast.Attribute)
            and base.attr in _ENTRY_NAMES
            and isinstance(base.value, ast.Name)
            and base.value.id == "self"
        ):
            return node.attr
        return None

    def _record(self, where: str, key: str, required: bool,
                default: object, has_default: bool) -> None:
        slot = self.found.setdefault(
            (where, key), {"required": False, "default": None, "has_default": False}
        )
        slot["required"] = slot["required"] or required
        if has_default and not slot["has_default"]:
            slot["default"] = default
            slot["has_default"] = True

    def visit_Subscript(self, node: ast.Subscript) -> None:
        where = self._where(node.value)
        if where is not None and not isinstance(node.ctx, (ast.Store, ast.Del)):
            key = self._resolve(node.slice)
            if key is None:
                self.dynamic = True
            else:
                self._record(where, key, True, None, False)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            where = self._where(func.value)
            if where is not None:
                key = self._resolve(node.args[0]) if node.args else None
                if key is None:
                    self.dynamic = True
                else:
                    default, has_default = _default_of(node)
                    self._record(where, key, False, default, has_default)
        for kw in node.keywords:
            if kw.arg is None and self._where(kw.value) is not None:
                self.dynamic = True
        self.generic_visit(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.name.startswith(_MIGRATION_PREFIXES):
            return
        self.generic_visit(node)

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_Dict(self, node: ast.Dict) -> None:
        for key, value in zip(node.keys, node.values):
            if key is None and self._where(value) is not None:
                self.dynamic = True
        self.generic_visit(node)


def scan_entry_keys(component_dir: Path) -> tuple[list[EntryKey], list[str]]:
    """Return the config entry keys used by the component and its warnings."""
    const_names = _const_table(component_dir)
    scanner = _Scanner()
    for path in sorted(component_dir.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError, ValueError, OSError):
            continue
        scanner.names = {**const_names, **_string_constants(tree)}
        scanner.visit(tree)

    keys: list[EntryKey] = []
    for (where, key), slot in scanner.found.items():
        secret = any(marker in key.lower() for marker in _SECRET_MARKERS)
        default = None if secret or not slot["has_default"] else slot["default"]
        keys.append(EntryKey(
            key=key, where=where, required=slot["required"], default=default,
            secret=secret, label=None, description=None,
        ))
    keys.sort(key=lambda k: (k.where != "data", k.key))

    warnings: list[str] = []
    if scanner.dynamic:
        warnings.append("dynamic_access")
    if len(keys) > MAX_KEYS:
        keys = keys[:MAX_KEYS]
        warnings.append("truncated")
    return keys, warnings


def load_strings(component_dir: Path) -> dict:
    """Return translations/en.json, else strings.json, else an empty dict."""
    for rel in ("translations/en.json", "strings.json"):
        path = component_dir / rel
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}
    return {}


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text_sources(strings: dict) -> list[dict]:
    """Step and section dicts in search order: config first, then options."""
    sources: list[dict] = []
    for root in ("config", "options"):
        steps = [
            s for s in _as_dict(_as_dict(strings.get(root)).get("step")).values()
            if isinstance(s, dict)
        ]
        sections = [
            sec
            for step in steps
            for sec in _as_dict(step.get("sections")).values()
            if isinstance(sec, dict)
        ]
        sources.extend(steps)
        sources.extend(sections)
    return sources


def _find_text(sources: list[dict], field: str, key: str) -> str | None:
    for source in sources:
        table = source.get(field)
        if not isinstance(table, dict):
            continue
        value = table.get(key)
        if isinstance(value, str) and value and not value.startswith("[%key:"):
            return value
    return None


def _plain_text(value: object) -> str | None:
    if isinstance(value, str) and value and not value.startswith("[%key:"):
        return value
    return None


def _find_section_text(strings: dict, key: str) -> tuple[str | None, str | None]:
    """Return the name and description of the section called ``key``."""
    for root in ("config", "options"):
        steps = _as_dict(_as_dict(strings.get(root)).get("step")).values()
        for step in steps:
            section = _as_dict(_as_dict(step).get("sections")).get(key)
            if not isinstance(section, dict):
                continue
            name = _plain_text(section.get("name"))
            description = _plain_text(section.get("description"))
            if name is not None or description is not None:
                return name, description
    return None, None


def apply_labels(keys: list[EntryKey], strings: dict) -> list[EntryKey]:
    """Return copies of ``keys`` with label and description from ``strings``.

    A key without a data label that names a section takes the section's
    name as label and its description as description.
    """
    sources = _text_sources(strings)
    out: list[EntryKey] = []
    for k in keys:
        label = _find_text(sources, "data", k.key)
        description = _find_text(sources, "data_description", k.key)
        if label is None:
            section_name, section_description = _find_section_text(strings, k.key)
            label = section_name
            if description is None:
                description = section_description
        out.append(replace(k, label=label, description=description))
    return out
