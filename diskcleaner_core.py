"""
Core logic for Disk Cleaner: scanning, safety checks, deleting and
"where did my space go" checks.

This module has no GUI code so it can be unit-tested anywhere.
Windows-only features (Recycle Bin, shadow copies, admin checks) degrade
gracefully on other systems.
"""
from __future__ import annotations

import ctypes
import heapq
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

IS_WINDOWS = os.name == "nt"

# Windows file attribute bits (from os.stat().st_file_attributes)
FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_ONLY_MASK = (FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN
                   | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)

TOP_FILES_PER_DIR = 40  # largest files kept per folder for display
BIG_FILE_MIN = 1024 * 1024  # files this big are also kept in Scanner.big_files


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------
def human_size(n: float) -> str:
    """1536 -> '1.5 KB'. Uses 1024-based units, like Windows Explorer."""
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def norm(path: str) -> str:
    """Normalised, case-insensitive form of a path for comparisons."""
    p = os.path.normpath(os.path.abspath(path))
    return os.path.normcase(p).rstrip("\\/") or p


def long_path(path: str) -> str:
    """Add the \\\\?\\ prefix on Windows so paths over 260 chars work."""
    if not IS_WINDOWS:
        return path
    p = os.path.abspath(path)
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


# --------------------------------------------------------------------------
# Scan tree
# --------------------------------------------------------------------------
@dataclass
class Node:
    """A scanned folder."""
    path: str
    name: str
    parent: Optional["Node"] = None
    children: list = field(default_factory=list)   # sub-folders (Node)
    files_size: int = 0          # bytes in files directly in this folder
    files_count: int = 0         # number of files directly in this folder
    top_files: list = field(default_factory=list)  # heap of (size, name)
    size: int = 0                # total bytes including sub-folders
    file_total: int = 0          # total files including sub-folders
    dir_total: int = 0           # total sub-folders (recursive)
    cloud_bytes: int = 0         # OneDrive etc. "online-only" (not on disk)
    errors: int = 0              # folders we could not read (recursive)
    denied_self: bool = False    # this folder itself could not be listed
    is_link: bool = False        # junction / symlink, not followed
    mtime: float = 0.0           # last modified time of the folder itself

    def largest_files(self):
        return sorted(self.top_files, reverse=True)

    def other_files(self):
        """(count, bytes) of files not in top_files."""
        shown = sum(s for s, _ in self.top_files)
        return self.files_count - len(self.top_files), self.files_size - shown


@dataclass
class BigFile:
    """A large file found by the scan (for the big / old / duplicate finders)."""
    path: str
    name: str
    size: int
    mtime: float
    node: "Node"     # the folder it is in


@dataclass
class ScanStats:
    folders: int = 0
    files: int = 0
    bytes: int = 0
    errors: int = 0
    current: str = ""
    started: float = field(default_factory=time.time)


class Scanner:
    """Scans a folder tree using several threads.

    Usage:
        s = Scanner(r"C:\\")
        root = s.run()          # blocks; call s.cancel() from another thread
    """

    def __init__(self, root_path: str, workers: int = 8,
                 progress: Optional[Callable[[ScanStats], None]] = None):
        self.root_path = os.path.abspath(root_path)
        self.workers = max(1, workers)
        self.progress = progress
        self.stats = ScanStats()
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._last_progress = 0.0
        # every file of BIG_FILE_MIN or more: BigFile records
        self.big_files: list = []

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    # -- internal -----------------------------------------------------------
    def _tick(self, path: str, files: int, nbytes: int, err: int):
        with self._lock:
            st = self.stats
            st.folders += 1
            st.files += files
            st.bytes += nbytes
            st.errors += err
            st.current = path
            now = time.time()
            if self.progress and now - self._last_progress > 0.2:
                self._last_progress = now
                self.progress(st)

    def _list_dir(self, node: Node) -> list:
        """Read one folder: fill in files, return child Nodes to scan."""
        subdirs = []
        files = 0
        nbytes = 0
        err = 0
        heap = []
        bigs = []
        try:
            with os.scandir(long_path(node.path)) as it:
                for entry in it:
                    if self._cancel.is_set():
                        break
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        err += 1
                        continue
                    attrs = getattr(st, "st_file_attributes", 0)
                    is_dir = stat.S_ISDIR(st.st_mode)
                    is_link = is_link_like(entry, st)
                    child_path = os.path.join(node.path, entry.name)
                    if is_dir or (is_link and _entry_is_dir(entry)):
                        child = Node(child_path, entry.name, parent=node,
                                     is_link=is_link, mtime=st.st_mtime)
                        node.children.append(child)
                        if not is_link:
                            subdirs.append(child)
                        continue
                    if is_link:
                        continue  # symlinked file: don't count twice
                    size = st.st_size
                    if attrs & CLOUD_ONLY_MASK:
                        node.cloud_bytes += size
                        size = 0
                    files += 1
                    nbytes += size
                    if size >= BIG_FILE_MIN:
                        bigs.append(BigFile(child_path, entry.name, size, st.st_mtime, node))
                    item = (size, entry.name)
                    if len(heap) < TOP_FILES_PER_DIR:
                        heapq.heappush(heap, item)
                    elif size > heap[0][0]:
                        heapq.heapreplace(heap, item)
        except PermissionError:
            node.denied_self = True
            err += 1
        except OSError:
            node.denied_self = True
            err += 1
        node.files_count = files
        node.files_size = nbytes
        node.top_files = heap
        node.errors = err
        if bigs:
            with self._lock:
                self.big_files.extend(bigs)
        self._tick(node.path, files, nbytes, err)
        return subdirs

    def _scan_subtree(self, start: Node):
        stack = [start]
        while stack and not self._cancel.is_set():
            n = stack.pop()
            stack.extend(self._list_dir(n))

    def run(self) -> Node:
        name = self.root_path
        root = Node(self.root_path, name)
        try:
            root.mtime = os.stat(long_path(self.root_path)).st_mtime
        except OSError:
            pass
        top = self._list_dir(root)
        if top:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                list(pool.map(self._scan_subtree, top))
        compute_totals(root)
        if self.progress:
            self.progress(self.stats)
        return root


IO_REPARSE_TAG_NAME_SURROGATE = 0x20000000


