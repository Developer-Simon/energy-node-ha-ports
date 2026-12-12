"""Packages that Home Assistant ships, so an integration may import them undeclared."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ha_ports_builder.deps import _normalize

# Import name to PyPI package. Fixed on purpose: a name is never guessed, so an
# untrusted integration cannot make the builder install a package of its choice.
IMPORT_DISTS = {
    "aiofiles": "aiofiles",
    "async_timeout": "async-timeout",
    "certifi": "certifi",
    "ciso8601": "ciso8601",
    "cryptography": "cryptography",
    "httpx": "httpx",
    "jinja2": "Jinja2",
    "jwt": "PyJWT",
    "orjson": "orjson",
    "PIL": "Pillow",
    "requests": "requests",
    "slugify": "python-slugify",
    "ulid_transform": "ulid-transform",
    "voluptuous": "voluptuous",
    "yaml": "PyYAML",
}


def imported_modules(folder: Path) -> set[str]:
    """Return the first name part of every absolute import below ``folder``."""
    found: set[str] = set()
    for path in sorted(Path(folder).rglob("*.py")):
        try:
            tree = ast.parse(path.read_bytes())
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    return found


def extra_requirements(folder: Path, declared: list[str]) -> list[str]:
    """Return the packages ``folder`` imports that ``declared`` does not name."""
    have = {_normalize(re.split(r"[\s<>=!~\[;@(]", item.strip(), maxsplit=1)[0]) for item in declared}
    wanted = {IMPORT_DISTS[name] for name in imported_modules(folder) if name in IMPORT_DISTS}
    return sorted(package for package in wanted if _normalize(package) not in have)
