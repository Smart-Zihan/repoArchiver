"""Release metadata and release-asset downloads."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import threading
import urllib.error
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import http, progress
from .errors import ArchiveError, warn
from .i18n import tr
from .layout import safe_component, write_json_atomic
from .platforms import platform_for
from .platforms.base import (
    SOURCE_SUFFIXES,
    make_asset,
    make_release,
    source_asset_name,
)
from .platforms.github import GITHUB_HOSTS, source_assets_for
from .platforms.github import normalize_release as normalize_release
from .selection import KIND_ASSET, KIND_SOURCE, Selection

USER_AGENT = http.USER_AGENT
HTTP_TIMEOUT = http.DEFAULT_TIMEOUT
MAX_PAGES = 50
PER_PAGE = 100
DEFAULT_WORKERS = 4

_PRINT_LOCK = threading.Lock()


def source_asset_url(owner: str, repo_name: str, tag: str, suffix: str) -> str:
    """Return the codeload URL of a generated GitHub source archive."""

    import urllib.parse

    ref = urllib.parse.quote(tag, safe="/")
    return f"https://codeload.github.com/{owner}/{repo_name}/{suffix}/refs/tags/{ref}"


def fetch_releases(
    src: str,
    token: str | None = None,
    *,
    platform: str | None = None,
    options: http.HttpOptions | None = None,
) -> list[dict[str, Any]]:
    """Fetch and normalize releases for src."""

    impl = platform_for(src, token, options, platform)
    return impl.fetch()


def asset_headers(
    src: str,
    token: str | None = None,
    platform: str | None = None,
) -> dict[str, str]:
    """Authentication headers a platform needs when downloading its assets."""

    impl = platform_for(src, token, None, platform)
    return impl.auth_headers()


def source_assets(
    release: dict[str, Any],
    repo_name: str,
    tag: str | None = None,
    owner: str = "",
    taken: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return the generated source archives of a GitHub-style release."""

    resolved_tag = str(tag or release.get("tag_name") or "").strip()

    def source_for(name: str, suffix: str) -> str | None:
        if owner:
            return source_asset_url(owner, repo_name, name, suffix)
        field = {"zip": "zipball_url", "tar.gz": "tarball_url"}.get(suffix)
        value = release.get(field) if field else None
        return value if isinstance(value, str) and value else None

    prepared = dict(release)
    prepared["tag_name"] = resolved_tag
    if taken:
        prepared["assets"] = [{"name": name} for name in taken]
    return source_assets_for(prepared, repo_name, owner, source_for)


def write_index(releases: list[dict[str, Any]], path: str | os.PathLike[str]) -> None:
    """Atomically write releases/index.json."""

    write_json_atomic(path, releases)


