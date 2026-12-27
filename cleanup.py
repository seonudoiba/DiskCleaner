"""
Smart Clean, big/old file and duplicate finders, and system fixes.

Everything that deletes on its own here (Smart Clean) works only on a fixed,
vetted list of junk locations: temp folders, caches, crash dumps. It never
follows links, skips files that are in use, and leaves OneDrive online-only
files alone.
"""
from __future__ import annotations

import base64
import ctypes
import fnmatch
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Optional

import diskcleaner_core as core
from diskcleaner_core import IS_WINDOWS, long_path

DAY = 86400.0
CREATE_NO_WINDOW = 0x08000000


def _env(name, default=""):
    return os.environ.get(name) or default


def _expand(p: str) -> str:
    return os.path.expandvars(p)


# --------------------------------------------------------------------------
# Smart Clean
# --------------------------------------------------------------------------
@dataclass
class CleanCategory:
    key: str
    title: str
    explain: str
    group: str                      # system | browser | apps | dev
    roots: list = field(default_factory=list)   # folders (contents cleaned) or files
    patterns: tuple = ()            # only files whose name matches (fnmatch, lower case)
    recursive: bool = True
    min_age_days: float = 0         # keep files changed more recently than this
    default: bool = True            # ticked by default
    admin: bool = False             # needs admin to clean
    special: str = ""               # recycle | delivery | devdeps
    note: str = ""
    # filled in by measure()
    size: int = 0
    count: int = 0
    found: list = field(default_factory=list)   # roots that exist / items
    status: str = ""

    def to_dict(self):
        return {"key": self.key, "title": self.title, "explain": self.explain,
                "group": self.group, "default": self.default, "admin": self.admin,
                "note": self.note, "size": self.size, "count": self.count,
                "found": self.found[:50], "status": self.status}


def _chromium_caches(user_data: str) -> list:
    out = []
    if not os.path.isdir(user_data):
        return out
    profiles = ["Default", "Guest Profile", "System Profile"]
    try:
        profiles += [d for d in os.listdir(user_data) if d.startswith("Profile ")]
    except OSError:
        pass
    for prof in profiles:
        base = os.path.join(user_data, prof)
        if not os.path.isdir(base):
            continue
        for sub in ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
                    "DawnWebGPUCache", os.path.join("Service Worker", "ScriptCache")):
            out.append(os.path.join(base, sub))
    for sub in ("ShaderCache", "GrShaderCache", "GraphiteDawnCache"):
        out.append(os.path.join(user_data, sub))
    return out


def _electron_caches(app_dir: str) -> list:
    return [os.path.join(app_dir, s) for s in ("Cache", "Code Cache", "GPUCache", "DawnCache")]


