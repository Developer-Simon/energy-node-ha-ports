"""The polling block of a port: which requests follow the rates of config.json."""

from __future__ import annotations

from dataclasses import dataclass

COORDINATOR = "coordinator"
ANY_COORDINATOR = "coordinator:*"
UNITS = ("s", "min", "h")
_KEY_KINDS = ("data", "options")


@dataclass(frozen=True)
class Target:
    kind: str
    name: str
    unit: str | None = None


def parse_target(text: object) -> Target:
    """Parse ``coordinator:<class or *>`` or ``data|options:<key>:<s|min|h>``."""
    parts = text.split(":") if isinstance(text, str) else []
    if len(parts) == 2 and parts[0] == COORDINATOR:
        if parts[1] == "*" or parts[1].isidentifier():
            return Target(COORDINATOR, parts[1])
    if len(parts) == 3 and parts[0] in _KEY_KINDS and parts[1] and parts[2] in UNITS:
        return Target(parts[0], parts[1], parts[2])
    raise ValueError(f"unknown polling target {text!r}")


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _part(polling: dict, name: str, value_key: str, minimum: float) -> set[tuple[str, str]]:
    part = polling[name]
    if not isinstance(part, dict) or set(part) != {value_key, "targets"}:
        raise ValueError(f"polling.{name} needs exactly the fields {value_key} and targets")
    if not _number(part[value_key]) or not minimum <= part[value_key] < float("inf"):
        raise ValueError(f"polling.{name}.{value_key} must be a number of at least {minimum}")
    if not isinstance(part["targets"], list) or not part["targets"]:
        raise ValueError(f"polling.{name}.targets must be a list with at least one target")
    found: set[tuple[str, str]] = set()
    for text in part["targets"]:
        target = parse_target(text)
        if (target.kind, target.name) in found:
            raise ValueError(f"polling.{name}.targets lists {target.kind}:{target.name} twice")
        found.add((target.kind, target.name))
    return found


def validate_polling(polling: object, poll_floor_s: int) -> dict:
    """Return ``polling`` unchanged or raise ValueError with the first problem."""
    if not isinstance(polling, dict) or "interval" not in polling:
        raise ValueError("polling needs the field interval")
    unknown = sorted(set(polling) - {"interval", "diagnostic"})
    if unknown:
        raise ValueError("polling has unknown fields: " + ", ".join(unknown))
    interval = _part(polling, "interval", "default_s", poll_floor_s)
    if "diagnostic" in polling:
        diagnostic = _part(polling, "diagnostic", "default_multiplier", 1)
        if (COORDINATOR, "*") in interval | diagnostic:
            raise ValueError(f"{ANY_COORDINATOR} cannot be combined with polling.diagnostic")
        shared = sorted(f"{kind}:{name}" for kind, name in interval & diagnostic)
        if shared:
            raise ValueError("target in both polling parts: " + ", ".join(shared))
    if (COORDINATOR, "*") in interval and any(
        kind == COORDINATOR and name != "*" for kind, name in interval
    ):
        raise ValueError(f"{ANY_COORDINATOR} already covers every coordinator")
    return polling


def coordinator_names(polling: dict) -> set[str]:
    """Class names the block maps, without the wildcard."""
    targets = [parse_target(t) for part in polling.values() for t in part["targets"]]
    return {t.name for t in targets if t.kind == COORDINATOR and t.name != "*"}