def is_link_like(entry, st) -> bool:
    """True for symlinks and junctions (which point elsewhere and must not be
    counted twice). OneDrive files are reparse points too but are NOT links."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    tag = getattr(st, "st_reparse_tag", 0)
    if tag:
        return bool(tag & IO_REPARSE_TAG_NAME_SURROGATE)
    try:
        return _is_junction(entry.path) or os.path.islink(entry.path)
    except OSError:
        return True


def _entry_is_dir(entry) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def compute_totals(root: Node):
    """Fill size/file_total/dir_total/errors bottom-up (iterative)."""
    order = []
    stack = [root]
    while stack:
        n = stack.pop()
        order.append(n)
        stack.extend(n.children)
    for n in reversed(order):
        n.size = n.files_size
        n.file_total = n.files_count
        n.dir_total = 0
        errs = n.errors
        cloud = n.cloud_bytes
        for c in n.children:
            n.size += c.size
            n.file_total += c.file_total
            n.dir_total += 1 + c.dir_total
            errs += c.errors
            cloud += c.cloud_bytes
        n.errors = errs
        n.cloud_bytes = cloud
        n.children.sort(key=lambda c: c.size, reverse=True)


def iter_nodes(root: Node) -> Iterable[Node]:
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.children)


def detach(node: Node):
    """Remove a deleted folder from the tree and fix parent totals."""
    p = node.parent
    if p is None:
        return
    if node in p.children:
        p.children.remove(node)
    node.parent = None
    a = p
    while a is not None:
        a.size -= node.size
        a.file_total -= node.file_total
        a.dir_total -= 1 + node.dir_total
        a.cloud_bytes -= node.cloud_bytes
        a.errors -= node.errors
        a = a.parent


def remove_file(node: Node, name: str, size: int):
    """Remove a deleted file from the tree and fix parent totals."""
    node.top_files = [x for x in node.top_files if x[1] != name]
    heapq.heapify(node.top_files)
    node.files_count -= 1
    node.files_size -= size
    a = node
    while a is not None:
        a.size -= size
        a.file_total -= 1
        a = a.parent


def find_in_tree(root: Node, path: str):
    """Locate path in a scanned tree.

    Returns ("dir", Node), ("file", parent Node, name) or None.
    """
    target = norm(path)
    base = norm(root.path)
    if target == base:
        return ("dir", root)
    if not target.startswith(base.rstrip("\\/") + os.sep):
        return None
    parts = [p for p in target[len(base):].split(os.sep) if p]
    node = root
    for i, part in enumerate(parts):
        nxt = None
        for c in node.children:
            if os.path.normcase(c.name) == part:
                nxt = c
                break
        if nxt is None:
            if i == len(parts) - 1:
                return ("file", node, os.path.basename(os.path.normpath(path)))
            return None
        node = nxt
    return ("dir", node)


def drop_nested(targets):
    """Given [(path, ...)], drop items that sit inside another item in the list."""
    keyed = sorted(targets, key=lambda t: len(norm(t[0])))
    kept = []
    for t in keyed:
        p = norm(t[0])
        if any(p == norm(k[0]) or p.startswith(norm(k[0]).rstrip("\\/") + os.sep)
               for k in kept):
            continue
        kept.append(t)
    return kept


def find_named_folders(root: Node, names: Iterable[str]) -> list:
    """Find folders like node_modules; don't descend into a match."""
    wanted = {n.lower() for n in names}
    found = []
    stack = [root]
    while stack:
        n = stack.pop()
        if n is not root and n.name.lower() in wanted:
            found.append(n)
            continue
        stack.extend(n.children)
    found.sort(key=lambda n: n.size, reverse=True)
    return found


# --------------------------------------------------------------------------
# Safety: which paths must never be deleted
# --------------------------------------------------------------------------
BLOCK = "block"
WARN = "warn"
OK = "ok"


def _env(env, key, default=""):
    return (env if env is not None else os.environ).get(key, default)


def system_paths(env=None):
    """Return (blocked_trees, blocked_exact, warn_trees) as normalised paths.

    blocked_trees: the folder and everything inside it is protected.
    blocked_exact: only the folder itself is protected (you may clean inside).
    warn_trees: deleting inside works but shows an extra warning.
    """
    sysdrive = _env(env, "SystemDrive", "C:") or "C:"
    windir = _env(env, "SystemRoot") or _env(env, "windir") or sysdrive + "\\Windows"
    pf = _env(env, "ProgramFiles", sysdrive + "\\Program Files")
    pf86 = _env(env, "ProgramFiles(x86)", sysdrive + "\\Program Files (x86)")
    pdata = _env(env, "ProgramData", sysdrive + "\\ProgramData")
    users = os.path.join(sysdrive + "\\", "Users")
    profile = _env(env, "USERPROFILE")
    appdata = _env(env, "APPDATA")
    local = _env(env, "LOCALAPPDATA")

    blocked_trees = [windir, pf, pf86,
                     sysdrive + "\\System Volume Information",
                     sysdrive + "\\$Recycle.Bin", sysdrive + "\\Recovery",
                     sysdrive + "\\Boot", sysdrive + "\\EFI",
                     sysdrive + "\\Config.Msi", sysdrive + "\\Documents and Settings",
                     os.path.join(pdata, "Microsoft")]
    blocked_exact = [sysdrive + "\\", users, pdata,
                     os.path.join(users, "Public"), os.path.join(users, "Default")]
    if profile:
        blocked_exact += [profile, os.path.join(profile, "AppData"),
                          os.path.join(profile, "Documents"),
                          os.path.join(profile, "Desktop"),
                          os.path.join(profile, "Downloads"),
                          os.path.join(profile, "OneDrive")]
    if appdata:
        blocked_exact.append(appdata)
    if local:
        blocked_exact += [local, os.path.join(local, "Microsoft"),
                          os.path.join(local, "Packages")]
    warn_trees = [pdata]
    if appdata:
        warn_trees.append(appdata)
    if local:
        warn_trees.append(local)
    return ([norm_win(p) for p in blocked_trees if p],
            [norm_win(p) for p in blocked_exact if p],
            [norm_win(p) for p in warn_trees if p])


def norm_win(path: str) -> str:
    """Windows-style normalisation that also works when testing on Linux."""
    p = path.replace("/", "\\")
    while "\\\\" in p[1:]:
        p = p[0] + p[1:].replace("\\\\", "\\")
    p = p.rstrip("\\")
    if len(p) == 2 and p[1] == ":":
        p += "\\"
    return p.lower()


def _inside(path: str, tree: str) -> bool:
    if path == tree:
        return True
    t = tree if tree.endswith("\\") else tree + "\\"
    return path.startswith(t)