def clean_categories() -> list:
    """The Smart Clean list for this PC (only things that exist are measured)."""
    if not IS_WINDOWS:
        tmp = tempfile.gettempdir()
        return [CleanCategory("temp", "Temporary files", "Temporary files apps leave behind.",
                              "system", [tmp], min_age_days=1)]
    L = _env("LOCALAPPDATA")
    A = _env("APPDATA")
    U = _env("USERPROFILE")
    W = _env("SystemRoot", r"C:\Windows")
    PD = _env("ProgramData", r"C:\ProgramData")
    cats = [
        CleanCategory("temp", "Temporary files",
                      "Files apps and installers leave in your temp folder. Files changed in the "
                      "last 24 hours and files in use are kept.",
                      "system", [_env("TEMP") or os.path.join(L, "Temp")], min_age_days=1),
        CleanCategory("wintemp", "Windows temporary files",
                      "Temporary files Windows and services leave behind.",
                      "system", [os.path.join(W, "Temp")], min_age_days=1, admin=True),
        CleanCategory("wu", "Windows Update downloads",
                      "Update files Windows already installed. Windows downloads them again if "
                      "it ever needs them.",
                      "system", [os.path.join(W, "SoftwareDistribution", "Download")],
                      min_age_days=1, admin=True),
        CleanCategory("delivery", "Delivery Optimization files",
                      "Update files Windows keeps to share with other PCs.",
                      "system", [os.path.join(W, r"ServiceProfiles\NetworkService\AppData\Local"
                                                 r"\Microsoft\Windows\DeliveryOptimization\Cache"),
                                 os.path.join(W, r"SoftwareDistribution\DeliveryOptimization")],
                      admin=True, special="delivery"),
        CleanCategory("dumps", "Crash dumps and error reports",
                      "Memory dumps and reports saved when apps or Windows crashed. Only useful "
                      "for troubleshooting an old crash.",
                      "system", [os.path.join(L, "CrashDumps"),
                                 os.path.join(PD, r"Microsoft\Windows\WER\ReportArchive"),
                                 os.path.join(PD, r"Microsoft\Windows\WER\ReportQueue"),
                                 os.path.join(L, r"Microsoft\Windows\WER\ReportArchive"),
                                 os.path.join(L, r"Microsoft\Windows\WER\ReportQueue"),
                                 os.path.join(W, "Minidump"), os.path.join(W, "LiveKernelReports"),
                                 os.path.join(W, "MEMORY.DMP")],
                      note="Some of these need admin."),
        CleanCategory("thumbs", "Thumbnail cache",
                      "Picture and video previews Explorer saved. Windows makes them again as you "
                      "browse folders.",
                      "system", [os.path.join(L, r"Microsoft\Windows\Explorer")],
                      patterns=("thumbcache_*.db",), recursive=False),
        CleanCategory("shaders", "Graphics shader caches",
                      "DirectX and graphics driver caches. Games may stutter briefly the first "
                      "time while they are rebuilt.",
                      "system", [os.path.join(L, "D3DSCache"), os.path.join(L, r"NVIDIA\DXCache"),
                                 os.path.join(L, r"NVIDIA\GLCache"), os.path.join(L, r"AMD\DxCache"),
                                 os.path.join(L, r"AMD\DxcCache"), os.path.join(L, r"AMD\GLCache"),
                                 os.path.join(L, r"Intel\ShaderCache")]),
        CleanCategory("recycle", "Recycle Bin",
                      "Things you already deleted. They are gone for good once it is emptied.",
                      "system", [], default=False, special="recycle"),
    ]
    browsers = [
        ("chrome", "Google Chrome", os.path.join(L, r"Google\Chrome\User Data")),
        ("edge", "Microsoft Edge", os.path.join(L, r"Microsoft\Edge\User Data")),
        ("brave", "Brave", os.path.join(L, r"BraveSoftware\Brave-Browser\User Data")),
        ("vivaldi", "Vivaldi", os.path.join(L, r"Vivaldi\User Data")),
    ]
    for key, name, ud in browsers:
        if os.path.isdir(ud):
            cats.append(CleanCategory(
                f"br_{key}", f"{name} cache",
                "Saved copies of web pages and images. Your history, passwords, cookies and "
                "sign-ins are not touched. Pages load a bit slower once.",
                "browser", _chromium_caches(ud), note=f"Close {name} to clean all of it."))
    ff = os.path.join(L, r"Mozilla\Firefox\Profiles")
    if os.path.isdir(ff):
        roots = [os.path.join(ff, d, "cache2") for d in _listdir(ff)]
        roots += [os.path.join(ff, d, "startupCache") for d in _listdir(ff)]
        cats.append(CleanCategory(
            "br_firefox", "Firefox cache",
            "Saved copies of web pages and images. Your history, passwords and sign-ins are "
            "not touched.", "browser", roots, note="Close Firefox to clean all of it."))
    opera = os.path.join(L, r"Opera Software\Opera Stable")
    if os.path.isdir(opera):
        cats.append(CleanCategory(
            "br_opera", "Opera cache", "Saved copies of web pages and images.", "browser",
            _electron_caches(opera) + _electron_caches(os.path.join(opera, "Default")),
            note="Close Opera to clean all of it."))
    apps = []
    for folder in ("discord", "Slack", "Code", "Microsoft Teams", "Notion", "Figma", "Postman",
                   "obsidian", "WhatsApp", "Zoom", "Spotify"):
        d = os.path.join(A, folder)
        if os.path.isdir(d):
            apps += _electron_caches(d)
    code = os.path.join(A, "Code")
    if os.path.isdir(code):
        apps += [os.path.join(code, "CachedData"), os.path.join(code, "CachedExtensionVSIXs"),
                 os.path.join(code, "logs")]
    if apps:
        cats.append(CleanCategory(
            "appcache", "App caches",
            "Caches of apps like Discord, Slack, VS Code and Teams. Your messages, files and "
            "settings are not touched.", "apps", apps, note="Close those apps to clean all of it."))
    dev = [os.path.join(L, "npm-cache"), os.path.join(A, "npm-cache"),
           os.path.join(L, r"Yarn\Cache"), os.path.join(L, r"pip\Cache"),
           os.path.join(L, r"NuGet\v3-cache"), os.path.join(L, r"NuGet\plugins-cache"),
           os.path.join(L, r"Composer"), os.path.join(L, "go-build"),
           os.path.join(U, r".cargo\registry\cache"), os.path.join(L, r"Temp\chocolatey"),
           os.path.join(L, r"uv\cache"), os.path.join(L, r"pypoetry\Cache")]
    cats.append(CleanCategory(
        "devcache", "Developer package caches",
        "Downloaded packages kept by npm, Yarn, pip, NuGet, Composer, Go and Cargo. They "
        "download again the next time a project needs them.",
        "dev", dev, default=False, note="Re-downloading uses internet data."))
    cats.append(CleanCategory(
        "devdeps", "Unused project dependencies",
        "node_modules, vendor, build and cache folders in projects you haven't touched for "
        "3 months or more. Each comes back with npm install, composer install and similar.",
        "dev", [], default=False, special="devdeps",
        note="Found by the last Disk Map scan."))
    return cats


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def _dedupe_roots(cats):
    """A folder is only cleaned once even if two categories list it."""
    seen = set()
    for c in cats:
        roots = []
        for r in c.roots:
            k = core.norm(r)
            if k in seen:
                continue
            seen.add(k)
            roots.append(r)
        c.roots = roots


