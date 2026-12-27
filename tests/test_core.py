"""Unit tests for diskcleaner_core. Run:  python -m pytest tests  (or python tests/test_core.py)"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import diskcleaner_core as core  # noqa: E402


def make_file(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)


def make_dir_link(target, link):
    """A symlink, or on Windows without the symlink privilege a junction
    (which needs no special rights and is treated the same by the app)."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi
        _winapi.CreateJunction(target, link)


def is_dir_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        t = self.tmp
        make_file(os.path.join(t, "big", "a.bin"), 50_000)
        make_file(os.path.join(t, "big", "b.bin"), 30_000)
        make_file(os.path.join(t, "big", "inner", "c.bin"), 20_000)
        make_file(os.path.join(t, "small", "d.txt"), 100)
        make_file(os.path.join(t, "proj", "node_modules", "pkg", "index.js"), 7_000)
        make_file(os.path.join(t, "proj", "src", "app.js"), 500)
        make_file(os.path.join(t, "root.txt"), 10)
        for i in range(core.TOP_FILES_PER_DIR + 5):
            make_file(os.path.join(t, "many", f"f{i:03}.dat"), i + 1)
        make_dir_link(os.path.join(t, "big"), os.path.join(t, "link_to_big"))

    def tearDown(self):
        core.delete_permanently(self.tmp)

    def scan(self):
        return core.Scanner(self.tmp, workers=4).run()

    def test_totals(self):
        root = self.scan()
        n = core.TOP_FILES_PER_DIR + 5
        many_bytes = n * (n + 1) // 2
        expected = 50_000 + 30_000 + 20_000 + 100 + 7_000 + 500 + 10 + many_bytes
        self.assertEqual(root.size, expected)
        self.assertEqual(root.file_total, 7 + n)
        # link is listed but not followed (no double counting)
        link = [c for c in root.children if c.name == "link_to_big"][0]
        self.assertTrue(link.is_link)
        self.assertEqual(link.size, 0)

    def test_sorted_largest_first(self):
        root = self.scan()
        sizes = [c.size for c in root.children]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertEqual(root.children[0].name, "big")
        self.assertEqual(root.children[0].size, 100_000)
        self.assertEqual(root.children[0].dir_total, 1)

    def test_top_files_and_other(self):
        root = self.scan()
        many = [c for c in root.children if c.name == "many"][0]
        self.assertEqual(len(many.top_files), core.TOP_FILES_PER_DIR)
        largest = many.largest_files()
        self.assertEqual(largest[0], (core.TOP_FILES_PER_DIR + 5, f"f{core.TOP_FILES_PER_DIR + 4:03}.dat"))
        cnt, b = many.other_files()
        self.assertEqual(cnt, 5)
        self.assertEqual(b, 1 + 2 + 3 + 4 + 5)

    def test_find_dev_folders(self):
        root = self.scan()
        found = core.find_named_folders(root, core.DEV_FOLDER_NAMES)
        self.assertEqual([f.name for f in found], ["node_modules"])
        self.assertEqual(found[0].size, 7_000)

    def test_cancel(self):
        s = core.Scanner(self.tmp)
        s.cancel()
        root = s.run()
        self.assertLessEqual(root.size, 10)

    def test_permission_denied_counts_error(self):
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("chmod not effective here")
        locked = os.path.join(self.tmp, "locked")
        make_file(os.path.join(locked, "x"), 10)
        os.chmod(locked, 0)
        try:
            root = self.scan()
            node = [c for c in root.children if c.name == "locked"][0]
            self.assertTrue(node.denied_self)
            self.assertGreaterEqual(root.errors, 1)
        finally:
            os.chmod(locked, 0o755)

    def test_delete_permanently_and_detach(self):
        root = self.scan()
        big = root.children[0]
        before = root.size
        r = core.delete_permanently(big.path, big.size)
        self.assertTrue(r.ok)
        self.assertFalse(os.path.exists(big.path))
        core.detach(big)
        self.assertEqual(root.size, before - 100_000)
        self.assertNotIn(big, root.children)
        # the symlink that pointed at it is still there but dangling
        self.assertTrue(is_dir_link(os.path.join(self.tmp, "link_to_big")))

    def test_delete_symlink_removes_only_link(self):
        link = os.path.join(self.tmp, "link_to_big")
        r = core.delete_permanently(link)
        self.assertTrue(r.ok)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "big", "a.bin")))

    def test_delete_readonly_file(self):
        p = os.path.join(self.tmp, "small", "d.txt")
        os.chmod(p, 0o444)
        r = core.delete_permanently(os.path.join(self.tmp, "small"), 100)
        self.assertTrue(r.ok, r.errors)

    def test_empty_folder_contents(self):
        r = core.empty_folder_contents(os.path.join(self.tmp, "big"))
        self.assertTrue(r.ok)
        self.assertEqual(r.freed, 100_000)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "big")))
        self.assertEqual(os.listdir(os.path.join(self.tmp, "big")), [])

    def test_path_size(self):
        self.assertEqual(core.path_size(os.path.join(self.tmp, "big")), 100_000)
        self.assertEqual(core.path_size(os.path.join(self.tmp, "nope")), 0)

    def test_drop_nested(self):
        a = os.path.join(self.tmp, "big")
        b = os.path.join(self.tmp, "big", "inner")
        c = os.path.join(self.tmp, "bigger")
        kept = core.drop_nested([(b, 1), (a, 2), (c, 3)])
        self.assertEqual(sorted(k[0] for k in kept), sorted([a, c]))

    def test_recycle_without_windows_is_graceful(self):
        if os.name == "nt":
            self.skipTest("real recycle bin")
        r = core.recycle(os.path.join(self.tmp, "small"))
        # either send2trash is installed and it worked, or we get a clear message
        if not r.ok:
            self.assertIn("Recycle Bin", r.message)
            self.assertTrue(os.path.exists(os.path.join(self.tmp, "small")))


