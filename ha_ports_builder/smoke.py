"""Smoke test for an installed port: static import check, then a live run.

Exit codes: 0 ok, 1 port error, 3 network error only.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.resources
import json
import pkgutil
import socket
import sys

import aiohttp
from energy_node_common.ha.exceptions import ConfigEntryNotReady
from energy_node_common.ha.helpers.update_coordinator import UpdateFailed
from energy_node_common.ha.runtime import run_integration

EXIT_OK = 0
EXIT_PORT_ERROR = 1
EXIT_NETWORK = 3

NETWORK_ERRORS = (aiohttp.ClientConnectionError, TimeoutError, socket.gaierror, ConnectionError)


def _is_network(item: BaseException) -> bool:
    """DNS, connection, timeout and HTTP 5xx and 429 count as network. Other HTTP 4xx and other OSErrors do not."""
    if isinstance(item, aiohttp.ClientResponseError):
        return item.status >= 500 or item.status == 429
    return isinstance(item, NETWORK_ERRORS)
NOT_READY_ERRORS = (ConfigEntryNotReady, UpdateFailed)


class RecordingClient:
    """Stands in for the MQTT client and records what the port publishes."""

    def __init__(self) -> None:
        self.published: list[tuple[str, object]] = []
        self.state_topics: set[str] = set()
        self.state_published = False

    def publish(self, topic, payload=None, qos=0, retain=False, **_):
        self.published.append((topic, payload))
        if isinstance(payload, str) and topic.endswith("/config"):
            try:
                config = json.loads(payload)
            except ValueError:
                config = None
            if isinstance(config, dict) and "state_topic" in config:
                self.state_topics.add(config["state_topic"])
        if topic in self.state_topics:
            self.state_published = True

    def will_set(self, topic, payload=None, qos=0, retain=False, **_):
        pass

    def loop_start(self) -> None:
        pass

    def loop_stop(self) -> None:
        pass


def _static_check(package: str) -> str | None:
    """Import every module of the package. Returns an error message or None."""
    current = package
    try:
        root = importlib.import_module(package)
        pending = [(package, root.__path__)]
        while pending:
            name, path = pending.pop()
            for info in pkgutil.iter_modules(path):
                current = f"{name}.{info.name}"
                module = importlib.import_module(current)
                if info.ispkg:
                    pending.append((current, module.__path__))
    except Exception as exc:  # any import-time failure is a port error
        return f"{current}: {type(exc).__name__}: {exc}"
    return None


def _chain(exc: BaseException) -> list[BaseException]:
    seen: set[int] = set()
    found: list[BaseException] = []
    stack: list[BaseException | None] = [exc]
    while stack:
        item = stack.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        found.append(item)
        stack.extend([item.__cause__, item.__context__])
    return found


def _classify(exc: BaseException) -> int:
    chain = _chain(exc)
    if not any(_is_network(item) for item in chain):
        return EXIT_PORT_ERROR
    if _is_network(exc):
        return EXIT_NETWORK
    if any(isinstance(item, NOT_READY_ERRORS) for item in chain):
        return EXIT_NETWORK
    return EXIT_PORT_ERROR


def _report(exc: BaseException, code: int) -> None:
    if code == EXIT_NETWORK:
        network = next(item for item in _chain(exc) if _is_network(item))
        print(f"network error: {network}", file=sys.stderr)
    else:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)


async def _live(package: str, domain: str, record: dict, timeout: float) -> int:
    client = RecordingClient()
    ready = asyncio.Event()
    task = asyncio.create_task(
        run_integration(
            package, domain, record, client,
            base_topic=f"smoke/{domain}", ready=ready,
        )
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        while True:
            if task.done():
                exc = task.exception() if not task.cancelled() else None
                if exc is None:
                    print("error: integration stopped without an error", file=sys.stderr)
                    return EXIT_PORT_ERROR
                code = _classify(exc)
                _report(exc, code)
                return code
            if ready.is_set() and client.state_published:
                print(f"ok: {len(client.published)} messages published")
                return EXIT_OK
            if loop.time() >= deadline:
                print(
                    f"error: timed out after {timeout}s waiting for a state topic",
                    file=sys.stderr,
                )
                return EXIT_PORT_ERROR
            await asyncio.sleep(0.05)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ha_ports_builder.smoke")
    parser.add_argument("domain")
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args(argv)

    package = f"energy_node_ha_{args.domain}"
    error = _static_check(package)
    if error is not None:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_PORT_ERROR
    if args.static_only:
        print("ok: static import check passed")
        return EXIT_OK

    try:
        port = json.loads(
            importlib.resources.files(package).joinpath("port.json").read_text(encoding="utf-8")
        )
        record = port["smoke_record"]
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: cannot read smoke_record from port.json: {exc}", file=sys.stderr)
        return EXIT_PORT_ERROR
    return asyncio.run(_live(package, args.domain, record, args.timeout))


if __name__ == "__main__":
    sys.exit(main())