def walk_files(root: str, patterns=(), recursive=True, cancel=None, dirs_out=None):
    """Yield (path, size, mtime) for files under root, or root itself if it is a file.

    Never descends into links or junctions, and skips cloud-only files.
    """
    lp = long_path(root)
    try:
        st = os.stat(lp)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        if not patterns or any(fnmatch.fnmatch(os.path.basename(root).lower(), p) for p in patterns):
            yield root, st.st_size, st.st_mtime
        return
    stack = [root]
    while stack:
        if cancel is not None and cancel.is_set():
            return
        d = stack.pop()
        try:
            with os.scandir(long_path(d)) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            try:
                s = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if core.is_link_like(e, s):
                continue
            full = os.path.join(d, e.name)
            if stat.S_ISDIR(s.st_mode):
                if recursive:
                    stack.append(full)
                    if dirs_out is not None:
                        dirs_out.append((full, s.st_mtime))
                continue
            if getattr(s, "st_file_attributes", 0) & core.CLOUD_ONLY_MASK:
                continue
            if patterns and not any(fnmatch.fnmatch(e.name.lower(), p) for p in patterns):
                continue
            yield full, s.st_size, s.st_mtime


def _delete_file(path: str) -> bool:
    lp = long_path(path)
    try:
        os.remove(lp)
        return True
    except PermissionError:
        try:
            os.chmod(lp, stat.S_IWRITE | stat.S_IREAD)
            os.remove(lp)
            return True
        except OSError:
            return False
    except OSError:
        return False


def _cutoff(c: CleanCategory):
    return time.time() - c.min_age_days * DAY if c.min_age_days else None


def measure_category(c: CleanCategory, cancel=None, scan_root=None):
    c.size, c.count, c.found = 0, 0, []
    if c.special == "recycle":
        r = core.recycle_bin_size()
        if r:
            c.size, c.count = r
        return c
    if c.special == "devdeps":
        for n in unused_dev_folders(scan_root):
            c.size += n.size
            c.count += 1
            c.found.append(n.path)
        if scan_root is None:
            c.status = "Scan a drive in Disk Map to find these."
        return c
    cutoff = _cutoff(c)
    for r in c.roots:
        if not os.path.lexists(long_path(r)):
            continue
        c.found.append(r)
        for _p, size, mtime in walk_files(r, c.patterns, c.recursive, cancel):
            if cutoff and mtime > cutoff:
                continue
            c.size += size
            c.count += 1
    if c.admin and not core.is_admin() and c.size == 0 and c.found:
        c.status = "Needs admin to measure."
    return c


