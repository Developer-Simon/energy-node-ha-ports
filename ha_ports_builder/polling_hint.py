"""Find the requests of an integration that can follow the rates of config.json.

Like ``hints``, this only parses source with ``ast``. It never imports or
executes the integration.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ha_ports_builder.hints import EntryKey
from ha_ports_builder.polling import ANY_COORDINATOR

# Coordinator classes of Home Assistant that poll.
_HA_COORDINATORS = frozenset({"DataUpdateCoordinator", "TimestampDataUpdateCoordinator"})
_TIMEDELTA_SECONDS = {
    "weeks": 604800, "days": 86400, "hours": 3600, "minutes": 60, "seconds": 1,
    "milliseconds": 0.001, "microseconds": 0.000001,
}
_TIMEDELTA_ORDER = ("days", "seconds", "microseconds", "milliseconds", "minutes", "hours", "weeks")
_PREFERRED_KEYS = ("scan_interval", "update_interval")
_INTERVAL = "update_interval"


@dataclass(frozen=True)
class CoordinatorInfo:
    name: str
    interval_s: float | None


@dataclass
class _Class:
    bases: list[str]
    # Every update_interval found in the class: seconds, None (off) or _UNKNOWN.
    intervals: list[object] = field(default_factory=list)


_UNKNOWN = object()


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def _number(node: ast.expr, consts: dict[str, float]) -> float | None:
    """Value of a number, a constant, a product or a timedelta in seconds."""
    if isinstance(node, ast.Constant):
        value = node.value
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if isinstance(node, (ast.Name, ast.Attribute)):
        return consts.get(_name(node) or "")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        left, right = _number(node.left, consts), _number(node.right, consts)
        return None if left is None or right is None else left * right
    if isinstance(node, ast.Call) and _name(node.func) == "timedelta":
        parts = list(zip(_TIMEDELTA_ORDER, node.args)) + [(k.arg, k.value) for k in node.keywords]
        total = 0.0
        for unit, value_node in parts:
            value = _number(value_node, consts)
            if value is None or unit not in _TIMEDELTA_SECONDS:
                return None
            total += value * _TIMEDELTA_SECONDS[unit]
        return total
    return None


def _constants(tree: ast.Module, consts: dict[str, float]) -> dict[str, float]:
    out = dict(consts)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            continue
        if not isinstance(target, ast.Name):
            continue
        value = _number(node.value, out)
        if value is None:
            out.pop(target.id, None)
        else:
            out[target.id] = value
    return out


def _interval(node: ast.expr, consts: dict[str, float]) -> object:
    if isinstance(node, ast.Constant) and node.value is None:
        return None
    value = _number(node, consts)
    if value is None or value <= 0:
        return _UNKNOWN
    return int(value) if value == int(value) else value


def _read_class(node: ast.ClassDef, consts: dict[str, float]) -> _Class:
    info = _Class(bases=[name for name in map(_name, node.bases) if name])
    for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
        if not isinstance(call.func, ast.Attribute) or call.func.attr != "__init__":
            continue
        info.intervals += [_interval(k.value, consts) for k in call.keywords if k.arg == _INTERVAL]
    for item in node.body:
        if isinstance(item, ast.Assign) and any(_name(t) == _INTERVAL for t in item.targets):
            info.intervals.append(_interval(item.value, consts))
    return info


def _sources(component_dir: Path) -> list[ast.Module]:
    trees = []
    for path in sorted(Path(component_dir).rglob("*.py")):
        try:
            trees.append(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        except (SyntaxError, UnicodeDecodeError, ValueError, OSError):
            continue
    return trees


def scan_coordinators(component_dir: Path) -> list[CoordinatorInfo]:
    """Polling coordinators of the component, sorted by name.

    ``interval_s`` is None when the interval is not a fixed value in the code.
    Classes that only serve as a base and coordinators with the interval None
    are left out.
    """
    trees = _sources(component_dir)
    shared: dict[str, float] = {}
    const_path = Path(component_dir) / "const.py"
    if const_path.is_file():
        try:
            shared = _constants(ast.parse(const_path.read_text(encoding="utf-8")), {})
        except (SyntaxError, UnicodeDecodeError, ValueError, OSError):
            shared = {}

    classes: dict[str, _Class] = {}
    found: dict[str, list[object]] = {}
    for tree in trees:
        consts = _constants(tree, shared)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                classes[node.name] = _read_class(node, consts)
            elif isinstance(node, ast.Call) and _name(node.func) in _HA_COORDINATORS:
                values = [_interval(k.value, consts) for k in node.keywords if k.arg == _INTERVAL]
                found.setdefault(_name(node.func), []).extend(values or [None])

    def lineage(name: str, seen: frozenset[str] = frozenset()) -> list[str] | None:
        """The local classes from ``name`` up to a Home Assistant coordinator."""
        if name in _HA_COORDINATORS:
            return []
        if name in seen or name not in classes:
            return None
        for base in classes[name].bases:
            rest = lineage(base, seen | {name})
            if rest is not None:
                return [name, *rest]
        return None

    chains = {name: chain for name in classes if (chain := lineage(name))}
    parents = {parent for chain in chains.values() for parent in chain[1:]}
    for name, chain in chains.items():
        if name in parents:
            continue
        own = next((classes[c].intervals for c in chain if classes[c].intervals), [_UNKNOWN])
        found.setdefault(name, []).extend(own)

    out = []
    for name in sorted(found):
        values = set(found[name]) - {None}
        if values:
            value = values.pop() if len(values) == 1 else _UNKNOWN
            out.append(CoordinatorInfo(name, None if value is _UNKNOWN else value))
    return out


def _interval_keys(keys: Iterable[EntryKey]) -> list[dict]:
    found = []
    for key in keys:
        if key.secret or not (key.key == "interval" or key.key.endswith("_interval")):
            continue
        number = isinstance(key.default, (int, float)) and not isinstance(key.default, bool)
        found.append({"key": key.key, "where": key.where, "default": key.default if number else None})
    rank = {name: index for index, name in enumerate(_PREFERRED_KEYS)}
    return sorted(found, key=lambda k: (rank.get(k["key"], len(rank)), k["key"], k["where"]))


def _suggest(coordinators: list[CoordinatorInfo], keys: list[dict], floor_s: int) -> dict:
    none = {"interval": None, "diagnostic": None}
    if keys:
        # The unit of a key is not in the code, so there is no default either.
        return {**none, "interval": {"target": f"{keys[0]['where']}:{keys[0]['key']}", "default_s": None}}
    if len(coordinators) == 1:
        value = coordinators[0].interval_s
        default = None if value is None else max(value, floor_s)
        return {**none, "interval": {"target": ANY_COORDINATOR, "default_s": default}}
    known = [(max(c.interval_s, floor_s), c.name) for c in coordinators if c.interval_s is not None]
    if len(known) < 2:
        return none
    fast, slow = min(known), max(known)
    if fast[0] == slow[0]:
        if len(known) < len(coordinators):
            return none
        return {**none, "interval": {"target": ANY_COORDINATOR, "default_s": fast[0]}}
    return {
        "interval": {"target": f"coordinator:{fast[1]}", "default_s": fast[0]},
        "diagnostic": {
            "target": f"coordinator:{slow[1]}",
            "default_multiplier": max(1, round(slow[0] / fast[0])),
        },
    }


def polling_hint(component_dir: Path, keys: Iterable[EntryKey], floor_s: int) -> dict:
    """Possible targets and the suggested mapping for the installer form."""
    coordinators = scan_coordinators(component_dir)
    interval_keys = _interval_keys(keys)
    return {
        "coordinators": [{"name": c.name, "interval_s": c.interval_s} for c in coordinators],
        "keys": interval_keys,
        "suggestion": _suggest(coordinators, interval_keys, floor_s),
    }
