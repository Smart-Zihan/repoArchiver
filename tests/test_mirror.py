"""Work mirrors: clone once, fetch later."""

from __future__ import annotations

import os
import shutil
import time
import unittest

from support import commit, make_temp_dir, run_git

from repoArchiver.bundle import mirror_source, staging_age


class MirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("mirror-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        self.repo = self.tmp / "demo"
        self.repo.mkdir()
        run_git(self.repo, "init", "--quiet", "-b", "main")
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        run_git(self.repo, "add", "a.txt")
        commit(self.repo, "one")
        run_git(self.repo, "tag", "v1")

        self.mirror = self.tmp / ".mirrors" / "demo"
        mirror_source(str(self.repo), self.mirror, reuse=True)

    def refs(self) -> list[str]:
        listing = run_git(self.mirror, "for-each-ref", "--format=%(refname)").stdout
        return listing.split()

    def test_refresh_fetches_into_the_existing_mirror(self) -> None:
        marker = self.mirror / "MARKER"
        marker.write_text("keep\n", encoding="utf-8")

        (self.repo / "b.txt").write_text("two\n", encoding="utf-8")
        run_git(self.repo, "add", "b.txt")
        commit(self.repo, "two")
        head = run_git(self.repo, "rev-parse", "HEAD").stdout.strip()

        mirror_source(str(self.repo), self.mirror, reuse=True)

        self.assertTrue(marker.is_file(), "the mirror was cloned again, not refreshed")
        mirrored = run_git(self.mirror, "rev-parse", "refs/heads/main").stdout.strip()
        self.assertEqual(mirrored, head)

    def test_refresh_prunes_a_deleted_tag(self) -> None:
        self.assertIn("refs/tags/v1", self.refs())

        run_git(self.repo, "tag", "-d", "v1")
        mirror_source(str(self.repo), self.mirror, reuse=True)

        self.assertNotIn("refs/tags/v1", self.refs())

    def test_staging_age_follows_the_newest_entry(self) -> None:
        staging = self.tmp / ".mirrors" / ".demo.4242.tmp"
        (staging / "objects").mkdir(parents=True)
        idle = time.time() - 7200
        for path in (staging, staging / "objects"):
            os.utime(path, (idle, idle))
        self.assertGreaterEqual(staging_age(staging), 7100)

    def test_a_fresh_staging_directory_is_young(self) -> None:
        staging = self.tmp / ".mirrors" / ".demo.5252.tmp"
        staging.mkdir(parents=True)
        self.assertLess(staging_age(staging), 60)

    def test_foreign_directory_is_replaced_by_a_clone(self) -> None:
        squatter = self.tmp / "elsewhere"
        squatter.mkdir()
        (squatter / ".git-keep").write_text("noise\n", encoding="utf-8")

        mirror_source(str(self.repo), squatter, reuse=True)

        self.assertTrue((squatter / "HEAD").is_file())
        self.assertFalse((squatter / ".git-keep").exists())


if __name__ == "__main__":
    unittest.main()