def clean_category(c: CleanCategory, cancel=None, scan_root=None,
                   progress: Optional[Callable[[str], None]] = None) -> dict:
    """Clean one category. Returns {"freed", "deleted", "skipped"}."""
    freed = deleted = skipped = 0
    if c.special == "recycle":
        before = core.recycle_bin_size() or (0, 0)
        if IS_WINDOWS:
            # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND: the app asked already
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 7)
        after = core.recycle_bin_size() or (0, 0)
        return {"freed": max(0, before[0] - after[0]), "deleted": max(0, before[1] - after[1]),
                "skipped": after[1]}
    if c.special == "delivery" and IS_WINDOWS and core.is_admin():
        before = sum(core.path_size(r) for r in c.roots)
        _run_ps("Delete-DeliveryOptimizationCache -Force -ErrorAction SilentlyContinue")
        after = sum(core.path_size(r) for r in c.roots)
        if before - after > 0 or before == 0:
            return {"freed": max(0, before - after), "deleted": 0, "skipped": 0}
        # cmdlet missing or did nothing: fall through to deleting the files
    if c.special == "devdeps":
        for n in unused_dev_folders(scan_root):
            if cancel is not None and cancel.is_set():
                break
            if progress:
                progress(n.path)
            r = core.delete_permanently(n.path, n.size)
            if r.ok:
                freed += n.size
                deleted += 1
                core.detach(n)
            else:
                skipped += 1
        return {"freed": freed, "deleted": deleted, "skipped": skipped}

    cutoff = _cutoff(c)
    for r in c.roots:
        if cancel is not None and cancel.is_set():
            break
        dirs = []
        for path, size, mtime in list(walk_files(r, c.patterns, c.recursive, cancel, dirs)):
            if cancel is not None and cancel.is_set():
                break
            if cutoff and mtime > cutoff:
                continue
            if _delete_file(path):
                freed += size
                deleted += 1
            else:
                skipped += 1
        if progress:
            progress(r)
        # remove folders left empty (deepest first), never the root itself
        for d, mtime in sorted(dirs, key=lambda x: -len(x[0])):
            if cutoff and mtime > cutoff:
                continue
            try:
                os.rmdir(long_path(d))
            except OSError:
                pass
    return {"freed": freed, "deleted": deleted, "skipped": skipped}


DEP_FOLDERS = {"node_modules", "vendor", ".next", ".nuxt", ".angular", ".parcel-cache",
               ".turbo", "bower_components", "_build", "deps", "target", ".gradle",
               "__pycache__", ".pytest_cache", ".mypy_cache"}
UNUSED_DAYS = 90


def dev_folders(root: Optional[core.Node], min_size=1024 * 1024) -> list:
    """Dependency / build folders the app rates Safe, largest first."""
    if root is None:
        return []
    out = []
    for n in core.find_named_folders(root, DEP_FOLDERS):
        if n.size < min_size or n.is_link:
            continue
        if core.advise(n.path, True).level != core.SAFE:
            continue
        out.append(n)
    return out


def project_last_used(n: core.Node) -> float:
    """Best guess of when the project a dependency folder belongs to was last worked on."""
    t = n.mtime
    p = n.parent
    if p is not None:
        t = max(t, p.mtime)
        for c in p.children:
            if c is not n and c.name.lower() not in DEP_FOLDERS and not c.name.startswith("."):
                t = max(t, c.mtime)
    return t


def unused_dev_folders(root, days=UNUSED_DAYS) -> list:
    cutoff = time.time() - days * DAY
    return [n for n in dev_folders(root) if project_last_used(n) < cutoff]


def measure_all(cats, cancel=None, scan_root=None, on_item=None):
    _dedupe_roots(cats)

    def one(c):
        try:
            measure_category(c, cancel, scan_root)
        except Exception as e:  # noqa: BLE001
            c.status = f"Could not measure: {e}"
        if on_item:
            on_item(c)
        return c
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, cats))