SYSTEM_FILES = {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "dumpstack.log.tmp"}


def protection(path: str, env=None, windows: Optional[bool] = None):
    """Decide whether a path may be deleted.

    Returns (level, reason) where level is BLOCK, WARN or OK.
    """
    windows = IS_WINDOWS if windows is None else windows
    if not windows:
        p = os.path.abspath(path)
        if p in ("/", os.path.expanduser("~")) or p.count(os.sep) <= 1:
            return BLOCK, "top-level system folder"
        return OK, ""
    p = norm_win(path)
    if len(p) <= 3 and p.endswith(":\\"):
        return BLOCK, "a whole drive"
    if p.rsplit("\\", 1)[-1] in SYSTEM_FILES:
        return BLOCK, "a Windows system file (use the command in 'Where did my space go?')"
    trees, exact, warns = system_paths(env)
    for t in trees:
        if _inside(p, t):
            return BLOCK, "a protected Windows folder"
    for e in exact:
        if p == e:
            return BLOCK, "a core Windows or user folder (you can delete things inside it)"
    # A Users\<name> profile folder itself
    users = norm_win((_env(env, "SystemDrive", "C:") or "C:") + "\\Users")
    if p.rsplit("\\", 1)[0] == users:
        return BLOCK, "a user profile folder"
    for w in warns:
        if _inside(p, w):
            return WARN, "inside program or app data; an app may need it"
    return OK, ""


# --------------------------------------------------------------------------
# Deleting
# --------------------------------------------------------------------------
@dataclass
class DeleteResult:
    ok: bool
    freed: int = 0
    errors: list = field(default_factory=list)
    message: str = ""


def delete_permanently(path: str, known_size: int = 0) -> DeleteResult:
    errors = []

    def onexc(func, p, exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p}: {e}")

    lp = long_path(path)
    try:
        if os.path.isdir(lp) and not os.path.islink(lp) and not _is_junction(lp):
            if sys.version_info >= (3, 12):
                shutil.rmtree(lp, onexc=onexc)
            else:
                shutil.rmtree(lp, onerror=lambda f, p, ei: onexc(f, p, ei[1]))
        elif _is_junction(lp) or os.path.islink(lp):
            # remove only the link, never what it points to
            try:
                os.rmdir(lp)
            except OSError:
                os.unlink(lp)
        else:
            try:
                os.remove(lp)
            except PermissionError:
                os.chmod(lp, stat.S_IWRITE | stat.S_IREAD)
                os.remove(lp)
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        errors.append(f"{path}: {e}")
    gone = not os.path.lexists(lp)
    if gone:
        return DeleteResult(True, known_size, errors, "Deleted.")
    return DeleteResult(False, 0, errors,
                        "Some items could not be deleted (in use or access denied).")


def _is_junction(path: str) -> bool:
    fn = getattr(os.path, "isjunction", None)
    if fn:
        try:
            return fn(path)
        except OSError:
            return False
    return False


def recycle(path: str, known_size: int = 0) -> DeleteResult:
    """Send a file or folder to the Recycle Bin (Windows) or trash."""
    if IS_WINDOWS:
        return _recycle_windows(path, known_size)
    try:
        from send2trash import send2trash  # optional on non-Windows
    except ImportError:
        return DeleteResult(False, 0, [], "Recycle Bin is only available on Windows "
                                          "(or install send2trash).")
    try:
        send2trash(path)
        return DeleteResult(True, known_size, [], "Moved to trash.")
    except Exception as e:  # noqa: BLE001
        return DeleteResult(False, 0, [str(e)], f"Could not move to trash: {e}")


def _recycle_windows(path: str, known_size: int) -> DeleteResult:
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1  # 32-bit shellapi.h packs this struct

    FO_DELETE = 3
    FOF_SILENT = 0x4
    FOF_NOCONFIRMATION = 0x10
    FOF_ALLOWUNDO = 0x40
    FOF_NOERRORUI = 0x400
    FOF_WANTNUKEWARNING = 0x4000  # ask before deleting permanently if too big for the bin
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0\0"
    op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_WANTNUKEWARNING | FOF_SILENT
                  | FOF_NOERRORUI)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc == 0 and not op.fAnyOperationsAborted and not os.path.lexists(path):
        return DeleteResult(True, known_size, [], "Moved to the Recycle Bin.")
    if op.fAnyOperationsAborted:
        return DeleteResult(False, 0, [], "Cancelled.")
    return DeleteResult(False, 0, [f"error code {rc}"],
                        "Windows could not recycle it (in use or access denied).")


def empty_folder_contents(path: str) -> DeleteResult:
    """Delete everything inside a folder (e.g. %TEMP%), skipping files in use."""
    freed = 0
    errors = []
    lp = long_path(path)
    try:
        entries = list(os.scandir(lp))
    except OSError as e:
        return DeleteResult(False, 0, [str(e)], f"Could not open folder: {e}")
    for entry in entries:
        full = os.path.join(path, entry.name)
        size = path_size(full)
        r = delete_permanently(full, size)
        if r.ok:
            freed += size
        else:
            # partial delete still frees space; measure what is left
            left = path_size(full)
            freed += max(0, size - left)
            errors.extend(r.errors[:3])
    return DeleteResult(True, freed, errors,
                        f"Freed {human_size(freed)}" +
                        (f"; {len(errors)} items were in use and were skipped" if errors else ""))


# --------------------------------------------------------------------------
# Measuring single paths
# --------------------------------------------------------------------------
def path_size(path: str, cancel: Optional[threading.Event] = None) -> int:
    """Size of a file or folder in bytes (0 if missing). Doesn't follow links."""
    lp = long_path(path)
    try:
        st = os.stat(lp, follow_symlinks=False)
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size
    total = 0
    stack = [lp]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    attrs = getattr(s, "st_file_attributes", 0)
                    if is_link_like(e, s):
                        continue
                    if stat.S_ISDIR(s.st_mode):
                        stack.append(e.path)
                    elif not attrs & CLOUD_ONLY_MASK:
                        total += s.st_size
        except OSError:
            continue
    return total


def drive_usage(path: str):
    """(total, used, free) bytes for the drive holding path."""
    u = shutil.disk_usage(path)
    return u.total, u.used, u.free


def list_drives():
    if not IS_WINDOWS:
        return ["/"]
    drives = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if mask & (1 << i):
            d = f"{chr(65 + i)}:\\"
            t = ctypes.windll.kernel32.GetDriveTypeW(d)
            if t in (2, 3, 6):  # removable, fixed, ramdisk
                drives.append(d)
    return drives