WIN_ENV = {
    "SystemDrive": "C:", "SystemRoot": r"C:\Windows",
    "ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": r"C:\Program Files (x86)",
    "ProgramData": r"C:\ProgramData", "USERPROFILE": r"C:\Users\Ade",
    "APPDATA": r"C:\Users\Ade\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\Ade\AppData\Local",
    "TEMP": r"C:\Users\Ade\AppData\Local\Temp", "PUBLIC": r"C:\Users\Public",
}


class ProtectionTests(unittest.TestCase):
    def level(self, p):
        return core.protection(p, env=WIN_ENV, windows=True)[0]

    def test_blocks_system(self):
        for p in [r"C:\Windows", r"c:\windows\System32", r"C:\Windows\WinSxS\x",
                  r"C:\Program Files", r"C:\Program Files\App", r"C:\Program Files (x86)\X",
                  r"C:\System Volume Information", r"C:\$Recycle.Bin", r"C:\\",  "C:",
                  r"D:\\", r"C:\Users", r"C:\Users\Ade", r"C:\Users\SomeoneElse",
                  r"C:\Users\Ade\AppData", r"C:\Users\Ade\AppData\Local",
                  r"C:\Users\Ade\Documents", r"C:\ProgramData", r"C:\ProgramData\Microsoft\X",
                  r"C:\pagefile.sys", r"C:\hiberfil.sys", r"C:\Recovery", r"C:\Boot\x"]:
            self.assertEqual(self.level(p), core.BLOCK, p)

    def test_warns_app_data(self):
        for p in [r"C:\Users\Ade\AppData\Local\Docker", r"C:\ProgramData\Something",
                  r"C:\Users\Ade\AppData\Roaming\Code\Cache"]:
            self.assertEqual(self.level(p), core.WARN, p)

    def test_allows_user_stuff(self):
        for p in [r"C:\Users\Ade\Downloads\big.iso", r"C:\Users\Ade\Documents\old",
                  r"D:\Games\Old", r"C:\dev\proj\node_modules", r"C:\Windows.old",
                  r"C:\Users\Ade\Videos\x.mp4"]:
            self.assertEqual(self.level(p), core.OK, p)

    def test_windows_old_not_confused_with_windows(self):
        self.assertEqual(self.level(r"C:\WindowsApps2"), core.OK)