# --------------------------------------------------------------------------
# Big and old files
# --------------------------------------------------------------------------
FILE_TYPES = {
    "video": (".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm", ".m4v", ".flv", ".mts", ".m2ts"),
    "audio": (".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma"),
    "image": (".jpg", ".jpeg", ".png", ".gif", ".heic", ".raw", ".cr2", ".nef", ".arw",
              ".tif", ".tiff", ".psd", ".bmp", ".webp"),
    "archive": (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"),
    "installer": (".exe", ".msi", ".msix", ".msixbundle", ".appx", ".dmg", ".pkg", ".apk"),
    "diskimage": (".iso", ".img", ".vhd", ".vhdx", ".vmdk", ".vdi", ".qcow2", ".wim", ".esd"),
    "document": (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".txt",
                 ".csv", ".epub"),
    "data": (".db", ".sqlite", ".sql", ".bak", ".mdf", ".ldf", ".log", ".dmp", ".pst", ".ost"),
}
_EXT_TYPE = {e: t for t, exts in FILE_TYPES.items() for e in exts}


def file_type(name: str) -> str:
    return _EXT_TYPE.get(os.path.splitext(name)[1].lower(), "other")


def query_files(big_files, min_size=100 * 1024 ** 2, older_than_days=0, types=None,
                text="", limit=1000, include_system=False) -> list:
    """Filter the scan's big files. Returns BigFile list, largest first."""
    cutoff = time.time() - older_than_days * DAY if older_than_days else None
    text = text.lower().strip()
    types = set(types or [])
    out = []
    for f in big_files:
        if f.size < min_size:
            continue
        if cutoff and f.mtime > cutoff:
            continue
        if types and file_type(f.name) not in types:
            continue
        if text and text not in f.path.lower():
            continue
        if not include_system and core.protection(f.path)[0] == core.BLOCK:
            continue
        out.append(f)
    out.sort(key=lambda f: f.size, reverse=True)
    return out[:limit]


# --------------------------------------------------------------------------
# Duplicates
# --------------------------------------------------------------------------
def _hash(path: str, size: int, partial: bool, cancel=None) -> Optional[str]:
    h = hashlib.blake2b(digest_size=20)
    try:
        with open(long_path(path), "rb") as f:
            if partial:
                h.update(f.read(64 * 1024))
                if size > 128 * 1024:
                    f.seek(-64 * 1024, os.SEEK_END)
                    h.update(f.read(64 * 1024))
            else:
                while True:
                    if cancel is not None and cancel.is_set():
                        return None
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


# Duplicates are only offered for people's own content. App binaries, package
# stores and build output often hold identical files on purpose, and deleting
# one of those copies breaks the app or project.
DUP_TYPES = {"video", "audio", "image", "archive", "installer", "diskimage", "document"}
_DUP_SKIP_DIRS = {"node_modules", "vendor", "bower_components", "site-packages", "dist-packages",
                  "build", "dist", "out", "bin", "obj", "target", "intermediates", "_build", "deps",
                  "packages", "program files", "program files (x86)", "windows", "appdata",
                  "programdata", "$recycle.bin"}


def is_user_content(path: str) -> bool:
    """True for a file that is likely the person's own (a video, photo, archive...)."""
    if file_type(os.path.basename(path)) not in DUP_TYPES:
        return False
    parts = os.path.normcase(os.path.normpath(path)).split(os.sep)[1:-1]
    for part in parts:
        if part.startswith(".") or part in _DUP_SKIP_DIRS:
            return False
    return True


def find_duplicates(big_files, min_size=1024 * 1024, cancel=None,
                    progress: Optional[Callable[[int, int], None]] = None,
                    only_user_files=True) -> list:
    """Groups of identical files: [[BigFile, ...], ...], most wasted space first.

    Only looks at your own files: videos, photos, music, documents, archives,
    installers and disk images outside Windows, program, app-data, dot-folders
    and project build folders. Hard links to the same file count as one file.
    """
    by_size = defaultdict(list)
    for f in big_files:
        if f.size >= min_size and (not only_user_files or (
                core.protection(f.path)[0] == core.OK and is_user_content(f.path))):
            by_size[f.size].append(f)
    groups = [g for g in by_size.values() if len(g) > 1]

    # drop hard links (same file reached by two names)
    cleaned = []
    for g in groups:
        seen = {}
        for f in g:
            try:
                st = os.stat(long_path(f.path))
                key = (st.st_dev, st.st_ino) if st.st_ino else f.path
            except OSError:
                continue
            seen.setdefault(key, f)
        if len(seen) > 1:
            cleaned.append(list(seen.values()))

    total = sum(len(g) for g in cleaned)
    done = 0
    result = []
    for g in sorted(cleaned, key=lambda g: -g[0].size):
        if cancel is not None and cancel.is_set():
            break
        size = g[0].size
        part = defaultdict(list)
        for f in g:
            k = _hash(f.path, size, True)
            done += 1
            if k:
                part[k].append(f)
            if progress:
                progress(done, total)
        for cand in part.values():
            if len(cand) < 2:
                continue
            if size <= 128 * 1024:
                result.append(cand)
                continue
            full = defaultdict(list)
            for f in cand:
                k = _hash(f.path, size, False, cancel)
                if k:
                    full[k].append(f)
            result.extend(v for v in full.values() if len(v) > 1)
    result.sort(key=lambda g: -(g[0].size * (len(g) - 1)))
    return result


# --------------------------------------------------------------------------
# Running commands (optionally elevated)
# --------------------------------------------------------------------------
def _decode(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    for enc in ("utf-8", "mbcs", "cp437"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", "replace")


def _ps_args(script: str) -> list:
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", enc]


def _run_ps(script: str, timeout=None):
    """Run PowerShell in this process's rights. Returns (exit code, output)."""
    try:
        out = subprocess.run(_ps_args(script), capture_output=True, timeout=timeout,
                             creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
        return out.returncode, _decode((out.stdout or b"") + (out.stderr or b""))
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def run_powershell(script: str, admin: bool, timeout=None):
    """Run a PowerShell script, asking Windows for admin rights (UAC) if needed.

    Returns (ok, output). If the user says No to UAC, output says so.
    """
    if not admin or core.is_admin() or not IS_WINDOWS:
        rc, out = _run_ps(script, timeout)
        return rc == 0, out
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong),
                    ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    fd, out_path = tempfile.mkstemp(prefix="diskcleaner_", suffix=".txt")
    os.close(fd)
    safe_out = out_path.replace("'", "''")
    wrapped = ("$ErrorActionPreference = 'Continue'\n"
               "$global:LASTEXITCODE = 0\n"
               f"& {{\n{script}\n}} *>&1 | Out-File -LiteralPath '{safe_out}' -Encoding utf8 -Width 400\n"
               "exit $LASTEXITCODE\n")
    args = _ps_args(wrapped)
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:])
    info.nShow = 0  # SW_HIDE
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        _silent_remove(out_path)
        if ctypes.GetLastError() == 1223:
            return False, "Cancelled: Windows asked for admin rights and the answer was No."
        return False, "Windows could not start the command with admin rights."
    k32 = ctypes.windll.kernel32
    k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    k32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    k32.CloseHandle(info.hProcess)
    try:
        with open(out_path, "rb") as f:
            output = _decode(f.read())
    except OSError:
        output = ""
    _silent_remove(out_path)
    return code.value == 0, output


def _silent_remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


# --------------------------------------------------------------------------
# System fixes
# --------------------------------------------------------------------------
@dataclass
class FixAction:
    key: str
    label: str
    script: str                 # PowerShell
    admin: bool = True
    confirm: str = ""           # shown before running
    danger: bool = False
    long: bool = False          # takes minutes
    primary: bool = False

    def to_dict(self):
        return {"key": self.key, "label": self.label, "admin": self.admin,
                "confirm": self.confirm, "danger": self.danger, "long": self.long,
                "primary": self.primary}


@dataclass
class Fix:
    key: str
    title: str
    explain: str
    size: Optional[int] = None
    size_label: str = ""
    state: str = ""
    actions: list = field(default_factory=list)
    level: str = core.SAFE

    def to_dict(self):
        return {"key": self.key, "title": self.title, "explain": self.explain,
                "size": self.size, "sizeLabel": self.size_label, "state": self.state,
                "level": self.level, "actions": [a.to_dict() for a in self.actions]}


SAGE_ID = 4242
VOLUME_CACHES = r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\VolumeCaches"


def _cleanmgr_script(handlers, drive) -> str:
    names = ", ".join("'" + h.replace("'", "''") + "'" for h in handlers)
    return (f"$root = '{VOLUME_CACHES}'\n"
            f"Get-ChildItem $root | ForEach-Object {{ Remove-ItemProperty -LiteralPath $_.PSPath "
            f"-Name StateFlags{SAGE_ID} -ErrorAction SilentlyContinue }}\n"
            f"$set = 0\n"
            f"foreach ($h in @({names})) {{\n"
            f"  $k = Join-Path $root $h\n"
            f"  if (Test-Path -LiteralPath $k) {{ New-ItemProperty -LiteralPath $k -Name StateFlags{SAGE_ID} "
            f"-Value 2 -PropertyType DWord -Force | Out-Null; $set++ }}\n"
            f"}}\n"
            f"if ($set -eq 0) {{ 'Nothing to clean on this PC.'; exit 0 }}\n"
            f"$before = (Get-PSDrive '{drive[0]}').Free\n"
            f"Start-Process cleanmgr.exe -ArgumentList '/sagerun:{SAGE_ID}' -Wait\n"
            f"$after = (Get-PSDrive '{drive[0]}').Free\n"
            f"'Disk Cleanup finished. Free space changed by {{0:N1}} GB.' -f (($after - $before) / 1GB)\n")


def _file_size_in_root(drive_root: str, name: str) -> Optional[int]:
    try:
        with os.scandir(drive_root) as it:
            for e in it:
                if e.name.lower() == name.lower():
                    return e.stat(follow_symlinks=False).st_size
    except OSError:
        pass
    return None


def system_fixes() -> list:
    """Cards for the System space page. Measures what it can quickly."""
    if not IS_WINDOWS:
        return []
    sd = _env("SystemDrive", "C:")
    root = sd + "\\"
    fixes = []

    hib = _file_size_in_root(root, "hiberfil.sys")
    f = Fix("hibernate", "Hibernation file",
            "Windows saves your memory to hiberfil.sys for Hibernate and Fast Startup. It is often "
            "40% of your RAM. Shrinking it keeps Fast Startup; turning it off frees all of it but "
            "you lose Hibernate and Fast Startup (the PC boots a little slower).",
            size=hib, level=core.CAUTION)
    if hib:
        f.state = "On"
        f.actions = [
            FixAction("reduce", "Shrink it (keep Fast Startup)", "powercfg /h /type reduced",
                      confirm="Shrink the hibernation file? Hibernate stops working but Fast "
                              "Startup keeps working. You can undo it later from this page."),
            FixAction("off", "Turn off hibernation", "powercfg /h off", primary=True,
                      confirm="Turn off hibernation? This frees the whole file. You lose Hibernate "
                              "and Fast Startup. You can turn it back on from this page."),
        ]
    else:
        f.state = "Off"
        f.size_label = "Off"
        f.actions = [FixAction("on", "Turn hibernation back on", "powercfg /h on")]
    fixes.append(f)

    shadow = core.shadow_copy_usage()
    f = Fix("restore", "System Restore points",
            "Snapshots Windows takes before updates so you can roll back. Windows can let them grow "
            "to 10% or more of the drive. Limiting the space keeps the newest points; your own "
            "files are never touched.", size=shadow, level=core.CAUTION)
    if shadow is None:
        f.size_label = "Needs admin" if not core.is_admin() else "Off"
    drive = sd
    f.actions = [
        FixAction("limit5", "Limit to 5% of the drive",
                  f"vssadmin resize shadowstorage /for={drive} /on={drive} /maxsize=5%",
                  primary=True,
                  confirm="Limit restore points to 5% of the drive? Windows deletes the oldest "
                          "points if they don't fit. The newest ones are kept."),
        FixAction("oldest", "Delete the oldest restore point",
                  f"vssadmin delete shadows /for={drive} /oldest /quiet",
                  confirm="Delete the oldest restore point? You can no longer roll back to it."),
        FixAction("open", "Open System Protection", "Start-Process SystemPropertiesProtection.exe",
                  admin=False),
    ]
    fixes.append(f)

    f = Fix("components", "Windows Update leftovers",
            "Old versions of Windows components and superseded updates. Cleaning them is the "
            "built-in, supported way to shrink the WinSxS folder. It can take 5-30 minutes.",
            size=None, size_label="Varies", level=core.SAFE)
    f.actions = [
        FixAction("update", "Run Windows Update Cleanup",
                  _cleanmgr_script(["Update Cleanup", "Windows Upgrade Log Files",
                                    "Delivery Optimization Files", "Device Driver Packages"], sd),
                  primary=True, long=True,
                  confirm="Run Windows Update Cleanup? Windows Disk Cleanup removes superseded "
                          "updates. You can't uninstall those old updates afterwards."),
        FixAction("dism", "Clean up component store (DISM)",
                  "Dism.exe /Online /Cleanup-Image /StartComponentCleanup", long=True,
                  confirm="Run DISM component cleanup? It can take up to 30 minutes. You can't "
                          "uninstall already-replaced updates afterwards."),
    ]
    fixes.append(f)

    old = [p for p in (root + "Windows.old", root + "$Windows.~BT", root + "$Windows.~WS")
           if os.path.isdir(p)]
    if old:
        size = sum(core.path_size(p) for p in old)
        f = Fix("winold", "Previous Windows installation",
                "Left after a Windows upgrade so you can go back. Once you are happy with this "
                "version you can remove it. Windows removes it on its own after about 10 days.",
                size=size or None, size_label="" if size else "Needs admin", level=core.CAUTION)
        f.actions = [FixAction(
            "remove", "Remove previous Windows",
            _cleanmgr_script(["Previous Installations", "Temporary Setup Files",
                              "Windows ESD installation files", "Setup Log Files"], sd),
            primary=True, long=True, danger=True,
            confirm="Remove the previous Windows installation? You can no longer go back to "
                    "the older version of Windows.")]
        fixes.append(f)

    vhdx = core._find_vhdx([os.path.join(_env("LOCALAPPDATA"), p) for p in ("Docker", "wsl", "Packages")]
                           + [os.path.join(_env("ProgramData"), "DockerDesktop")])
    vhdx = [(p, s) for p, s in vhdx if p.lower().endswith(".vhdx")]
    if vhdx:
        size = sum(s for _, s in vhdx)
        lines = ["wsl --shutdown", "Start-Sleep -Seconds 3"]
        for p, _ in vhdx:
            q = p.replace('"', "")
            lines += ["$t = New-TemporaryFile",
                      "@'", f'select vdisk file="{q}"', "attach vdisk readonly", "compact vdisk",
                      "detach vdisk", "'@ | Set-Content -LiteralPath $t -Encoding ascii",
                      f"'Compacting {q.replace(chr(39), chr(39) * 2)}'",
                      "diskpart /s $t", "Remove-Item -LiteralPath $t"]
        f = Fix("vhdx", "WSL and Docker virtual disks",
                "Linux distros and Docker Desktop keep everything in .vhdx files that grow but never "
                "shrink on their own. Compacting gives back the empty space inside them and keeps "
                "all your data.", size=size, level=core.CAUTION)
        f.actions = [FixAction(
            "compact", "Compact virtual disks", "\n".join(lines), primary=True, long=True,
            confirm="Compact the WSL / Docker disks? This shuts down WSL. Quit Docker Desktop "
                    "first. Your data is kept.")]
        if shutil.which("docker"):
            f.actions.append(FixAction(
                "prune", "Remove unused Docker images", "docker system prune -a -f", admin=False,
                danger=True,
                confirm="Remove all Docker images, stopped containers, networks and build cache "
                        "that aren't in use? Volumes (database data) are kept. Docker Desktop "
                        "must be running."))
        fixes.append(f)

    pf = sum(s for s in (_file_size_in_root(root, "pagefile.sys"),
                         _file_size_in_root(root, "swapfile.sys")) if s)
    f = Fix("pagefile", "Page file (virtual memory)",
            "Disk space Windows uses as extra memory. Don't delete it. You can set a smaller fixed "
            "size, but apps may crash if memory runs out.", size=pf or None, level=core.DONT)
    f.actions = [FixAction("open", "Open virtual memory settings",
                           "Start-Process SystemPropertiesPerformance.exe", admin=False)]
    fixes.append(f)

    f = Fix("storagesense", "Storage Sense",
            "Windows can clean temp files and the Recycle Bin automatically on a schedule.",
            size_label="Settings", level=core.SAFE)
    f.actions = [FixAction("open", "Open Storage Sense settings",
                           "Start-Process 'ms-settings:storagepolicies'", admin=False)]
    fixes.append(f)
    return fixes


def run_fix(fix_key: str, action_key: str):
    """Run one fix action. Returns (ok, output)."""
    for f in system_fixes_cached():
        if f.key == fix_key:
            for a in f.actions:
                if a.key == action_key:
                    return run_powershell(a.script, a.admin)
    return False, "That action is no longer available. Refresh the page."


_fix_cache = {"t": 0.0, "v": []}
_fix_lock = threading.Lock()


def system_fixes_cached(max_age=300):
    with _fix_lock:
        if time.time() - _fix_cache["t"] > max_age or not _fix_cache["v"]:
            _fix_cache["v"] = system_fixes()
            _fix_cache["t"] = time.time()
        return _fix_cache["v"]


def refresh_fixes():
    with _fix_lock:
        _fix_cache["v"] = system_fixes()
        _fix_cache["t"] = time.time()
        return _fix_cache["v"]
