"""
Disk Cleaner - see what is using your disk and clean it up safely.

Run:   python DiskCleaner.py
Build: build.bat  (makes dist\\DiskCleaner.exe)

The window is HTML (ui/), shown with pywebview in Edge WebView2. This file is
the bridge: the page calls the Api methods below, and long jobs send events
back to the page with Api._emit().
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import webview

import cleanup
import diskcleaner_core as core

APP_NAME = "Disk Cleaner"
VERSION = "2.0.0"


def resource(*parts):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def _advice(path, is_dir):
    a = core.advise(path, is_dir)
    d = {"level": a.level, "label": a.label, "what": a.what, "happens": a.happens}
    if is_dir:
        level, reason = core.protection(path)
        # folders like Users, your profile or Documents: protected themselves,
        # but what is inside them can be deleted
        if level == core.BLOCK and ("inside it" in reason or "profile" in reason):
            d["container"] = True
            d["happens"] = "The folder itself is protected, but you can delete things inside it. Look inside."
    return d


class Api:
    """Every public method can be called from the page (window.pywebview.api)."""

    def __init__(self):
        self._window = None
        self._scanner = None
        self._root = None
        self._big = []
        self._ids = {}
        self._nodes = {}
        self._next_id = 1
        self._lock = threading.RLock()
        self._scan_thread = None
        self._smart = {}
        self._smart_run = 0
        self._smart_cancel = threading.Event()
        self._dup_cancel = threading.Event()
        self._space_cancel = threading.Event()
        self._busy_delete = False

    # ------------------------------------------------------------ plumbing
    def _emit(self, event, data=None):
        w = self._window
        if w is None:
            return
        try:
            w.evaluate_js(f"window.dc && window.dc.emit({json.dumps(event)}, {json.dumps(data)})")
        except Exception:  # noqa: BLE001  (window closing)
            pass

    def _nid(self, node):
        k = id(node)
        n = self._ids.get(k)
        if n is None:
            n = self._next_id
            self._next_id += 1
            self._ids[k] = n
            self._nodes[n] = node
        return n

    def _drive_info(self, d):
        try:
            total, used, free = core.drive_usage(d)
        except OSError:
            return None
        return {"path": d, "total": total, "used": used, "free": free}

    # ------------------------------------------------------------ app
    def init(self):
        drives = [x for x in (self._drive_info(d) for d in core.list_drives()) if x]
        sysdrive = (os.environ.get("SystemDrive", "C:") + "\\") if core.IS_WINDOWS else "/"
        return {"admin": core.is_admin(), "windows": core.IS_WINDOWS, "drives": drives,
                "systemDrive": sysdrive, "version": VERSION,
                "scanned": self._scan_summary() if self._root else None}

    def log_error(self, message):
        """Errors from the page, kept in %LOCALAPPDATA%\\DiskCleaner\\errors.log."""
        try:
            d = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "DiskCleaner")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "errors.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(message)[:4000] + "\n")
        except OSError:
            pass

    def drives(self):
        return [x for x in (self._drive_info(d) for d in core.list_drives()) if x]

    def restart_admin(self):
        if core.relaunch_as_admin():
            threading.Timer(0.3, lambda: self._window and self._window.destroy()).start()
            return True
        return False

    def open_path(self, path):
        if path and os.path.lexists(core.long_path(path)):
            core.open_in_explorer(path)
            return True
        return False

    def open_uri(self, uri):
        if core.IS_WINDOWS and (uri.startswith("ms-settings:") or uri in ("cleanmgr.exe",)):
            os.startfile(uri)

    def pick_folder(self):
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if kind is None:
            kind = getattr(webview, "FOLDER_DIALOG", 20)
        r = self._window.create_file_dialog(kind)
        if r:
            return os.path.normpath(r[0] if isinstance(r, (list, tuple)) else r)
        return None

    # ------------------------------------------------------------ scanning
    def start_scan(self, path):
        path = (path or "").strip()
        if not os.path.isdir(path):
            return {"error": f"Folder not found: {path}"}
        with self._lock:
            if self._scanner is not None and self._scan_thread and self._scan_thread.is_alive():
                return {"error": "A scan is already running."}
            self._scanner = core.Scanner(path, workers=8)
            scanner = self._scanner

        def progress_loop():
            while self._scan_thread and self._scan_thread.is_alive():
                st = scanner.stats
                self._emit("scan_progress", {"files": st.files, "folders": st.folders,
                                             "bytes": st.bytes, "current": st.current,
                                             "elapsed": time.time() - st.started})
                time.sleep(0.25)

        def work():
            try:
                root = scanner.run()
            except Exception as e:  # noqa: BLE001
                self._emit("scan_error", str(e))
                return
            with self._lock:
                self._root = root
                self._big = scanner.big_files
                self._ids.clear()
                self._nodes.clear()
                self._next_id = 1
            summary = self._scan_summary()
            summary["cancelled"] = scanner.cancelled
            summary["elapsed"] = time.time() - scanner.stats.started
            self._emit("scan_done", summary)

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()
        threading.Thread(target=progress_loop, daemon=True).start()
        return {"ok": True}

    def cancel_scan(self):
        if self._scanner:
            self._scanner.cancel()
        return True

    def _scan_summary(self):
        r = self._root
        if r is None:
            return None
        info = self._drive_info(r.path) or {}
        drive = os.path.splitdrive(os.path.abspath(r.path))[0] + "\\" if core.IS_WINDOWS else "/"
        is_root = core.norm(r.path) == core.norm(drive)
        return {"id": self._nid(r), "path": r.path, "size": r.size, "files": r.file_total,
                "folders": r.dir_total, "errors": r.errors, "cloud": r.cloud_bytes,
                "drive": info, "isDriveRoot": is_root,
                "hidden": max(0, info.get("used", 0) - r.size) if is_root else 0,
                "bigCount": len(self._big)}

    def _node_dict(self, n, parent_size, depth=0):
        d = {"id": self._nid(n), "kind": "link" if n.is_link else "dir", "name": n.name,
             "path": n.path, "size": n.size, "files": n.file_total, "folders": n.dir_total,
             "denied": n.denied_self, "mtime": n.mtime,
             "pct": (n.size / parent_size) if parent_size else 0}
        if depth > 0 and n.children and not n.is_link:
            d["kids"] = self._kids(n, depth - 1, limit=24, advice=False)
        return d

    def _kids(self, node, depth, limit=300, advice=True):
        entries = [(c.size, 0, c) for c in node.children]
        entries += [(s, 1, name) for s, name in node.largest_files()]
        entries.sort(key=lambda e: e[0], reverse=True)
        out = []
        shown = 0
        for size, kind, obj in entries[:limit]:
            if kind == 0:
                d = self._node_dict(obj, node.size, depth)
                if advice:
                    d["advice"] = _advice(obj.path, True) if not obj.is_link else {
                        "level": core.SAFE, "label": "Link",
                        "what": "A link (junction) to another folder. Not counted, not followed.",
                        "happens": "Deleting removes only the link, not what it points to."}
            else:
                p = os.path.join(node.path, obj)
                d = {"kind": "file", "name": obj, "path": p, "size": size,
                     "pct": size / node.size if node.size else 0, "type": cleanup.file_type(obj)}
                if advice:
                    d["advice"] = _advice(p, False)
            shown += size
            out.append(d)
        rest = node.size - shown
        hidden_count = max(0, len(entries) - limit) + node.other_files()[0]
        if rest > 0 and hidden_count > 0:
            out.append({"kind": "other", "name": f"{hidden_count:,} smaller items", "path": node.path,
                        "size": rest, "pct": rest / node.size if node.size else 0,
                        "advice": {"level": core.UNKNOWN, "label": "",
                                   "what": "Many small files in this folder.",
                                   "happens": "Open the folder in Explorer to look at them."}})
        return out

    def children(self, node_id=None, depth=1):
        with self._lock:
            root = self._root
            if root is None:
                return None
            node = self._nodes.get(node_id) if node_id else root
            if node is None or (node is not root and node.parent is None):
                node = root   # it was deleted
            crumbs = []
            a = node
            while a is not None:
                crumbs.append({"id": self._nid(a), "name": a.name if a.parent else a.path})
                a = a.parent
            crumbs.reverse()
            me = self._node_dict(node, node.parent.size if node.parent else node.size)
            me["advice"] = _advice(node.path, True) if node.parent else {
                "level": core.UNKNOWN, "label": "", "what": "The folder you scanned.",
                "happens": "Select something inside it."}
            return {"node": me, "crumbs": crumbs, "items": self._kids(node, depth),
                    "summary": self._scan_summary()}

    def locate(self, path):
        """Node id of a folder in the scan (for 'Show in Disk Map')."""
        with self._lock:
            if self._root is None:
                return None
            hit = core.find_in_tree(self._root, path)
            if hit is None:
                return None
            node = hit[1]
            return self._nid(node)

    # ------------------------------------------------------------ deleting
    def preview_delete(self, paths):
        out = []
        for p in paths:
            level, reason = core.protection(p)
            is_dir = os.path.isdir(core.long_path(p))
            a = _advice(p, is_dir)
            out.append({"path": p, "blocked": level == core.BLOCK, "reason": reason,
                        "warn": level == core.WARN, "advice": a, "isDir": is_dir})
        return out

    def delete(self, items, permanent=False):
        """items: [{"path", "size"}]. Protected paths are always refused."""
        if self._busy_delete:
            return {"error": "Already deleting."}
        self._busy_delete = True
        try:
            targets = core.drop_nested([(i["path"], int(i.get("size") or 0)) for i in items])
            freed, done, failed = 0, [], []
            for n, (path, size) in enumerate(targets):
                if self._root is not None and core.norm(path) == core.norm(self._root.path):
                    failed.append({"path": path, "message": "That is the folder you scanned."})
                    continue
                level, reason = core.protection(path)
                if level == core.BLOCK:
                    failed.append({"path": path, "message": f"Protected: {reason}."})
                    continue
                self._emit("delete_progress", {"done": n, "total": len(targets), "path": path})
                r = core.delete_permanently(path, size) if permanent else core.recycle(path, size)
                if r.ok:
                    freed += size
                    done.append(path)
                    self._forget(path, size)
                else:
                    failed.append({"path": path, "message": r.message,
                                   "detail": r.errors[0] if r.errors else ""})
            return {"freed": freed, "deleted": done, "failed": failed, "permanent": permanent,
                    "summary": self._scan_summary()}
        finally:
            self._busy_delete = False

    def _forget(self, path, size):
        """Update the scan after something was deleted."""
        with self._lock:
            key = core.norm(path)
            self._big = [b for b in self._big
                         if core.norm(b.path) != key and not core.norm(b.path).startswith(key + os.sep)]
            if self._root is None:
                return
            hit = core.find_in_tree(self._root, path)
            if hit is None:
                return
            if hit[0] == "dir":
                core.detach(hit[1])
            else:
                _, node, name = hit
                if any(n == name for _, n in node.top_files):
                    core.remove_file(node, name, size)
                else:
                    # not in the per-folder list: just fix the totals
                    node.files_count -= 1
                    node.files_size -= size
                    a = node
                    while a is not None:
                        a.size -= size
                        a.file_total -= 1
                        a = a.parent

    # ------------------------------------------------------------ smart clean
    def smart_measure(self):
        self._smart_cancel.set()
        self._smart_cancel = threading.Event()
        cancel = self._smart_cancel
        cats = cleanup.clean_categories()
        self._smart = {c.key: c for c in cats}
        self._smart_run += 1
        run = self._smart_run
        admin = core.is_admin()
        listing = [dict(c.to_dict(), measuring=True, locked=c.admin and not admin, run=run)
                   for c in cats]

        def work():
            cleanup.measure_all(cats, cancel, self._root,
                                on_item=lambda c: None if cancel.is_set() else self._emit(
                                    "smart_item", dict(c.to_dict(), measuring=False, run=run,
                                                       locked=c.admin and not admin)))
            if not cancel.is_set():
                self._emit("smart_done", None)
        threading.Thread(target=work, daemon=True).start()
        return listing

    def smart_clean(self, keys):
        cats = [self._smart[k] for k in keys if k in self._smart]
        admin = core.is_admin()
        cats = [c for c in cats if admin or not c.admin]

        def work():
            results = []
            total = 0
            for i, c in enumerate(cats):
                self._emit("clean_progress", {"key": c.key, "title": c.title, "index": i,
                                              "count": len(cats)})
                try:
                    r = cleanup.clean_category(c, None, self._root)
                except Exception as e:  # noqa: BLE001
                    r = {"freed": 0, "deleted": 0, "skipped": 0, "error": str(e)}
                r.update(key=c.key, title=c.title)
                total += r["freed"]
                results.append(r)
            if any(c.special == "devdeps" for c in cats):
                with self._lock:
                    self._ids.clear()
                    self._nodes.clear()
                    self._next_id = 1
            self._emit("clean_done", {"results": results, "freed": total,
                                      "drives": self.drives()})
        threading.Thread(target=work, daemon=True).start()
        return True

    # ------------------------------------------------------------ files
    def query_files(self, min_size=100 * 1024 ** 2, older_than_days=0, types=None, text=""):
        with self._lock:
            if self._root is None:
                return None
            files = cleanup.query_files(self._big, int(min_size), float(older_than_days),
                                        types or [], text or "")
        out = []
        for f in files:
            out.append({"path": f.path, "name": f.name, "size": f.size, "mtime": f.mtime,
                        "type": cleanup.file_type(f.name), "folder": os.path.dirname(f.path),
                        "advice": _advice(f.path, False)})
        return out

    def dev_folders(self):
        with self._lock:
            if self._root is None:
                return None
            nodes = cleanup.dev_folders(self._root)
            out = []
            for n in nodes:
                out.append({"path": n.path, "name": n.name, "size": n.size, "files": n.file_total,
                            "project": n.parent.path if n.parent else "",
                            "lastUsed": cleanup.project_last_used(n),
                            "advice": _advice(n.path, True)})
            return out

    def find_duplicates(self):
        self._dup_cancel.set()
        self._dup_cancel = threading.Event()
        cancel = self._dup_cancel
        with self._lock:
            files = list(self._big)
        if self._root is None:
            return False

        def work():
            groups = cleanup.find_duplicates(
                files, cancel=cancel,
                progress=lambda d, t: self._emit("dup_progress", {"done": d, "total": t}))
            if cancel.is_set():
                return
            out = []
            for g in groups:
                g = sorted(g, key=lambda f: f.mtime)
                out.append({"size": g[0].size, "wasted": g[0].size * (len(g) - 1),
                            "files": [{"path": f.path, "name": f.name, "mtime": f.mtime,
                                       "folder": os.path.dirname(f.path),
                                       "type": cleanup.file_type(f.name)} for f in g]})
            self._emit("dup_done", out)
        threading.Thread(target=work, daemon=True).start()
        return True

    def cancel_duplicates(self):
        self._dup_cancel.set()

    # ------------------------------------------------------------ system
    def fixes(self, refresh=False):
        fixes = cleanup.refresh_fixes() if refresh else cleanup.system_fixes_cached()
        return [f.to_dict() for f in fixes]

    def run_fix(self, fix_key, action_key):
        def work():
            ok, out = cleanup.run_fix(fix_key, action_key)
            fixes = [f.to_dict() for f in cleanup.refresh_fixes()]
            self._emit("fix_done", {"fix": fix_key, "action": action_key, "ok": ok,
                                    "output": (out or "").strip()[-6000:], "fixes": fixes,
                                    "drives": self.drives()})
        threading.Thread(target=work, daemon=True).start()
        return True

    def space_report(self):
        """The 'where did my space go' list, sent item by item."""
        self._space_cancel.set()
        self._space_cancel = threading.Event()
        cancel = self._space_cancel

        def item(c):
            if cancel.is_set():
                return
            a = core.culprit_advice(c)
            self._emit("space_item", {"key": c.key, "title": c.title, "explain": c.explain,
                                      "size": c.size, "note": c.note, "command": c.command,
                                      "paths": c.found_paths[:6], "canOpen": c.can_open,
                                      "advice": {"level": a.level, "label": a.label,
                                                 "what": a.what, "happens": a.happens}})

        def work():
            core.measure_culprits(cancel=cancel, on_item=item)
            if not cancel.is_set():
                self._emit("space_done", None)
        threading.Thread(target=work, daemon=True).start()
        return True


def main():
    api = Api()
    window = webview.create_window(
        APP_NAME + ("  (Administrator)" if core.is_admin() else ""),
        url=resource("ui", "index.html"), js_api=api,
        width=1320, height=860, min_size=(1000, 660), background_color="#0f1115",
        text_select=True)
    api._window = window
    storage = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                           "DiskCleaner", "webview")
    debug = "--debug" in sys.argv
    webview.start(http_server=True, private_mode=False, storage_path=storage, debug=debug)


if __name__ == "__main__":
    main()
