"""Fetch a custom Home Assistant integration from GitHub and unpack it safely.

The archive comes from an untrusted repository. Every member is checked before
anything is extracted, and extraction happens in a staging folder inside the
destination, so a failure leaves the destination as it was.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import stat
import tarfile
import tempfile
import urllib.error
import urllib.parse
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from ha_ports_builder.fetch import _urlopen

API = "https://api.github.com"
CODELOAD = "https://codeload.github.com"
GITHUB = "https://github.com"

_REPO_RE = re.compile(
    r"^(?:https://github\.com/)?([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
_DOMAIN_RE = re.compile(r"^[a-z0-9_]+$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_EXTRACTED_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 20000


class SourceError(Exception):
    """A GitHub source could not be resolved, fetched or unpacked safely."""

    def __init__(self, code: str, detail: str, domains: list[str] | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.domains = list(domains or [])


@dataclass
class Source:
    repo: str
    ref: str | None
    commit: str
    release: bool
    license: str | None
    listed: bool = False
    kind: str = "hacs"
    hacs: dict = field(default_factory=dict)


def parse_repo(text: str) -> str:
    """Return owner/name for a GitHub URL or an owner/name pair."""
    match = _REPO_RE.match(text.strip())
    if not match:
        raise ValueError(f"not a GitHub repository: {text!r}")
    owner, name = match.group(1), match.group(2)
    if name in (".", ".."):
        raise ValueError(f"not a GitHub repository: {text!r}")
    return f"{owner}/{name}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rate_limit_error(exc: urllib.error.HTTPError) -> SourceError | None:
    if exc.code not in (403, 429) or exc.headers is None:
        return None
    if exc.headers.get("X-RateLimit-Remaining") != "0":
        return None
    when = "an unknown time"
    try:
        reset = int(exc.headers.get("X-RateLimit-Reset", ""))
        when = datetime.fromtimestamp(reset).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return SourceError("GITHUB_RATE_LIMIT", f"GitHub rate limit reached, resets at {when}")


def _get(url, opener, headers=None, missing_ok=False, limit=None) -> bytes | None:
    """Return the body of a GET request. A 404 returns None when missing_ok is set.

    With limit set, a body larger than limit bytes is ARCHIVE_UNSAFE.
    """
    try:
        if headers is None:
            response = opener(url)
        else:
            response = opener(url, headers=headers)
        with response as resp:
            if limit is None:
                return resp.read()
            body = resp.read(limit + 1)
        if len(body) > limit:
            raise SourceError("ARCHIVE_UNSAFE", f"download from {url} is larger than {limit} bytes")
        return body
    except urllib.error.HTTPError as exc:
        limited = _rate_limit_error(exc)
        if limited is not None:
            raise limited from None
        if exc.code == 404:
            if missing_ok:
                return None
            raise SourceError("GITHUB_NOT_FOUND", f"{url} does not exist") from None
        raise SourceError("DOWNLOAD", f"HTTP {exc.code} for {url}") from None
    except (OSError, ValueError) as exc:
        raise SourceError("DOWNLOAD", f"{url} could not be read: {exc}") from None


def _api_json(path, name, opener, headers, missing_ok=False):
    body = _get(f"{API}/repos/{name}{path}", opener, headers=headers, missing_ok=missing_ok)
    if body is None:
        return None
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise SourceError("DOWNLOAD", f"invalid JSON from GitHub: {exc}") from None
    if not isinstance(data, dict):
        raise SourceError("DOWNLOAD", "unexpected answer from GitHub")
    return data


def _need(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SourceError("DOWNLOAD", f"GitHub answer has no '{key}'")
    return value


def resolve(repo: str, ref: str | None, opener=_urlopen, token: str | None = None) -> Source:
    """Resolve a repository to a release or a commit of its default branch.

    With ref None the latest release is used, or the default branch when the
    repository has no release. The token, when given, is only sent to the API.
    """
    name = parse_repo(repo)
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    info = _api_json("", name, opener, headers)
    license_info = info.get("license")
    spdx = license_info.get("spdx_id") if isinstance(license_info, dict) else None
    license_id = spdx if isinstance(spdx, str) and spdx not in ("", "NOASSERTION") else None

    if ref is None:
        latest = _api_json("/releases/latest", name, opener, headers, missing_ok=True)
        if latest is not None:
            tag = _need(latest, "tag_name")
            commit = _need(
                _api_json(f"/commits/{urllib.parse.quote(tag, safe='')}", name, opener, headers),
                "sha",
            )
            return Source(repo=name, ref=tag, commit=commit, release=True, license=license_id)
        branch = _need(info, "default_branch")
        commit = _need(
            _api_json(f"/commits/{urllib.parse.quote(branch, safe='')}", name, opener, headers),
            "sha",
        )
        return Source(repo=name, ref=None, commit=commit, release=False, license=license_id)

    quoted = urllib.parse.quote(ref, safe="")
    release = _api_json(f"/releases/tags/{quoted}", name, opener, headers, missing_ok=True)
    commit = _need(_api_json(f"/commits/{quoted}", name, opener, headers), "sha")
    return Source(
        repo=name, ref=ref, commit=commit, release=release is not None, license=license_id
    )


def _check_name(name: str) -> None:
    path = PurePosixPath(name)
    if (
        name.startswith("/")
        or "\\" in name
        or path.is_absolute()
        or _DRIVE_RE.match(name)
        or ".." in path.parts
    ):
        raise SourceError("ARCHIVE_UNSAFE", f"unsafe path in archive: {name}")


def _check_limits(count: int, total: int) -> None:
    if count > MAX_MEMBERS:
        raise SourceError("ARCHIVE_UNSAFE", f"archive has more than {MAX_MEMBERS} members")
    if total > MAX_EXTRACTED_BYTES:
        raise SourceError(
            "ARCHIVE_UNSAFE", f"archive unpacks to more than {MAX_EXTRACTED_BYTES} bytes"
        )


def _extract_tar(data: bytes, out: Path) -> Path:
    """Extract a GitHub tarball into out and return the repository root inside it."""
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        raise SourceError("FETCH", f"archive is not a tar.gz file: {exc}") from None
    with tar:
        try:
            members = tar.getmembers()
        except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
            raise SourceError("FETCH", f"archive is damaged: {exc}") from None
        _check_limits(len(members), sum(max(m.size, 0) for m in members))
        tops = set()
        for member in members:
            _check_name(member.name)
            if member.issym() or member.islnk():
                raise SourceError("ARCHIVE_UNSAFE", f"link in archive: {member.name}")
            parts = PurePosixPath(member.name).parts
            if parts:
                tops.add(parts[0])
        if len(tops) != 1:
            raise SourceError("NO_COMPONENT", "archive has no single top folder")
        out.mkdir(parents=True, exist_ok=True)
        try:
            tar.extractall(out, filter="data")
        except tarfile.FilterError as exc:
            raise SourceError("ARCHIVE_UNSAFE", str(exc)) from None
        except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
            raise SourceError("FETCH", f"archive could not be unpacked: {exc}") from None
    root = out / tops.pop()
    if not root.is_dir():
        raise SourceError("NO_COMPONENT", "archive top folder is not a folder")
    return root


def _extract_zip(data: bytes, out: Path) -> Path:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise SourceError("FETCH", f"asset is not a zip file: {exc}") from None
    with zf:
        try:
            infos = zf.infolist()
            _check_limits(len(infos), sum(info.file_size for info in infos))
            for info in infos:
                _check_name(info.filename)
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise SourceError("ARCHIVE_UNSAFE", f"link in archive: {info.filename}")
            out.mkdir(parents=True, exist_ok=True)
            zf.extractall(out)
        except SourceError:
            raise
        except (zipfile.BadZipFile, OSError, EOFError, zlib.error) as exc:
            raise SourceError("FETCH", f"asset could not be unpacked: {exc}") from None
    return out


def _read_json_file(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SourceError("FETCH", f"{what} is not readable: {exc}") from None
    if not isinstance(data, dict):
        raise SourceError("FETCH", f"{what} is not a JSON object")
    return data


def _read_hacs(root: Path) -> dict:
    path = root / "hacs.json"
    if not path.is_file():
        return {}
    return _read_json_file(path, "hacs.json")


def _read_manifest(component: Path) -> dict:
    path = component / "manifest.json"
    if not path.is_file():
        raise SourceError("NO_COMPONENT", "component has no manifest.json")
    return _read_json_file(path, "manifest.json")


def _asset_name(value) -> str:
    if (
        not isinstance(value, str)
        or value in ("", ".", "..")
        or "/" in value
        or "\\" in value
    ):
        raise SourceError("ARCHIVE_UNSAFE", f"release asset name is not a plain file name: {value!r}")
    return value


def _select_component(root: Path, domain: str | None) -> tuple[Path, str]:
    """Return the custom_components/<name> folder and its name."""
    custom = root / "custom_components"
    if not custom.is_dir():
        raise SourceError("NO_COMPONENT", "repository has no custom_components folder")
    folders = sorted(p.name for p in custom.iterdir() if p.is_dir())
    if not folders:
        raise SourceError("NO_COMPONENT", "custom_components holds no integration")
    if domain is not None:
        if domain not in folders:
            raise SourceError("DOMAIN_MISMATCH", f"no custom_components/{domain} folder")
        return custom / domain, domain
    if len(folders) > 1:
        raise SourceError(
            "MULTIPLE_DOMAINS",
            "repository holds several integrations: " + ", ".join(folders),
            domains=folders,
        )
    return custom / folders[0], folders[0]


def fetch(source: Source, dest, domain: str | None = None, opener=_urlopen) -> tuple[Path, str]:
    """Download the source, unpack it safely and place the component in dest/<domain>.

    Returns the component folder and the SHA-256 of the archive it came from.
    Also stores the content of hacs.json in source.hacs. On error dest stays unchanged.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=dest))
    try:
        tar_data = _get(
            f"{CODELOAD}/{source.repo}/tar.gz/{source.commit}",
            opener,
            limit=MAX_DOWNLOAD_BYTES,
        )
        root = _extract_tar(tar_data, stage / "tar")
        hacs = _read_hacs(root)
        source.hacs = hacs
        archive_sha = _sha256(tar_data)

        if hacs.get("zip_release") is True and source.release:
            if not source.ref:
                raise SourceError("FETCH", "release source without a tag")
            filename = _asset_name(hacs.get("filename"))
            url = (
                f"{GITHUB}/{source.repo}/releases/download/"
                f"{urllib.parse.quote(source.ref, safe='')}/"
                f"{urllib.parse.quote(filename, safe='')}"
            )
            zip_data = _get(url, opener, limit=MAX_DOWNLOAD_BYTES)
            component_root = _extract_zip(zip_data, stage / "zip")
            archive_sha = _sha256(zip_data)
            manifest = _read_manifest(component_root)
            found = manifest.get("domain")
        elif hacs.get("content_in_root") is True:
            component_root = root
            manifest = _read_manifest(component_root)
            found = manifest.get("domain")
        else:
            component_root, folder = _select_component(root, domain)
            manifest = _read_manifest(component_root)
            found = folder
            if manifest.get("domain") != folder:
                raise SourceError(
                    "DOMAIN_MISMATCH",
                    f"manifest.json domain does not match the folder {folder}",
                )

        if not isinstance(found, str) or not _DOMAIN_RE.match(found):
            raise SourceError("DOMAIN_MISMATCH", "component domain is not a valid name")
        if domain is not None and domain != found:
            raise SourceError("DOMAIN_MISMATCH", f"component is {found}, not {domain}")

        target = dest / found
        if target.exists():
            raise SourceError("FETCH", f"{target} already exists")
        shutil.move(str(component_root), str(target))
        return target, archive_sha
    finally:
        shutil.rmtree(stage, ignore_errors=True)
