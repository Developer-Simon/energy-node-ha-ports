import hashlib
import io
import json
import stat
import tarfile
import urllib.error
import zipfile
from datetime import datetime

import pytest

from ha_ports_builder.github_source import (
    Source,
    SourceError,
    fetch,
    parse_repo,
    resolve,
)

SHA = "a" * 40
TAG = "v1.0.0"
TOP = f"n-{SHA}"
TAR_URL = f"https://codeload.github.com/o/n/tar.gz/{SHA}"
ZIP_URL = f"https://github.com/o/n/releases/download/{TAG}/demo.zip"
API = "https://api.github.com/repos/o/n"
MANIFEST = json.dumps({"domain": "demo", "name": "Demo", "version": "1.0.0"}).encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tar_bytes(files, links=()):
    """Build a tar.gz from full member names. links: (name, target, tarfile type)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target, kind in links:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = target
            tar.addfile(info)
    return buf.getvalue()


def zip_bytes(files, symlink=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink[0])
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, symlink[1])
    return buf.getvalue()


def in_top(files):
    return {f"{TOP}/{name}": data for name, data in files.items()}


def http_error(code, headers=None):
    return urllib.error.HTTPError("https://example.invalid", code, "error", headers or {}, None)


class FakeOpener:
    """Serves bytes per URL. Unknown URLs answer 404, HTTPError values are raised."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, headers=None):
        self.calls.append((url, headers))
        if url not in self.routes:
            raise http_error(404)
        body = self.routes[url]
        if isinstance(body, urllib.error.HTTPError):
            raise body
        return io.BytesIO(body)


def json_bytes(value):
    return json.dumps(value).encode()


def repo_routes(license_id="MIT"):
    return {
        API: json_bytes({"default_branch": "main", "license": {"spdx_id": license_id}}),
        f"{API}/releases/latest": json_bytes({"tag_name": TAG}),
        f"{API}/commits/{TAG}": json_bytes({"sha": SHA}),
    }


def test_parse_repo_forms():
    assert parse_repo("https://github.com/o/n") == "o/n"
    assert parse_repo("https://github.com/o/n.git") == "o/n"
    assert parse_repo("https://github.com/o/n/") == "o/n"
    assert parse_repo("o/n") == "o/n"
    assert parse_repo("  o/n  ") == "o/n"
    for bad in ["ftp://github.com/o/n", "https://evil.example/o/n", "o", "o/n/x", "o/..", ""]:
        with pytest.raises(ValueError):
            parse_repo(bad)


def test_resolve_release():
    fake = FakeOpener(repo_routes())
    src = resolve("https://github.com/o/n.git", None, opener=fake)
    assert src == Source(repo="o/n", ref=TAG, commit=SHA, release=True, license="MIT")
    assert src.kind == "hacs"
    assert src.listed is False


def test_resolve_no_release_uses_default_branch_commit():
    routes = {
        API: json_bytes({"default_branch": "main", "license": None}),
        f"{API}/commits/main": json_bytes({"sha": SHA}),
    }
    fake = FakeOpener(routes)
    src = resolve("o/n", None, opener=fake)
    assert src.ref is None
    assert src.release is False
    assert src.commit == SHA
    assert src.license is None
    assert not any("/commits/v" in url for url, _ in fake.calls)


def test_resolve_rate_limit():
    reset = int(datetime(2026, 12, 7, 9, 30).timestamp())
    headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}
    fake = FakeOpener({API: http_error(403, headers)})
    with pytest.raises(SourceError) as info:
        resolve("o/n", None, opener=fake)
    assert info.value.code == "GITHUB_RATE_LIMIT"
    assert "09:30" in info.value.detail


def test_resolve_not_found():
    with pytest.raises(SourceError) as info:
        resolve("o/missing", None, opener=FakeOpener({}))
    assert info.value.code == "GITHUB_NOT_FOUND"


