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
_FIELD_CALLS = ("Required", "Optional")
_SECTION_CALL = "section"
_SUGGEST_CALL = "add_suggested_values_to_schema"
_SUGGESTED_KEY = "suggested_value"
_SIMPLE_TYPES = (str, int, float, bool)


@dataclass
class EntryKey:
    key: str
    where: Literal["data", "options"]
    required: bool
    default: object | None
    secret: bool
    label: str | None
    description: str | None


def _is_secret(name: str) -> bool:
    return any(marker in name.lower() for marker in _SECRET_MARKERS)


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _simple_constants(tree: ast.Module) -> dict[str, object]:
    """Module level str, int, float and bool literals by name."""
    out: dict[str, object] = {}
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
            and isinstance(value.value, _SIMPLE_TYPES)
        ):
            out[target.id] = value.value
    return out


def _string_constants(tree: ast.Module) -> dict[str, str]:
    return {k: v for k, v in _simple_constants(tree).items() if isinstance(v, str)}


def _parse(path: Path) -> ast.Module | None:
    if not path.is_file():
        return None
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, ValueError, OSError):
        return None


def _const_table(component_dir: Path) -> dict[str, str]:
    tree = _parse(component_dir / "const.py")
    return _string_constants(tree) if tree is not None else {}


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
        secret = _is_secret(key)
        default = None if secret or not slot["has_default"] else slot["default"]
        keys.append(EntryKey(
            key=key, where=where, required=slot["required"], default=default,
            secret=secret, label=None, description=None,
        ))
    keys.sort(key=lambda k: (k.where != "data", k.key))
    keys = _apply_flow(keys, component_dir)

    warnings: list[str] = []
    if scanner.dynamic:
        warnings.append("dynamic_access")
    if len(keys) > MAX_KEYS:
        keys = keys[:MAX_KEYS]
        warnings.append("truncated")
    return keys, warnings


