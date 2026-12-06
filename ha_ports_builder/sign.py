"""Ed25519 signatures of the catalog, made and checked with openssl."""

from __future__ import annotations

import subprocess
from pathlib import Path


def sign_file(path: Path, key: Path) -> Path:
    """Write the raw ed25519 signature of ``path`` to ``<path>.sig`` and return it."""
    sig = path.with_name(path.name + ".sig")
    subprocess.run(
        [
            "openssl", "pkeyutl", "-sign",
            "-inkey", str(key),
            "-rawin", "-in", str(path),
            "-out", str(sig),
        ],
        check=True,
        capture_output=True,
    )
    return sig


def verify_file(path: Path, sig: Path, pubkey: Path) -> bool:
    """Return True when ``sig`` is a valid signature of ``path`` for ``pubkey``."""
    result = subprocess.run(
        [
            "openssl", "pkeyutl", "-verify",
            "-pubin", "-inkey", str(pubkey),
            "-rawin", "-in", str(path),
            "-sigfile", str(sig),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0