def test_token_sent_only_when_set():
    fake = FakeOpener(repo_routes())
    resolve("o/n", None, opener=fake, token="tok")
    assert fake.calls
    assert all(headers and headers.get("Authorization") == "Bearer tok" for _, headers in fake.calls)

    fake = FakeOpener(repo_routes())
    resolve("o/n", None, opener=fake)
    assert fake.calls
    assert all(not headers or "Authorization" not in headers for _, headers in fake.calls)


def test_fetch_tarball_ok_sha(tmp_path):
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"name": "Demo"}),
        "custom_components/demo/manifest.json": MANIFEST,
        "custom_components/demo/__init__.py": b"x = 1\n",
    }))
    src = Source(repo="o/n", ref=TAG, commit=SHA, release=False, license="MIT")
    dest = tmp_path / "out"
    path, digest = fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert path == dest / "demo"
    assert (path / "manifest.json").read_bytes() == MANIFEST
    assert digest == sha256(tar)
    assert src.hacs == {"name": "Demo"}
    assert list(dest.iterdir()) == [path]


def test_fetch_zip_release_asset(tmp_path):
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"zip_release": True, "filename": "demo.zip"}),
        "custom_components/demo/manifest.json": MANIFEST,
    }))
    asset = zip_bytes({"manifest.json": MANIFEST, "__init__.py": b"x = 1\n"})
    src = Source(repo="o/n", ref=TAG, commit=SHA, release=True, license="MIT")
    dest = tmp_path / "out"
    path, digest = fetch(src, dest, opener=FakeOpener({TAR_URL: tar, ZIP_URL: asset}))
    assert path == dest / "demo"
    assert (path / "__init__.py").exists()
    assert digest == sha256(asset)
    assert digest != sha256(tar)


def test_fetch_content_in_root(tmp_path):
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"content_in_root": True}),
        "manifest.json": MANIFEST,
        "__init__.py": b"x = 1\n",
    }))
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "out"
    path, digest = fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert path == dest / "demo"
    assert (path / "manifest.json").exists()
    assert digest == sha256(tar)


@pytest.mark.parametrize("name", [f"{TOP}/../evil.py", "/abs/evil.py"])
def test_fetch_rejects_traversal(tmp_path, name):
    tar = tar_bytes({
        f"{TOP}/hacs.json": b"{}",
        f"{TOP}/custom_components/demo/manifest.json": MANIFEST,
        name: b"print(1)\n",
    })
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "out"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"
    assert not dest.exists() or list(dest.iterdir()) == []
    assert not (tmp_path / "evil.py").exists()


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_fetch_rejects_symlink(tmp_path, kind):
    tar = tar_bytes(
        in_top({
            "hacs.json": b"{}",
            "custom_components/demo/manifest.json": MANIFEST,
        }),
        links=[(f"{TOP}/custom_components/demo/link", "/etc/passwd", kind)],
    )
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "out"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"
    assert not dest.exists() or list(dest.iterdir()) == []


def test_fetch_rejects_zip_symlink(tmp_path):
    tar = tar_bytes(in_top({"hacs.json": json_bytes({"zip_release": True, "filename": "demo.zip"})}))
    asset = zip_bytes(
        {"manifest.json": MANIFEST},
        symlink=("link", "/etc/passwd"),
    )
    src = Source(repo="o/n", ref=TAG, commit=SHA, release=True, license=None)
    dest = tmp_path / "out"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar, ZIP_URL: asset}))
    assert info.value.code == "ARCHIVE_UNSAFE"
    assert not dest.exists() or list(dest.iterdir()) == []


def test_fetch_multiple_domains(tmp_path):
    tar = tar_bytes(in_top({
        "custom_components/demo/manifest.json": MANIFEST,
        "custom_components/other/manifest.json": json_bytes({"domain": "other"}),
    }))
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "out"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "MULTIPLE_DOMAINS"
    assert info.value.domains == ["demo", "other"]
    assert not dest.exists() or list(dest.iterdir()) == []

    path, _ = fetch(src, tmp_path / "out2", domain="other", opener=FakeOpener({TAR_URL: tar}))
    assert path.name == "other"