def _key(node: ast.expr | None, consts: dict[str, object]) -> str | None:
    """Resolve a string key, a string constant or a known Home Assistant name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        value = consts.get(node.id)
        if isinstance(value, str):
            return value
        return _KNOWN_CONF.get(node.id)
    return None


def _dict_value(node: ast.Dict, consts: dict[str, object]) -> dict | None:
    out: dict = {}
    for key_node, value_node in zip(node.keys, node.values):
        key = _key(key_node, consts)
        value = _value(value_node, consts)
        if key is None or value is None:
            return None
        out[key] = value
    return out


def _value(node: ast.expr, consts: dict[str, object]) -> object | None:
    """Return the JSON value of a literal, constant or container, else None."""
    value: object
    if isinstance(node, ast.Name):
        value = consts.get(node.id)
    elif isinstance(node, ast.Dict):
        value = _dict_value(node, consts)
    elif isinstance(node, ast.List):
        items = [_value(item, consts) for item in node.elts]
        value = None if any(item is None for item in items) else items
    else:
        try:
            value = ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
            return None
    if value is None:
        return None
    try:
        json.dumps(value)
    except (TypeError, ValueError, RecursionError):
        return None
    return value


def _suggested_value(call: ast.Call, consts: dict[str, object]) -> object | None:
    for kw in call.keywords:
        if kw.arg == "description" and isinstance(kw.value, ast.Dict):
            for key_node, value_node in zip(kw.value.keys, kw.value.values):
                if _key(key_node, consts) == _SUGGESTED_KEY:
                    return _value(value_node, consts)
    return None


def _field(node: ast.expr | None, consts: dict[str, object]) -> tuple[str, object | None] | None:
    """Return (key, value) of a Required or Optional call, value None if none."""
    if (
        not isinstance(node, ast.Call)
        or _call_name(node.func) not in _FIELD_CALLS
        or not node.args
    ):
        return None
    key = _key(node.args[0], consts)
    if key is None:
        return None
    value = _suggested_value(node, consts)
    if value is None:
        for kw in node.keywords:
            if kw.arg == "default":
                value = _value(kw.value, consts)
    return key, value


def _section_body(node: ast.expr) -> ast.Dict | None:
    """Return the schema dict of ``section(X.Schema({...}))``, else None."""
    if not isinstance(node, ast.Call) or _call_name(node.func) != _SECTION_CALL or not node.args:
        return None
    body = node.args[0]
    if isinstance(body, ast.Call) and body.args:
        body = body.args[0]
    return body if isinstance(body, ast.Dict) else None


def _sorted_nodes(root: ast.AST, kinds: type | tuple[type, ...]) -> list:
    nodes = [n for n in ast.walk(root) if isinstance(n, kinds)]
    return sorted(nodes, key=lambda n: (n.lineno, n.col_offset))


def _keep_first(target: dict, key: str, value: object | None) -> None:
    if target.get(key) is None:
        target[key] = value


def _collect_fields(
    tree: ast.Module, consts: dict[str, object],
) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    """Top level field values and section sub-field values of a config flow."""
    fields: dict[str, object] = {}
    sections: dict[str, dict[str, object]] = {}
    skip: set[int] = set()
    for dict_node in _sorted_nodes(tree, ast.Dict):
        if id(dict_node) in skip:
            continue
        for key_node, value_node in zip(dict_node.keys, dict_node.values):
            body = _section_body(value_node) if value_node is not None else None
            if body is None:
                continue
            field = _field(key_node, consts)
            subs: dict[str, object] = {}
            for sub_node in body.keys:
                sub = _field(sub_node, consts)
                if sub is not None:
                    _keep_first(subs, sub[0], sub[1])
            if field is not None and subs:
                sections.setdefault(field[0], subs)
                skip.add(id(key_node))
            skip.update(id(n) for n in ast.walk(body))
    for call in _sorted_nodes(tree, ast.Call):
        if id(call) in skip:
            continue
        field = _field(call, consts)
        if field is not None:
            _keep_first(fields, field[0], field[1])
    return fields, sections


def _suggest(node: ast.Dict, consts: dict[str, object]) -> dict[str, object]:
    """Suggested values of a dict literal; unresolvable entries are left out."""
    out: dict[str, object] = {}
    for key_node, value_node in zip(node.keys, node.values):
        key = _key(key_node, consts)
        if key is None:
            continue
        if isinstance(value_node, ast.Dict):
            nested = _suggest(value_node, consts)
            if nested:
                out[key] = nested
            continue
        value = _value(value_node, consts)
        if value is not None:
            out[key] = value
    return out


def _collect_suggested(tree: ast.Module, consts: dict[str, object]) -> dict[str, object]:
    suggested: dict[str, object] = {}
    for fn in _sorted_nodes(tree, (ast.FunctionDef, ast.AsyncFunctionDef)):
        local: dict[str, ast.Dict] = {}
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Dict)
            ):
                local.setdefault(node.targets[0].id, node.value)
        for call in _sorted_nodes(fn, ast.Call):
            if _call_name(call.func) != _SUGGEST_CALL or len(call.args) < 2:
                continue
            arg = call.args[1]
            if isinstance(arg, ast.Name):
                arg = local.get(arg.id)
            if isinstance(arg, ast.Dict):
                for key, value in _suggest(arg, consts).items():
                    _keep_first(suggested, key, value)
    return suggested


def _scrub(value: object) -> object:
    """Remove secret looking keys from every dict inside ``value``."""
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if not _is_secret(k)}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _section_default(sub_values: dict[str, object], suggested: object | None) -> dict:
    given = suggested if isinstance(suggested, dict) else {}
    out: dict[str, object] = {}
    for sub, field_value in sub_values.items():
        value = given.get(sub)
        if value is None:
            value = field_value
        out[sub] = None if _is_secret(sub) else _scrub(value)
    return out


def _apply_flow(keys: list[EntryKey], component_dir: Path) -> list[EntryKey]:
    """Fill defaults from the form defaults of the component's config flow."""
    tree = _parse(component_dir / "config_flow.py")
    if tree is None:
        return keys
    const_tree = _parse(component_dir / "const.py")
    base = _simple_constants(const_tree) if const_tree is not None else {}
    consts = {**base, **_simple_constants(tree)}
    fields, sections = _collect_fields(tree, consts)
    suggested = _collect_suggested(tree, consts)
    out: list[EntryKey] = []
    for k in keys:
        default = k.default
        if k.key in sections:
            default = _section_default(sections[k.key], suggested.get(k.key))
        else:
            value = suggested.get(k.key)
            if value is None:
                value = fields.get(k.key)
            if value is not None:
                default = _scrub(value)
        if k.secret:
            default = None
        out.append(replace(k, default=default))
    return out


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
