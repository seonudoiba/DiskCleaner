"""Unit tests for cleanup.py (Smart Clean, finders). Run: python -m unittest discover tests"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanup  # noqa: E402
import diskcleaner_core as core  # noqa: E402
from test_core import make_dir_link, make_file  # noqa: E402

DAY = 86400


def age(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t))


class SmartCleanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.junk = os.path.join(self.tmp, "junk")
        self.keep = os.path.join(self.tmp, "keep")
        make_file(os.path.join(self.junk, "old.tmp"), 1000)
        make_file(os.path.join(self.junk, "sub", "old2.tmp"), 500)
        make_file(os.path.join(self.junk, "new.tmp"), 300)
        make_file(os.path.join(self.keep, "precious.docx"), 4000)
        age(os.path.join(self.junk, "old.tmp"), 5)
        age(os.path.join(self.junk, "sub", "old2.tmp"), 5)
        age(os.path.join(self.junk, "sub"), 5)
        # a link inside the junk folder that points at files we must keep
        make_dir_link(self.keep, os.path.join(self.junk, "link_to_keep"))

    def tearDown(self):
        core.delete_permanently(self.tmp)

    def cat(self, **kw):
        return cleanup.CleanCategory("t", "Test", "", "system", [self.junk], **kw)

    def test_measure_respects_age_and_skips_links(self):
        c = cleanup.measure_category(self.cat(min_age_days=1))
        self.assertEqual(c.size, 1500)
        self.assertEqual(c.count, 2)
        c = cleanup.measure_category(self.cat())
        self.assertEqual(c.size, 1800)  # the linked 4000 bytes are never counted

    def test_clean_deletes_old_files_only_and_never_follows_links(self):
        c = self.cat(min_age_days=1)
        cleanup.measure_category(c)
        r = cleanup.clean_category(c)
        self.assertEqual(r["freed"], 1500)
        self.assertEqual(r["deleted"], 2)
        self.assertFalse(os.path.exists(os.path.join(self.junk, "old.tmp")))
        self.assertTrue(os.path.exists(os.path.join(self.junk, "new.tmp")))
        self.assertFalse(os.path.exists(os.path.join(self.junk, "sub")))  # emptied folder removed
        self.assertTrue(os.path.isdir(self.junk))                         # the root stays
        self.assertTrue(os.path.exists(os.path.join(self.keep, "precious.docx")))

    def test_patterns_and_non_recursive(self):
        make_file(os.path.join(self.junk, "thumbcache_1.db"), 77)
        make_file(os.path.join(self.junk, "sub", "thumbcache_2.db"), 88)
        c = cleanup.measure_category(self.cat(patterns=("thumbcache_*.db",), recursive=False))
        self.assertEqual(c.size, 77)

    def test_missing_root_is_fine(self):
        c = cleanup.CleanCategory("t", "T", "", "system", [os.path.join(self.tmp, "nope")])
        cleanup.measure_category(c)
        self.assertEqual((c.size, c.found), (0, []))
        self.assertEqual(cleanup.clean_category(c)["freed"], 0)

    def test_categories_have_unique_keys(self):
        cats = cleanup.clean_categories()
        keys = [c.key for c in cats]
        self.assertEqual(len(keys), len(set(keys)))
        for c in cats:
            self.assertIn(c.group, ("system", "browser", "apps", "dev"))

    def test_dedupe_roots(self):
        a = cleanup.CleanCategory("a", "A", "", "system", [self.junk])
        b = cleanup.CleanCategory("b", "B", "", "system", [self.junk + os.sep])
        cleanup._dedupe_roots([a, b])
        self.assertEqual(b.roots, [])


class FinderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        t = self.tmp
        self.big = 2 * 1024 * 1024
        data = os.urandom(self.big)
        for name in ("a.iso", os.path.join("copy", "a (1).iso"), os.path.join("copy2", "a.iso")):
            p = os.path.join(t, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
        # same size, different content
        other = bytearray(data)
        other[-1] ^= 0xFF
        with open(os.path.join(t, "not_a_dup.iso"), "wb") as f:
            f.write(bytes(other))
        make_file(os.path.join(t, "video.mp4"), 3 * 1024 * 1024)
        age(os.path.join(t, "video.mp4"), 800)
        # a hard link is the same file, not a duplicate
        os.link(os.path.join(t, "video.mp4"), os.path.join(t, "video_link.mp4"))
        make_file(os.path.join(t, "proj", "node_modules", "x", "i.js"), 2 * 1024 * 1024)
        make_file(os.path.join(t, "proj", "package.json"), 10)
        self.scanner = core.Scanner(t, workers=2)
        self.root = self.scanner.run()

    def tearDown(self):
        core.delete_permanently(self.tmp)

    def test_scanner_collects_big_files(self):
        names = sorted(b.name for b in self.scanner.big_files)
        self.assertEqual(names, ["a (1).iso", "a.iso", "a.iso", "i.js", "not_a_dup.iso",
                                 "video.mp4", "video_link.mp4"])

    def test_query_filters(self):
        big = self.scanner.big_files
        self.assertEqual(len(cleanup.query_files(big, min_size=1024 * 1024)), 7)
        old = cleanup.query_files(big, min_size=1024 * 1024, older_than_days=365)
        self.assertEqual(sorted(f.name for f in old), ["video.mp4", "video_link.mp4"])
        isos = cleanup.query_files(big, min_size=1024 * 1024, types=["diskimage"])
        self.assertEqual(len(isos), 4)
        hits = cleanup.query_files(big, min_size=1024 * 1024, text="copy2")
        self.assertEqual([f.path for f in hits], [os.path.join(self.tmp, "copy2", "a.iso")])

    def test_duplicates(self):
        # the test folder is in %TEMP% (AppData), which the app normally leaves out
        self.assertEqual(cleanup.find_duplicates(self.scanner.big_files), [])
        groups = cleanup.find_duplicates(self.scanner.big_files, only_user_files=False)
        self.assertEqual(len(groups), 1)
        self.assertEqual(sorted(f.name for f in groups[0]), ["a (1).iso", "a.iso", "a.iso"])

    def test_user_content_rule(self):
        self.assertTrue(cleanup.is_user_content(r"C:\Users\a\Videos\trip.mp4"))
        self.assertTrue(cleanup.is_user_content(r"D:\Backup\photos.zip"))
        self.assertFalse(cleanup.is_user_content(r"C:\Users\a\.local\bin\tool.exe"))
        self.assertFalse(cleanup.is_user_content(r"C:\Users\a\proj\node_modules\x\big.zip"))
        self.assertFalse(cleanup.is_user_content(r"C:\Users\a\proj\build\app.apk"))
        self.assertFalse(cleanup.is_user_content(r"C:\Users\a\Documents\lib.dll"))

    def test_file_type(self):
        self.assertEqual(cleanup.file_type("X.MKV"), "video")
        self.assertEqual(cleanup.file_type("setup.msi"), "installer")
        self.assertEqual(cleanup.file_type("readme"), "other")

    def test_dev_folders_and_unused(self):
        found = cleanup.dev_folders(self.root)
        self.assertEqual([n.name for n in found], ["node_modules"])
        self.assertEqual(cleanup.unused_dev_folders(self.root), [])   # touched just now
        nm = found[0]
        old = time.time() - 200 * DAY
        nm.mtime = old
        nm.parent.mtime = old
        for c in nm.parent.children:
            c.mtime = old
        self.assertEqual(cleanup.unused_dev_folders(self.root), [nm])

    def test_find_in_tree_and_remove_file(self):
        hit = core.find_in_tree(self.root, os.path.join(self.tmp, "copy", "a (1).iso"))
        self.assertEqual(hit[0], "file")
        node, name = hit[1], hit[2]
        before = self.root.size
        core.remove_file(node, name, self.big)
        self.assertEqual(self.root.size, before - self.big)
        self.assertEqual(node.files_count, 0)
        hit = core.find_in_tree(self.root, os.path.join(self.tmp, "proj", "node_modules"))
        self.assertEqual(hit[0], "dir")
        self.assertIsNone(core.find_in_tree(self.root, r"Z:\elsewhere"))


if __name__ == "__main__":
    unittest.main()