# --------------------------------------------------------------------------
# Admin helpers (Windows)
# --------------------------------------------------------------------------
def is_admin() -> bool:
    if not IS_WINDOWS:
        try:
            return os.geteuid() == 0
        except AttributeError:
            return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def relaunch_as_admin() -> bool:
    """Start this program again with the UAC prompt. Returns True if started."""
    if not IS_WINDOWS:
        return False
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = subprocess.list2cmdline(sys.argv[1:])
    else:
        exe = sys.executable.replace("python.exe", "pythonw.exe")
        if not os.path.exists(exe):
            exe = sys.executable
        params = subprocess.list2cmdline([os.path.abspath(sys.argv[0])] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


def open_in_explorer(path: str):
    if IS_WINDOWS:
        if os.path.isdir(path):
            subprocess.Popen(["explorer", os.path.normpath(path)])
        else:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])


def recycle_bin_size():
    """(bytes, items) in all Recycle Bins, or None if not available."""
    if not IS_WINDOWS:
        return None

    class SHQUERYRBINFO(ctypes.Structure):
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1
        _fields_ = [("cbSize", ctypes.c_uint32), ("i64Size", ctypes.c_int64),
                    ("i64NumItems", ctypes.c_int64)]
    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) == 0:
        return info.i64Size, info.i64NumItems
    return None


def empty_recycle_bin() -> bool:
    """Empty the Recycle Bin. Windows shows its own confirmation."""
    if not IS_WINDOWS:
        return False
    return ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0) == 0


def _run(cmd: list, timeout=60) -> str:
    flags = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout,
                             creationflags=flags)
        raw = out.stdout or b""
        for enc in ("utf-8", "mbcs", "cp437"):
            try:
                return raw.decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return raw.decode("latin-1")
    except Exception as e:  # noqa: BLE001
        return f"ERROR: {e}"


_UNIT = {"B": 1, "BYTES": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3,
         "TB": 1024 ** 4, "PB": 1024 ** 5}


def parse_shadow_storage(text: str):
    """Parse 'vssadmin list shadowstorage' output.

    Returns list of dicts: {volume, used, allocated, maximum} (bytes).
    """
    results = []
    cur = None
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"For volume:\s*\((.*?)\)", line)
        if m:
            cur = {"volume": m.group(1), "used": 0, "allocated": 0, "maximum": 0}
            results.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r"(Used|Allocated|Maximum) Shadow Copy Storage space:\s*([\d.,]+)\s*([KMGTP]?B)",
                     line, re.I)
        if m:
            num = float(m.group(2).replace(",", ""))
            cur[m.group(1).lower()] = int(num * _UNIT[m.group(3).upper()])
    return results


def shadow_copy_usage():
    """Bytes used by System Restore points / shadow copies, or None."""
    if not IS_WINDOWS:
        return None
    out = _run(["vssadmin", "list", "shadowstorage"])
    data = parse_shadow_storage(out)
    if not data:
        return None
    return sum(d["used"] for d in data)


# --------------------------------------------------------------------------
# "Where did my space go?" checks
# --------------------------------------------------------------------------
@dataclass
class Culprit:
    key: str
    title: str
    explain: str
    paths: list = field(default_factory=list)   # paths measured
    size: Optional[int] = None                    # None = could not measure
    note: str = ""                                # e.g. "needs admin"
    command: str = ""                             # safe command to reclaim
    can_empty: bool = False                       # app may empty contents
    can_open: bool = True
    found_paths: list = field(default_factory=list)


def _expand(p: str, env) -> str:
    def rep(m):
        return _env(env, m.group(1), m.group(0))
    return re.sub(r"%([^%]+)%", rep, p)


