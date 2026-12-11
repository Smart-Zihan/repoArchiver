# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## 0.1.1 - 2026-12-12

### Added

- Release assets download four at a time across the whole run instead of one file after another.

### Changed

- A refresh keeps the work mirror under `<archives-dir>/.mirrors/<archive_id>` and fetches into
  it, so only missing objects are transferred. Earlier versions cloned the whole repository on
  every run and deleted the mirror afterwards.
- `archive` leaves a single unchanged `code.bundle` on disk instead of writing it again.
- Mirrors left behind by earlier versions are removed on the next run of the same archive,
  including pack files git marked read-only; one that still cannot be removed is reported.
- `--snapshot` and `--rewrite-history` put the original refs back after writing the bundle, so the
  work mirror keeps pointing at what the remote has.

### Fixed

- `releases/index.json` records each asset's `local_path` relative to the archive directory, so a
  moved or copied archive still finds its files.
- The on-launch trace is throttled by default: it runs at most every 30 minutes, instead of before
  every `list`, `inspect` and `restore`.
- `state.json` records traces and syncs in separate keys (`last_trace_at`, `last_sync_at`).
- Source archives on GitHub Enterprise use the API URLs instead of a `codeload.github.com` address
  the instance does not serve.
- Asset digests reported by GitHub are stored, checked after every download, and compared by
  `verify`. A download whose content does not match is dropped and reported as a failure.
- A mirror clone interrupted by a hard kill leaves a staging directory; the next run deletes it
  once it has been idle for an hour and warns about it in the meantime.
- git redraws its progress with carriage returns; those are no longer counted as separate lines, so
  `--verbose` prints one line per phase instead of one per percentage point, and a progress bar is
  redrawn at most ten times a second.

## 0.1.0 - 2026-10-31

First release.

### Added

- `archive` stores a git repository as `code.bundle` plus release metadata and, on request,
  release assets. Scopes: `--only-code`, `--only-releases`.
- Cutoffs with `--since` / `--since-tag`. `--snapshot` keeps one root commit per ref;
  `--rewrite-history` keeps the commits at/after the cutoff as commits.
- Incremental bundle chains (`--incremental`) with `compact`.
- Ref selection (`--include-ref` / `--exclude-ref`) and orphan preservation (`--keep-orphans`).
- Release adapters for GitHub, GitLab, Gitea/Forgejo and Bitbucket, with retries and backoff,
  rate-limit handling and resumable downloads.
- `list`, `restore`, `inspect`, `archives`, `verify`, `sync`, `compact` and `schedule`.
- Tracking with `-t/--tracker`, on-launch `trace`, `trace_interval` and a `history.jsonl` log.
- Progress output (`--progress auto|always|never`, `-q`, `--verbose`) and English / Simplified
  Chinese messages (`--lang`, `$REPOARCHIVER_LANG`).
- `--archives-dir` and `archive --dir` for archives outside the configured root.

[0.1.1]: https://github.com/Smart-Zihan/repoArchiver/releases/tag/v0.1.1
[0.1.0]: https://github.com/Smart-Zihan/repoArchiver/releases/tag/v0.1.0