class ParseTests(unittest.TestCase):
    def test_shadow_storage(self):
        text = """vssadmin 1.1 - Volume Shadow Copy Service administrative command-line tool
(C) Copyright 2001-2013 Microsoft Corp.

Shadow Copy Storage association
   For volume: (C:)\\\\?\\Volume{abc}\\
   Shadow Copy Storage volume: (C:)\\\\?\\Volume{abc}\\
   Used Shadow Copy Storage space: 24.5 GB (5%)
   Allocated Shadow Copy Storage space: 25.1 GB (5%)
   Maximum Shadow Copy Storage space: 47.6 GB (10%)

Shadow Copy Storage association
   For volume: (D:)\\\\?\\Volume{def}\\
   Used Shadow Copy Storage space: 512 MB (1%)
"""
        res = core.parse_shadow_storage(text)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["volume"], "C:")
        self.assertEqual(res[0]["used"], int(24.5 * 1024 ** 3))
        self.assertEqual(res[0]["maximum"], int(47.6 * 1024 ** 3))
        self.assertEqual(res[1]["used"], 512 * 1024 ** 2)

    def test_human_size(self):
        self.assertEqual(core.human_size(0), "0 B")
        self.assertEqual(core.human_size(1536), "1.5 KB")
        self.assertEqual(core.human_size(128 * 1024 ** 3), "128.0 GB")

    def test_culprit_paths_expand(self):
        items = core.culprit_definitions(WIN_ENV)
        temp = [c for c in items if c.key == "temp"][0]
        self.assertEqual(temp.paths, [r"C:\Users\Ade\AppData\Local\Temp"])
        hib = [c for c in items if c.key == "hiberfil"][0]
        self.assertEqual(hib.paths, [r"C:\hiberfil.sys"])
        self.assertTrue(all("%" not in p for c in items for p in c.paths))

    def test_measure_culprits_runs(self):
        seen = []
        items = core.measure_culprits(on_item=seen.append)
        self.assertEqual(len(seen), len(items))


class AdviceTests(unittest.TestCase):
    def adv(self, p, is_dir=True, sib=None):
        return core.advise(p, is_dir, sib, env=WIN_ENV, windows=True)

    def test_levels(self):
        cases = [
            (r"C:\dev\app\node_modules", True, None, core.SAFE),
            (r"C:\dev\app\vendor", True, ["composer.json", "app"], core.SAFE),
            (r"C:\stuff\vendor", True, ["readme.txt"], core.CAUTION),
            (r"C:\dev\phx\deps", True, ["mix.exs"], core.SAFE),
            (r"C:\dev\phx\_build", True, ["mix.exs"], core.SAFE),
            (r"C:\dev\api\bin", True, ["Api.csproj"], core.SAFE),
            (r"C:\dev\app\.git", True, None, core.DONT),
            (r"C:\Users\Ade\AppData\Local\Temp", True, None, core.SAFE),
            (r"C:\Users\Ade\AppData\Local\Temp\x.dat", False, None, core.SAFE),
            (r"C:\Windows", True, None, core.DONT),
            (r"C:\Program Files\App", True, None, core.DONT),
            (r"C:\pagefile.sys", False, None, core.DONT),
            (r"C:\Users\Ade\AppData\Local\Slack", True, None, core.CAUTION),
            (r"C:\Users\Ade\OneDrive\Photos", True, None, core.CAUTION),
            (r"C:\Users\Ade\Downloads\ubuntu.iso", False, None, core.CAUTION),
            (r"C:\Users\Ade\AppData\Local\Docker\wsl\disk\docker_data.vhdx", False, None, core.CAUTION),
            (r"C:\Users\Ade\AppData\Local\Google\Chrome\User Data\Default\Cache", True, None, core.SAFE),
            (r"D:\RandomStuff", True, None, core.UNKNOWN),
            (r"D:\RandomStuff\thing.xyz", False, None, core.UNKNOWN),
        ]
        for p, d, sib, want in cases:
            a = self.adv(p, d, sib)
            self.assertEqual(a.level, want, f"{p}: {a}")
            self.assertTrue(a.happens and a.what, p)

    def test_unknown_says_check(self):
        self.assertIn("check", self.adv(r"D:\RandomStuff").happens.lower())

    def test_every_culprit_has_advice(self):
        for c in core.culprit_definitions(WIN_ENV):
            self.assertIn(c.key, core.CULPRIT_ADVICE, c.key)

    def test_copy_text(self):
        a = self.adv(r"C:\dev\app\node_modules")
        t = core.describe_for_copy(r"C:\dev\app\node_modules", 2 * 1024 ** 3, a)
        self.assertIn("2.0 GB", t)
        self.assertIn("Safe to delete?", t)
        self.assertIn("npm install", t)

    def test_sibling_check_on_disk(self):
        tmp = tempfile.mkdtemp()
        make_file(os.path.join(tmp, "proj", "composer.json"), 2)
        os.makedirs(os.path.join(tmp, "proj", "vendor"))
        a = core.advise(os.path.join(tmp, "proj", "vendor"), True)
        self.assertEqual(a.level, core.SAFE)
        core.delete_permanently(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