def culprit_definitions(env=None):
    """Static list of things that commonly eat disk space on Windows."""
    E = lambda p: _expand(p, env)  # noqa: E731
    sd = _env(env, "SystemDrive", "C:") or "C:"
    root = sd + "\\"
    return [
        Culprit("hiberfil", "Hibernation file (hiberfil.sys)",
                "Windows saves RAM here for hibernate / Fast Startup. Often 40% of your RAM.",
                [root + "hiberfil.sys"],
                command="powercfg -h off    (run in an admin terminal; turns off hibernate)"),
        Culprit("pagefile", "Page file (pagefile.sys, swapfile.sys)",
                "Virtual memory. Can grow to many GB. Resize it in System > About > "
                "Advanced system settings > Performance > Virtual memory.",
                [root + "pagefile.sys", root + "swapfile.sys"],
                command="SystemPropertiesPerformance.exe   (Advanced tab > Virtual memory)"),
        Culprit("shadow", "System Restore points / shadow copies",
                "Hidden in System Volume Information. Windows can use up to 10% or more of the drive.",
                [], command="vssadmin resize shadowstorage /for=C: /on=C: /maxsize=10GB\n"
                            "or: System Properties > System Protection > Configure > Delete",
                can_open=False),
        Culprit("winsxs", "WinSxS component store",
                "Old versions of Windows components. The size shown is overstated because "
                "of hard links; DISM gives the real number.",
                [E(r"%SystemRoot%\WinSxS")],
                command="DISM /Online /Cleanup-Image /AnalyzeComponentStore\n"
                        "DISM /Online /Cleanup-Image /StartComponentCleanup"),
        Culprit("wu", "Windows Update downloads",
                "Downloaded updates that are already installed.",
                [E(r"%SystemRoot%\SoftwareDistribution\Download")],
                command="cleanmgr /sageset:1  then  cleanmgr /sagerun:1   "
                        "(tick 'Windows Update Cleanup')"),
        Culprit("delivery", "Delivery Optimization cache",
                "Update files shared with other PCs.",
                [E(r"%SystemRoot%\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization\Cache"),
                 E(r"%SystemRoot%\SoftwareDistribution\DeliveryOptimization")],
                command="Settings > System > Storage > Temporary files > Delivery Optimization Files"),
        Culprit("winold", "Previous Windows installation (Windows.old)",
                "Left after a Windows upgrade. Safe to remove once you won't roll back.",
                [root + "Windows.old", root + "$Windows.~BT", root + "$Windows.~WS",
                 root + "ESD"],
                command="Settings > System > Storage > Temporary files > Previous Windows installation(s)"),
        Culprit("temp", "Your temp folder (%TEMP%)",
                "Temporary files from apps and installers. Safe to empty; files in use are skipped.",
                [E("%TEMP%")], can_empty=True),
        Culprit("wintemp", "Windows temp folder",
                "System temporary files. Needs admin to empty fully.",
                [E(r"%SystemRoot%\Temp")], can_empty=True),
        Culprit("recycle", "Recycle Bin",
                "Deleted files still take space until you empty the bin.",
                [], can_open=False),
        Culprit("dumps", "Crash dumps and error reports",
                "Memory dumps written when apps or Windows crash.",
                [E(r"%SystemRoot%\MEMORY.DMP"), E(r"%SystemRoot%\Minidump"),
                 E(r"%SystemRoot%\LiveKernelReports"), E(r"%LOCALAPPDATA%\CrashDumps"),
                 E(r"%ProgramData%\Microsoft\Windows\WER")],
                command="Settings > System > Storage > Temporary files > Windows error reports"),
        Culprit("installer", "Windows Installer cache",
                "Needed to repair or uninstall programs. Do NOT delete by hand.",
                [E(r"%SystemRoot%\Installer")],
                command="Uninstall programs you don't use (Settings > Apps)"),
        Culprit("wsl", "WSL / Docker virtual disks (.vhdx)",
                "Linux distros and Docker Desktop store everything in .vhdx files that grow "
                "but never shrink on their own.",
                [E(r"%LOCALAPPDATA%\Docker"), E(r"%LOCALAPPDATA%\Packages"),
                 E(r"%LOCALAPPDATA%\wsl"), E(r"%USERPROFILE%\AppData\Local\Docker\wsl"),
                 E(r"%ProgramData%\DockerDesktop")],
                command="docker system prune -a --volumes   (removes unused images/containers)\n"
                        "wsl --shutdown\n"
                        "Optimize-VHD -Path <file.vhdx> -Mode Full   (Hyper-V PowerShell, admin)\n"
                        "or: diskpart > select vdisk file=\"<file.vhdx>\" > compact vdisk\n"
                        "or (WSL 2.0+): wsl --manage <distro> --set-sparse true"),
        Culprit("hyperv", "Hyper-V / VirtualBox / VMware virtual machines",
                "Virtual machine disks are often tens of GB each.",
                [E(r"%ProgramData%\Microsoft\Windows\Virtual Hard Disks"),
                 E(r"%PUBLIC%\Documents\Hyper-V\Virtual hard disks"),
                 E(r"%USERPROFILE%\VirtualBox VMs"),
                 E(r"%USERPROFILE%\Documents\Virtual Machines")]),
        Culprit("android", "Android SDK and emulator images",
                "Emulator system images and AVDs are 2-10 GB each.",
                [E(r"%LOCALAPPDATA%\Android\Sdk"), E(r"%USERPROFILE%\.android\avd")],
                command="Android Studio > Device Manager (delete old AVDs) and SDK Manager"),
        Culprit("pkgcache", "Package manager caches (npm, yarn, pnpm, Composer, pip, NuGet...)",
                "Downloaded packages kept for reuse. Safe to clear; they re-download when needed.",
                [E(r"%LOCALAPPDATA%\npm-cache"), E(r"%APPDATA%\npm-cache"),
                 E(r"%LOCALAPPDATA%\Yarn\Cache"), E(r"%LOCALAPPDATA%\pnpm\store"),
                 E(r"%LOCALAPPDATA%\pnpm-cache"),
                 E(r"%LOCALAPPDATA%\Composer"), E(r"%APPDATA%\Composer\cache"),
                 E(r"%LOCALAPPDATA%\pip\Cache"), E(r"%USERPROFILE%\.nuget\packages"),
                 E(r"%USERPROFILE%\.gradle\caches"), E(r"%USERPROFILE%\.m2\repository"),
                 E(r"%USERPROFILE%\.cargo\registry"), E(r"%LOCALAPPDATA%\go-build"),
                 E(r"%USERPROFILE%\.hex"), E(r"%LOCALAPPDATA%\Temp\chocolatey")],
                command="npm cache clean --force\nyarn cache clean\npnpm store prune\n"
                        "composer clear-cache\npip cache purge\ndotnet nuget locals all --clear"),
        Culprit("ide", "IDE and tool caches (JetBrains, VS Code, Visual Studio)",
                "Indexes and caches; rebuilt automatically.",
                [E(r"%LOCALAPPDATA%\JetBrains"), E(r"%APPDATA%\Code\Cache"),
                 E(r"%APPDATA%\Code\CachedData"), E(r"%APPDATA%\Code\User\workspaceStorage"),
                 E(r"%LOCALAPPDATA%\Microsoft\VisualStudio"),
                 E(r"%ProgramData%\Package Cache")]),
        Culprit("browser", "Browser caches",
                "Chrome, Edge and Firefox caches. Clear them from the browser's settings.",
                [E(r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache"),
                 E(r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Service Worker"),
                 E(r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Cache"),
                 E(r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles")]),
        Culprit("phone", "Phone backups (iTunes / Apple Devices)",
                "Full iPhone backups can be 50+ GB.",
                [E(r"%APPDATA%\Apple Computer\MobileSync\Backup"),
                 E(r"%USERPROFILE%\Apple\MobileSync\Backup")]),
        Culprit("downloads", "Downloads folder",
                "Old installers, ISOs and zips pile up here.",
                [E(r"%USERPROFILE%\Downloads")]),
    ]


def _find_vhdx(folders, cancel=None, max_depth=6):
    found = []
    seen = set()
    for base in folders:
        if not os.path.isdir(base):
            continue
        stack = [(base, 0)]
        while stack:
            if cancel is not None and cancel.is_set():
                return found
            d, depth = stack.pop()
            try:
                with os.scandir(long_path(d)) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                if depth < max_depth:
                                    stack.append((os.path.join(d, e.name), depth + 1))
                            elif e.name.lower().endswith((".vhdx", ".vhd", ".vmdk", ".vdi", ".img")):
                                p = os.path.join(d, e.name)
                                if norm(p) in seen:   # the search folders can overlap
                                    continue
                                seen.add(norm(p))
                                found.append((p, e.stat(follow_symlinks=False).st_size))
                        except OSError:
                            continue
            except OSError:
                continue
    return found


def measure_culprits(env=None, cancel=None,
                     on_item: Optional[Callable[[Culprit], None]] = None):
    """Measure each culprit. Calls on_item(culprit) as each one finishes."""
    items = culprit_definitions(env)
    for c in items:
        if cancel is not None and cancel.is_set():
            break
        try:
            if c.key == "shadow":
                used = shadow_copy_usage()
                if used is None:
                    c.size = None
                    c.note = ("needs admin (use 'Restart as admin')" if not is_admin()
                              else "could not read; check System Protection > Configure")
                else:
                    c.size = used
            elif c.key == "recycle":
                r = recycle_bin_size()
                if r is None:
                    c.note = "only on Windows"
                else:
                    c.size, n = r
                    c.note = f"{n} items"
            elif c.key in ("wsl", "hyperv"):
                files = _find_vhdx(c.paths, cancel)
                c.found_paths = [p for p, _ in sorted(files, key=lambda x: -x[1])]
                c.size = sum(s for _, s in files)
                if files:
                    c.note = f"{len(files)} disk file(s); largest: {c.found_paths[0]}"
            else:
                total = 0
                for p in c.paths:
                    if os.path.lexists(long_path(p)):
                        s = path_size(p, cancel)
                        total += s
                        c.found_paths.append(p)
                c.size = total
                if not c.found_paths:
                    c.note = "not found"
        except Exception as e:  # noqa: BLE001
            c.note = f"could not measure: {e}"
        if on_item:
            on_item(c)
    return items


DEV_FOLDER_NAMES = ["node_modules", "vendor", "_build", "deps", ".next", ".nuxt",
                    ".gradle", "__pycache__", ".pytest_cache", "bower_components"]


# --------------------------------------------------------------------------
# "Can I delete this?" advice
# --------------------------------------------------------------------------
SAFE = "Safe"
CAUTION = "Caution"
DONT = "Don't delete"
UNKNOWN = "Check first"


@dataclass
class Advice:
    level: str      # SAFE, CAUTION, DONT or UNKNOWN
    what: str       # what this is
    happens: str    # what happens if you delete it

    @property
    def label(self):
        return {SAFE: "✔ Safe", CAUTION: "⚠ Caution", DONT: "✖ Don't delete",
                UNKNOWN: "? Check first"}[self.level]

    def text(self):
        return f"{self.label}. {self.what} If deleted: {self.happens}"


# (folder name, sibling file that confirms it or None, level, what, happens)
_DEV_RULES = [
    ("node_modules", None, SAFE, "npm/yarn/pnpm packages for a JavaScript project.",
     "The project won't run until you run npm install (or yarn / pnpm install) again. "
     "Your own code is not touched."),
    ("bower_components", None, SAFE, "Old Bower packages for a web project.",
     "Run bower install to get them back."),
    ("vendor", "composer.json", SAFE, "Composer packages for a PHP/Laravel project.",
     "The app won't run until you run composer install again. Your own code is not touched."),
    ("vendor", None, CAUTION, "A folder named vendor. In PHP and Go projects it holds "
     "downloaded packages, but in other places it can hold real files.",
     "If it's a Composer folder, run composer install to get it back. Otherwise you may lose files."),
    ("deps", "mix.exs", SAFE, "Downloaded Hex dependencies for an Elixir project.",
     "Run mix deps.get to download them again."),
    ("_build", "mix.exs", SAFE, "Compiled output of an Elixir project.",
     "Elixir recompiles it on the next mix compile or mix phx.server (takes a little time)."),
    ("deps", None, CAUTION, "A folder named deps, usually project dependencies.",
     "If it's an Elixir project, run mix deps.get; otherwise check what is inside first."),
    ("_build", None, CAUTION, "A build output folder.", "It is usually re-created by the next build."),
    (".next", None, SAFE, "Next.js build cache.", "Rebuilt on the next npm run dev / build."),
    (".nuxt", None, SAFE, "Nuxt build cache.", "Rebuilt on the next dev or build run."),
    (".angular", None, SAFE, "Angular build cache.", "Rebuilt on the next ng serve / build."),
    (".parcel-cache", None, SAFE, "Parcel build cache.", "Rebuilt on the next build."),
    (".turbo", None, SAFE, "Turborepo cache.", "Rebuilt on the next build."),
    ("__pycache__", None, SAFE, "Compiled Python files.", "Python re-creates them automatically."),
    (".pytest_cache", None, SAFE, "pytest cache.", "Nothing important; re-created on the next test run."),
    (".mypy_cache", None, SAFE, "mypy cache.", "Re-created on the next type check."),
    (".gradle", None, SAFE, "Gradle build cache.", "Gradle downloads and rebuilds it next build."),
    ("target", "Cargo.toml", SAFE, "Rust build output.", "cargo build recompiles it."),
    ("target", "pom.xml", SAFE, "Maven build output.", "mvn package rebuilds it."),
    ("bin", "*.csproj", SAFE, ".NET build output.", "dotnet build recreates it."),
    ("obj", "*.csproj", SAFE, ".NET intermediate build files.", "dotnet build recreates them."),
    (".venv", None, CAUTION, "A Python virtual environment.",
     "Re-create it with python -m venv .venv and pip install -r requirements.txt."),
    ("venv", None, CAUTION, "A Python virtual environment.",
     "Re-create it with python -m venv venv and pip install -r requirements.txt."),
    (".git", None, DONT, "The Git history of a project.",
     "You lose all commits, branches and unpushed work. Delete the whole project folder instead "
     "if you don't need it."),
]

_NAME_RULES = [
    # exact folder names (lower case)
    ("temp", SAFE, "Temporary files.", "Nothing important. Better: empty it with 'Empty this folder' in "
     "'Where did my space go?' so the folder itself stays; files in use are skipped."),
    ("tmp", SAFE, "Temporary files.", "Nothing important for most apps."),
    ("crashdumps", SAFE, "Saved crash reports from apps.", "You lose old crash reports only."),
    ("minidump", SAFE, "Windows crash dumps.", "You lose old crash reports only."),
    ("livekernelreports", SAFE, "Windows driver crash reports.", "You lose old crash reports only."),
    ("cache", SAFE, "An app's cache.", "The app rebuilds it; it may be a little slower the first time."),
    ("caches", SAFE, "An app's cache.", "The app rebuilds it; it may be a little slower the first time."),
    ("code cache", SAFE, "Browser / Electron code cache.", "Rebuilt automatically."),
    ("gpucache", SAFE, "Graphics cache of a browser or Electron app.", "Rebuilt automatically."),
    ("service worker", SAFE, "Offline website data in a browser.", "Websites re-download it; some sites may sign you out."),
    ("npm-cache", SAFE, "npm download cache.", "Packages re-download when needed. Same as npm cache clean."),
    ("logs", SAFE, "Log files.", "You lose old logs only."),
    ("windows.old", CAUTION, "Your previous Windows installation.",
     "You can no longer roll back to the old Windows. Prefer Settings > Storage > Temporary files."),
    ("$windows.~bt", CAUTION, "Windows upgrade leftovers.", "Use Disk Cleanup to remove it safely."),
    ("$windows.~ws", CAUTION, "Windows upgrade leftovers.", "Use Disk Cleanup to remove it safely."),
    ("softwaredistribution", DONT, "Windows Update's working folder.",
     "Windows Update can break. Use Disk Cleanup > Windows Update Cleanup instead."),
    ("winsxs", DONT, "Windows component store.", "Windows can stop working. Use DISM /StartComponentCleanup."),
    ("installer", DONT, "Windows Installer cache.", "Programs can no longer be repaired, updated or uninstalled."),
    ("system32", DONT, "Core Windows files.", "Windows stops working."),
    ("program files", DONT, "Installed programs.", "Programs break. Uninstall them in Settings > Apps instead."),
    ("program files (x86)", DONT, "Installed programs.", "Programs break. Uninstall them in Settings > Apps instead."),
    ("system volume information", DONT, "System Restore points and indexes.",
     "Use System Protection > Configure > Delete instead."),
    ("$recycle.bin", DONT, "The Recycle Bin.", "Use Empty Recycle Bin instead."),
    ("onedrive", CAUTION, "Your OneDrive folder.",
     "Deleting here also deletes the files from OneDrive in the cloud and on your other devices. "
     "To free space but keep them online, right-click > Free up space."),
    ("documents", CAUTION, "Your documents.", "Your own files are gone unless you have a backup."),
    ("pictures", CAUTION, "Your photos.", "Your own files are gone unless you have a backup."),
    ("videos", CAUTION, "Your videos.", "Your own files are gone unless you have a backup."),
    ("music", CAUTION, "Your music.", "Your own files are gone unless you have a backup."),
    ("desktop", CAUTION, "Files on your desktop.", "Your own files are gone unless you have a backup."),
    ("downloads", CAUTION, "Things you downloaded.",
     "Usually old installers and zips you can download again, but check for anything you still need."),
    ("mobilesync", CAUTION, "iPhone/iPad backups.", "You lose those backups; make sure iCloud or a newer backup has them."),
    ("backup", CAUTION, "A backup folder.", "You lose that backup."),
    ("docker", CAUTION, "Docker Desktop data (images, containers, volumes).",
     "You lose all containers, images and database volumes. Prefer docker system prune."),
    ("wsl", CAUTION, "WSL Linux distros.", "You lose the files inside those Linux distros."),
    ("android", CAUTION, "Android SDK or emulator data.",
     "Android Studio must download the SDK / emulator images again; emulator data is lost."),
    ("avd", CAUTION, "Android emulators.", "You lose those emulators and their data."),
    (".gradle", SAFE, "Gradle cache.", "Downloads again on the next build."),
    (".m2", SAFE, "Maven download cache.", "Downloads again on the next build."),
    (".nuget", SAFE, "NuGet package cache.", "Downloads again on the next restore."),
    (".cargo", CAUTION, "Rust toolchain and cache.", "Installed cargo tools are removed too."),
    (".hex", SAFE, "Elixir Hex package cache.", "Downloads again on the next mix deps.get."),
    (".mix", CAUTION, "Elixir Mix archives (e.g. phx_new).", "Reinstall archives like mix archive.install hex phx_new."),
    ("composer", SAFE, "Composer cache.", "Packages re-download when needed. Same as composer clear-cache."),
    ("yarn", SAFE, "Yarn cache.", "Packages re-download when needed."),
    ("pnpm", CAUTION, "pnpm store.", "Projects using pnpm need pnpm install again."),
    ("pip", SAFE, "pip download cache.", "Packages re-download when needed."),
    ("jetbrains", CAUTION, "JetBrains IDE caches and settings.",
     "Caches rebuild, but IDE settings and plugins inside may be lost."),
    ("packages", DONT, "Microsoft Store app data.", "Store apps (and WSL distros stored here) can lose their data."),
    ("microsoft", DONT, "Windows and Microsoft app data.", "Windows features or Office can break."),
]

_FILE_EXT_RULES = [
    ((".tmp", ".temp", ".bak", ".old"), SAFE, "A temporary or backup file.", "Usually nothing important."),
    ((".log",), SAFE, "A log file.", "You lose old logs only."),
    ((".dmp", ".mdmp", ".hdmp"), SAFE, "A crash dump.", "You lose an old crash report only."),
    ((".iso", ".img"), CAUTION, "A disk image (installer or backup).",
     "Delete it if you can download it again or don't need it."),
    ((".exe", ".msi", ".msix"), CAUTION, "An installer or program.",
     "If it's a downloaded installer, you can download it again. Don't delete programs inside Program Files."),
    ((".zip", ".rar", ".7z", ".tar", ".gz"), CAUTION, "An archive.",
     "Check you have the contents (or don't need them) first."),
    ((".vhdx", ".vhd", ".vmdk", ".vdi"), CAUTION, "A virtual machine / WSL / Docker disk.",
     "You lose everything inside that VM, Linux distro or Docker install. "
     "Shrink it with the commands in 'Where did my space go?' instead."),
    ((".mp4", ".mkv", ".mov", ".avi", ".jpg", ".jpeg", ".png", ".heic", ".mp3", ".wav",
      ".docx", ".xlsx", ".pptx", ".pdf", ".psd"),
     CAUTION, "One of your own files (media or document).",
     "It's gone unless you have a backup. Recycle it rather than deleting permanently."),
    ((".sys",), DONT, "A Windows system file.", "Windows may not start."),
    ((".dll",), DONT, "A program library.", "The program that uses it breaks."),
    ((".sql", ".sqlite", ".db", ".mdf", ".ldf"), CAUTION, "A database file.",
     "You lose the data in it unless you have a backup."),
]


def _sibling_match(pattern: str, siblings, path: str = "") -> bool:
    if siblings is None and path:
        parent = os.path.dirname(path.rstrip("\\/"))
        try:
            siblings = os.listdir(long_path(parent))
        except OSError:
            siblings = []
    if not siblings:
        return False
    pattern = pattern.lower()
    if pattern.startswith("*"):
        return any(s.lower().endswith(pattern[1:]) for s in siblings)
    return pattern in {s.lower() for s in siblings}


def advise(path: str, is_dir: bool = True, siblings=None, env=None,
           windows: Optional[bool] = None) -> Advice:
    """Explain what a folder or file is and what happens if it is deleted.

    siblings: names of the other entries in the same parent folder (used to
    confirm e.g. that 'vendor' sits next to composer.json).
    """
    windows = IS_WINDOWS if windows is None else windows
    level, reason = protection(path, env=env, windows=windows)
    name = re.split(r"[\\/]", path.rstrip("\\/"))[-1].lower() or path.lower()
    p = norm_win(path) if windows else path.lower()

    if name in SYSTEM_FILES:
        return Advice(DONT, "A Windows system file.",
                      "Don't delete it by hand. Use the command shown in 'Where did my space go?'.")
    if level == BLOCK:
        return Advice(DONT, f"This is {reason}.",
                      "Windows or your programs can stop working, so the app won't delete it.")

    if is_dir:
        for fname, sib, lvl, what, happens in _DEV_RULES:
            if name == fname and (sib is None or _sibling_match(sib, siblings, path)):
                return Advice(lvl, what, happens)
        for fname, lvl, what, happens in _NAME_RULES:
            if name == fname:
                if fname == "temp" and "\\appdata\\local\\temp" not in p and "\\windows\\temp" not in p \
                        and windows:
                    break
                return Advice(lvl, what, happens)
        if "\\appdata\\local\\temp" in p or "\\windows\\temp" in p:
            return Advice(SAFE, "Inside a temp folder.", "Nothing important for most apps.")
        if re.search(r"\\(cache|caches|code cache|gpucache)(\\|$)", p):
            return Advice(SAFE, "Inside an app's cache.", "The app rebuilds it.")
        if "\\onedrive" in p:
            return Advice(CAUTION, "Inside your OneDrive folder.",
                          "Deleting also removes it from OneDrive in the cloud and your other devices.")
        if "\\appdata\\" in p:
            return Advice(CAUTION, "Data or settings of an app.",
                          "That app may lose its settings, sign-in or saved data, or stop working. "
                          "Uninstalling the app is safer.")
        if "\\programdata\\" in p:
            return Advice(CAUTION, "Shared data of an installed program.",
                          "That program may stop working. Uninstall it in Settings > Apps instead.")
        return Advice(UNKNOWN, "A folder the app can't identify.",
                      "Unknown. Open it in Explorer and check what's inside before deleting; "
                      "recycle it rather than deleting permanently.")

    # files
    ext = os.path.splitext(name)[1]
    for exts, lvl, what, happens in _FILE_EXT_RULES:
        if ext in exts:
            return Advice(lvl, what, happens)
    if "\\appdata\\local\\temp" in p or "\\windows\\temp" in p:
        return Advice(SAFE, "A temp file.", "Nothing important.")
    if "\\appdata\\" in p or "\\programdata\\" in p:
        return Advice(CAUTION, "A data file of an app.", "That app may lose data or settings.")
    return Advice(UNKNOWN, "A file the app can't identify.",
                  "Unknown. Open it or check where it came from before deleting.")


# Safety level and consequences for each "Where did my space go?" item
CULPRIT_ADVICE = {
    "hiberfil": Advice(CAUTION, "Hibernation file.",
                       "With powercfg -h off you lose Hibernate and Fast Startup; PC boots a bit slower. "
                       "Never delete the file by hand."),
    "pagefile": Advice(DONT, "Virtual memory.",
                       "Don't delete. Making it smaller frees space but apps may crash if RAM runs out."),
    "shadow": Advice(CAUTION, "System Restore points.",
                     "You lose the ability to roll Windows back to those restore points. Your files are not touched."),
    "winsxs": Advice(DONT, "Windows components.",
                     "Never delete by hand. DISM cleanup removes only old versions; you can't uninstall "
                     "those old updates afterwards."),
    "wu": Advice(SAFE, "Downloaded updates already installed.",
                 "Nothing important when done through Disk Cleanup; updates re-download if needed."),
    "delivery": Advice(SAFE, "Update sharing cache.", "Nothing important; other PCs just can't fetch updates from you."),
    "winold": Advice(CAUTION, "Old Windows install.", "You can no longer go back to the previous Windows version."),
    "temp": Advice(SAFE, "Temporary files.", "Nothing important. Files in use are skipped."),
    "wintemp": Advice(SAFE, "Windows temporary files.", "Nothing important. Files in use are skipped."),
    "recycle": Advice(CAUTION, "Things you already deleted.", "They are gone for good once you empty the bin."),
    "dumps": Advice(SAFE, "Crash reports.", "You lose old crash reports only."),
    "installer": Advice(DONT, "Installer cache.", "Programs can no longer be repaired, updated or uninstalled."),
    "wsl": Advice(CAUTION, "WSL / Docker virtual disks.",
                  "Deleting a .vhdx loses everything in that Linux distro or all Docker images and volumes. "
                  "Compacting it (commands below) keeps your data."),
    "hyperv": Advice(CAUTION, "Virtual machine disks.", "You lose that virtual machine and everything in it."),
    "android": Advice(CAUTION, "Android SDK and emulators.",
                      "Deleting old emulators loses their data; the SDK must be downloaded again if removed."),
    "pkgcache": Advice(SAFE, "Package download caches.", "Packages download again the next time a project needs them."),
    "ide": Advice(SAFE, "IDE caches.", "The IDE re-indexes your projects (slower the first time)."),
    "browser": Advice(SAFE, "Browser caches.", "Websites load a bit slower once. Clear it from the browser settings."),
    "phone": Advice(CAUTION, "Phone backups.", "You lose those backups; check iCloud or a newer backup first."),
    "downloads": Advice(CAUTION, "Your downloads.", "Check for anything you still need; installers can be downloaded again."),
}


def culprit_advice(c: "Culprit") -> Advice:
    return CULPRIT_ADVICE.get(c.key, Advice(UNKNOWN, c.title, "Check before deleting."))


def describe_for_copy(path: str, size: Optional[int], adv: Advice) -> str:
    """One block of text for the clipboard."""
    return (f"{path}\nSize: {human_size(size) if size is not None else '?'}\n"
            f"Safe to delete? {adv.label}\nWhat it is: {adv.what}\n"
            f"If deleted: {adv.happens}")