def test_fetch_domain_mismatch(tmp_path):
    tar = tar_bytes(in_top({"custom_components/demo/manifest.json": MANIFEST}))
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "a"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, domain="other", opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "DOMAIN_MISMATCH"
    assert not dest.exists() or list(dest.iterdir()) == []

    # The folder is named demo, but its manifest claims another domain.
    tar = tar_bytes(in_top({"custom_components/demo/manifest.json": json_bytes({"domain": "other"})}))
    dest = tmp_path / "b"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "DOMAIN_MISMATCH"
    assert not dest.exists() or list(dest.iterdir()) == []


def test_fetch_archive_download_size_limit(tmp_path, monkeypatch):
    from ha_ports_builder import github_source

    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"content_in_root": True}),
        "manifest.json": MANIFEST,
    }))
    monkeypatch.setattr(github_source, "MAX_DOWNLOAD_BYTES", len(tar) - 1)
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    dest = tmp_path / "out"
    with pytest.raises(SourceError) as info:
        fetch(src, dest, opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"
    assert list(dest.iterdir()) == []


def test_fetch_member_count_limit(tmp_path, monkeypatch):
    from ha_ports_builder import github_source

    monkeypatch.setattr(github_source, "MAX_MEMBERS", 2)
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"content_in_root": True}),
        "manifest.json": MANIFEST,
        "__init__.py": b"x = 1\n",
    }))
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    with pytest.raises(SourceError) as info:
        fetch(src, tmp_path / "out", opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"


def test_fetch_extracted_size_limit_tar(tmp_path, monkeypatch):
    from ha_ports_builder import github_source

    monkeypatch.setattr(github_source, "MAX_EXTRACTED_BYTES", 100)
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"content_in_root": True}),
        "manifest.json": MANIFEST,
        "__init__.py": b"x" * 200,
    }))
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    with pytest.raises(SourceError) as info:
        fetch(src, tmp_path / "out", opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"


def test_fetch_extracted_size_limit_zip(tmp_path, monkeypatch):
    from ha_ports_builder import github_source

    monkeypatch.setattr(github_source, "MAX_EXTRACTED_BYTES", 100)
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"zip_release": True, "filename": "demo.zip"}),
        "custom_components/demo/manifest.json": MANIFEST,
    }))
    asset = zip_bytes({"manifest.json": MANIFEST, "__init__.py": b"x" * 200})
    src = Source(repo="o/n", ref=TAG, commit=SHA, release=True, license="MIT")
    with pytest.raises(SourceError) as info:
        fetch(src, tmp_path / "out", opener=FakeOpener({TAR_URL: tar, ZIP_URL: asset}))
    assert info.value.code == "ARCHIVE_UNSAFE"


def test_fetch_rejects_backslash_name(tmp_path):
    tar = tar_bytes({
        f"{TOP}/hacs.json": b"{}",
        f"{TOP}/custom_components/demo/manifest.json": MANIFEST,
        f"{TOP}\\evil.py": b"print(1)\n",
    })
    src = Source(repo="o/n", ref=None, commit=SHA, release=False, license=None)
    with pytest.raises(SourceError) as info:
        fetch(src, tmp_path / "out", opener=FakeOpener({TAR_URL: tar}))
    assert info.value.code == "ARCHIVE_UNSAFE"


def test_fetch_quotes_release_asset_name(tmp_path):
    tar = tar_bytes(in_top({
        "hacs.json": json_bytes({"zip_release": True, "filename": "demo file.zip"}),
        "custom_components/demo/manifest.json": MANIFEST,
    }))
    asset = zip_bytes({"manifest.json": MANIFEST, "__init__.py": b"x = 1\n"})
    quoted_url = f"https://github.com/o/n/releases/download/{TAG}/demo%20file.zip"
    src = Source(repo="o/n", ref=TAG, commit=SHA, release=True, license="MIT")
    path, _ = fetch(src, tmp_path / "out", opener=FakeOpener({TAR_URL: tar, quoted_url: asset}))
    assert (path / "__init__.py").exists()