def read_index(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Read releases/index.json; a missing file yields an empty list."""

    index_path = Path(path)
    if not index_path.is_file():
        return []
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ArchiveError(f'cannot read release index "{index_path}": {exc}') from exc
    except json.JSONDecodeError as exc:
        raise ArchiveError(f'release index "{index_path}" is not valid JSON: {exc}') from exc
    if not isinstance(data, list):
        raise ArchiveError(f'release index "{index_path}" must contain a JSON array')
    return [item for item in data if isinstance(item, dict)]


def find_release(releases: list[dict[str, Any]], ref: str) -> dict[str, Any] | None:
    """Find a release whose tag matches ref (full ref, leaf, or tag name)."""

    candidates = {ref}
    leaf = ref.rsplit("/", 1)[-1]
    candidates.add(leaf)
    if ref.startswith("refs/tags/"):
        candidates.add(ref[len("refs/tags/") :])
    for release in releases:
        tag = release.get("tag_name")
        if isinstance(tag, str) and tag in candidates:
            return release
    return None


def download_asset(
    url: str,
    target: str | os.PathLike[str],
    token: str | None = None,
    expected_size: int | None = None,
    *,
    headers: dict[str, str] | None = None,
    options: http.HttpOptions | None = None,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """Download one asset to target atomically; return the written path."""

    merged = dict(headers or {})
    supplied = {name.lower() for name in merged}
    if token and not supplied & {"authorization", "private-token"}:
        merged["Authorization"] = f"Bearer {token}"
    return http.download(url, target, merged, options, expected_size, on_progress)


def _local_path(target: Path, archive_dir: str | os.PathLike[str] | None) -> str:
    """Record target relative to the archive root when it sits inside it."""

    if archive_dir is not None:
        try:
            return target.resolve().relative_to(Path(archive_dir).resolve()).as_posix()
        except ValueError:
            pass
    return str(target)


def digest_matches(target: str | os.PathLike[str], digest: str) -> bool:
    """Whether target hashes to digest ("algorithm:hex"); unchecked algorithms pass."""

    algorithm, _sep, expected = (digest or "").strip().partition(":")
    algorithm = algorithm.lower()
    if not expected or algorithm not in hashlib.algorithms_guaranteed:
        return True
    try:
        with Path(target).open("rb") as handle:
            actual = hashlib.file_digest(handle, algorithm).hexdigest()
    except OSError:
        return False
    return actual.lower() == expected.strip().lower()


def _asset_jobs(
    index: list[dict[str, Any]],
    pairs: list[tuple[str, str | os.PathLike[str]]],
    repo_name: str,
) -> list[tuple[str, dict[str, Any], Path]]:
    """Collect (tag, asset, destination) for the releases that have assets."""

    jobs: list[tuple[str, dict[str, Any], Path]] = []
    for tag, dest_dir in pairs:
        release = find_release(index, tag)
        if release is None:
            warn(tr('no release with tag "{tag}", no assets to download', tag=tag))
            continue
        if not release.get("assets") and repo_name:
            release["assets"] = source_assets(release, repo_name, tag)
        destination = Path(dest_dir)
        destination.mkdir(parents=True, exist_ok=True)
        jobs.extend(
            (tag, asset, destination)
            for asset in release.get("assets") or []
            if isinstance(asset, dict)
        )
    return jobs


def _report_download(
    reporter: progress.Reporter | None,
    tag: str,
    name: str,
    size: int,
) -> None:
    """Print one finished download without interleaving another thread."""

    with _PRINT_LOCK:
        if reporter is not None:
            reporter.break_line()
        print(tr("downloaded asset {tag}/{name} ({size} bytes)", tag=tag, name=name, size=size))


def _fetch_asset(
    job: tuple[str, dict[str, Any], Path],
    *,
    token: str | None,
    rules: Selection,
    headers: dict[str, str] | None,
    options: http.HttpOptions | None,
    archive_dir: str | os.PathLike[str] | None,
    reporter: progress.Reporter | None,
    show_bar: bool,
) -> str | None:
    """Download one asset in place; returns its name when the download failed."""

    tag, asset, destination = job
    name = Path(str(asset.get("name") or "")).name
    if not name:
        warn(
            tr(
                "failed to download asset {name}: invalid asset name",
                name=repr(asset.get("name")),
            )
        )
        return str(asset.get("name") or "<unnamed>")
    if not rules.allows_asset(tag, name, str(asset.get("kind") or KIND_ASSET)):
        return None

    target = destination / name
    expected_size = asset.get("size") if isinstance(asset.get("size"), int) else None
    digest = asset.get("digest")
    digest = digest if isinstance(digest, str) else ""
    already = target.is_file() and (
        expected_size is None or target.stat().st_size == expected_size
    )
    if already and digest and expected_size is None:
        already = digest_matches(target, digest)
    if already:
        asset["local_path"] = _local_path(target, archive_dir)
        return None

    url = asset.get("url")
    if not isinstance(url, str) or not url:
        warn(
            tr(
                "failed to download asset {name}: no download URL in release metadata",
                name=name,
            )
        )
        return name

    bar = None
    if show_bar and reporter is not None and reporter.interactive:
        label = f"{tag}/{name}"

        def bar(written: int, total: int | None, _label: str = label) -> None:
            reporter.download(_label, written, total)
    try:
        download_asset(
            url,
            target,
            token=token,
            expected_size=expected_size,
            headers=headers,
            options=options,
            on_progress=bar,
        )
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        warn(f"failed to download asset {name}: {exc}")
        return name
    except ArchiveError as exc:
        warn(f"failed to download asset {name}: {exc}")
        return name
    if digest and not digest_matches(target, digest):
        target.unlink(missing_ok=True)
        warn(tr("failed to download asset {name}: digest mismatch", name=name))
        return name

    asset["local_path"] = _local_path(target, archive_dir)
    _report_download(reporter, tag, name, target.stat().st_size)
    return None


def _run_jobs(
    jobs: list[tuple[str, dict[str, Any], Path]],
    *,
    token: str | None,
    rules: Selection,
    headers: dict[str, str] | None,
    options: http.HttpOptions | None,
    archive_dir: str | os.PathLike[str] | None,
    reporter: progress.Reporter | None,
    workers: int,
) -> list[str]:
    """Download the jobs, workers at a time; returns the names that failed."""

    if not jobs:
        return []
    show_bar = workers <= 1 or len(jobs) == 1
    fetch = functools.partial(
        _fetch_asset,
        token=token,
        rules=rules,
        headers=headers,
        options=options,
        archive_dir=archive_dir,
        reporter=reporter,
        show_bar=show_bar,
    )
    if show_bar:
        return [name for job in jobs if (name := fetch(job)) is not None]

    with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
        return [name for name in pool.map(fetch, jobs) if name is not None]


def download_assets(
    index: list[dict[str, Any]],
    tag: str,
    dest_dir: str | os.PathLike[str],
    token: str | None = None,
    *,
    repo_name: str = "",
    selection: Selection | None = None,
    headers: dict[str, str] | None = None,
    options: http.HttpOptions | None = None,
    archive_dir: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Download the in-scope assets of one release into dest_dir.

    local_path is recorded back into the index entry, relative to archive_dir
    when that is given. Returns the names that failed.
    """

    return _run_jobs(
        _asset_jobs(index, [(tag, dest_dir)], repo_name),
        token=token,
        rules=selection or Selection(),
        headers=headers,
        options=options,
        archive_dir=archive_dir,
        reporter=progress.progress(),
        workers=1,
    )


def download_release_assets(
    index: list[dict[str, Any]],
    pairs: list[tuple[str, str | os.PathLike[str]]],
    token: str | None = None,
    *,
    repo_name: str = "",
    selection: Selection | None = None,
    headers: dict[str, str] | None = None,
    options: http.HttpOptions | None = None,
    archive_dir: str | os.PathLike[str] | None = None,
    workers: int = DEFAULT_WORKERS,
) -> list[str]:
    """Download the assets of several releases, workers at a time.

    Each pair is (tag, destination directory). Returns the names that failed.
    """

    return _run_jobs(
        _asset_jobs(index, pairs, repo_name),
        token=token,
        rules=selection or Selection(),
        headers=headers,
        options=options,
        archive_dir=archive_dir,
        reporter=progress.progress(),
        workers=workers,
    )



def count_assets(index: list[dict[str, Any]]) -> dict[str, int]:
    """Count indexed assets by total, saved and source."""

    total = saved = sources = 0
    for release in index:
        for asset in release.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            total += 1
            if isinstance(asset.get("local_path"), str) and asset["local_path"]:
                saved += 1
            if asset.get("kind") == KIND_SOURCE:
                sources += 1
    return {"total": total, "saved": saved, "source": sources}


__all__ = [
    "DEFAULT_WORKERS",
    "GITHUB_HOSTS",
    "KIND_ASSET",
    "KIND_SOURCE",
    "MAX_PAGES",
    "PER_PAGE",
    "SOURCE_SUFFIXES",
    "asset_headers",
    "count_assets",
    "digest_matches",
    "download_asset",
    "download_assets",
    "download_release_assets",
    "fetch_releases",
    "find_release",
    "make_asset",
    "make_release",
    "read_index",
    "safe_component",
    "source_assets",
    "source_asset_name",
    "source_asset_url",
    "write_index",
]
