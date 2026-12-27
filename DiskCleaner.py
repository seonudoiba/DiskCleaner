"""
Disk Cleaner - see what is using your disk and delete what you don't need.

Run:   python DiskCleaner.py
Build: build.bat  (makes dist\\DiskCleaner.exe)
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import diskcleaner_core as core
from diskcleaner_core import human_size

APP_NAME = "Disk Cleaner"
BAR_WIDTH = 20


def bar(fraction: float) -> str:
    fraction = max(0.0, min(1.0, fraction))
    full = int(round(fraction * BAR_WIDTH))
    return "█" * full + "░" * (BAR_WIDTH - full)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME + ("  (Administrator)" if core.is_admin() else ""))
        self.geometry("1180x800")
        self.minsize(900, 520)
        self.q: "queue.Queue" = queue.Queue()
        self.scanner: core.Scanner | None = None
        self.root_node: core.Node | None = None
        self.items: dict = {}      # tree item id -> Node or ("file", Node, name, size)
        self.node_item: dict = {}  # id(Node) -> tree item id
        self.culprits: list = []
        self.advice_cache: dict = {}
        self.culprit_cancel = threading.Event()
        self.busy = False
        self._build_ui()
        self.after(100, self._poll)
        self.after(300, self.check_culprits)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=24)
        style.configure("Big.TLabel", font=("Segoe UI", 10, "bold"))

        top = ttk.Frame(self, padding=(8, 8, 8, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Scan:").pack(side="left")
        self.target = tk.StringVar()
        drives = core.list_drives()
        self.drive_box = ttk.Combobox(top, textvariable=self.target, values=drives, width=40)
        if drives:
            self.target.set(drives[0])
        self.drive_box.pack(side="left", padx=4)
        ttk.Button(top, text="Browse folder…", command=self.browse).pack(side="left", padx=2)
        self.scan_btn = ttk.Button(top, text="Scan", command=self.start_scan)
        self.scan_btn.pack(side="left", padx=2)
        self.stop_btn = ttk.Button(top, text="Stop", command=self.stop_scan, state="disabled")
        self.stop_btn.pack(side="left", padx=2)
        if core.IS_WINDOWS and not core.is_admin():
            ttk.Button(top, text="Restart as admin (see hidden space)",
                       command=self.restart_admin).pack(side="right")
        elif core.is_admin():
            ttk.Label(top, text="Running as administrator").pack(side="right")

        self.summary = ttk.Label(self, padding=(10, 2), style="Big.TLabel", text="")
        self.summary.pack(fill="x")
        self.summary2 = ttk.Label(self, padding=(10, 0, 10, 4), text="", foreground="#555")
        self.summary2.pack(fill="x")

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=4)
        self._build_folders_tab()
        self._build_culprits_tab()
        self._build_dev_tab()

        self.status = tk.StringVar(value="Pick a drive and press Scan.")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w",
                  padding=(6, 2)).pack(fill="x", side="bottom")

    def _build_folders_tab(self):
        f = ttk.Frame(self.nb)
        self.nb.add(f, text="  Folders  ")
        cols = ("size", "safe", "pct", "bar", "files", "folders")
        tv = ttk.Treeview(f, columns=cols, selectmode="extended")
        tv.heading("#0", text="Name")
        tv.heading("size", text="Size")
        tv.heading("safe", text="Safe to delete?")
        tv.heading("pct", text="% of parent")
        tv.heading("bar", text="")
        tv.heading("files", text="Files")
        tv.heading("folders", text="Folders")
        tv.column("#0", width=360, stretch=True)
        tv.column("size", width=90, anchor="e", stretch=False)
        tv.column("safe", width=120, anchor="w", stretch=False)
        tv.column("pct", width=80, anchor="e", stretch=False)
        tv.column("bar", width=150, anchor="w", stretch=False)
        tv.column("files", width=80, anchor="e", stretch=False)
        tv.column("folders", width=70, anchor="e", stretch=False)
        tv.tag_configure("denied", foreground="#b00")
        tv.tag_configure("file", foreground="#333")
        tv.tag_configure("link", foreground="#888")
        tv.tag_configure("more", foreground="#888")
        ys = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=ys.set)
        tv.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        f.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        tv.bind("<<TreeviewOpen>>", self._on_open)
        tv.bind("<Double-1>", self._on_double)
        tv.bind("<Button-3>", self._on_right_click)
        tv.bind("<Delete>", lambda e: self.delete_selected(permanent=False))
        tv.bind("<Shift-Delete>", lambda e: self.delete_selected(permanent=True))
        tv.bind("<<TreeviewSelect>>", self._on_select)
        tv.bind("<Control-c>", lambda e: self.copy_details())
        tv.bind("<Control-C>", lambda e: self.copy_details())
        tv.bind("<Control-a>", lambda e: self._select_all(tv))
        self.tree = tv

        det = ttk.LabelFrame(f, text="Selected item: what it is and what happens if you delete it",
                             padding=4)
        det.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.f_details = self._readonly_text(det, height=5)
        self.f_details.pack(fill="x")

        btns = ttk.Frame(f, padding=(0, 6))
        btns.grid(row=2, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Open in Explorer", command=self.open_selected).pack(side="left")
        ttk.Button(btns, text="Copy  (Ctrl+C)", command=self.copy_details).pack(side="left", padx=4)
        ttk.Button(btns, text="Copy all", command=self.copy_all_folders).pack(side="left")
        ttk.Button(btns, text="Move to Recycle Bin  (Del)",
                   command=lambda: self.delete_selected(False)).pack(side="left", padx=4)
        ttk.Button(btns, text="Delete permanently  (Shift+Del)",
                   command=lambda: self.delete_selected(True)).pack(side="left", padx=4)
        ttk.Button(btns, text="Empty Recycle Bin", command=self.empty_bin).pack(side="right")

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="Copy details (path, size, safe to delete?)", command=self.copy_details)
        self.menu.add_command(label="Copy path only", command=self.copy_selected)
        self.menu.add_command(label="Copy all rows", command=self.copy_all_folders)
        self.menu.add_separator()
        self.menu.add_command(label="Open in Explorer", command=self.open_selected)
        self.menu.add_separator()
        self.menu.add_command(label="Move to Recycle Bin", command=lambda: self.delete_selected(False))
        self.menu.add_command(label="Delete permanently…", command=lambda: self.delete_selected(True))

    def _build_culprits_tab(self):
        f = ttk.Frame(self.nb)
        self.nb.add(f, text="  Where did my space go?  ")
        head = ttk.Frame(f, padding=(0, 6))
        head.pack(fill="x")
        ttk.Label(head, text="Common places that quietly eat disk space. "
                             "Select one to see what it is, whether it's safe and how to reclaim it.").pack(side="left")
        ttk.Button(head, text="Check again", command=self.check_culprits).pack(side="right")
        ttk.Button(head, text="Copy all", command=self.copy_all_culprits).pack(side="right", padx=4)
        if core.IS_WINDOWS:
            ttk.Button(head, text="Storage settings",
                       command=lambda: os.startfile("ms-settings:storagesense")).pack(side="right", padx=4)
            ttk.Button(head, text="Disk Cleanup",
                       command=lambda: os.startfile("cleanmgr.exe")).pack(side="right")

        pw = ttk.PanedWindow(f, orient="vertical")
        pw.pack(fill="both", expand=True)
        top = ttk.Frame(pw)
        cols = ("size", "safe", "note")
        cv = ttk.Treeview(top, columns=cols, show="tree headings", selectmode="extended", height=11)
        cv.heading("#0", text="What")
        cv.heading("size", text="Size")
        cv.heading("safe", text="Safe to delete?")
        cv.heading("note", text="Details")
        cv.column("#0", width=380)
        cv.column("size", width=90, anchor="e", stretch=False)
        cv.column("safe", width=120, anchor="w", stretch=False)
        cv.column("note", width=380)
        cv.tag_configure("big", foreground="#b00")
        ys = ttk.Scrollbar(top, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=ys.set)
        cv.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        cv.bind("<<TreeviewSelect>>", self._on_culprit_select)
        cv.bind("<Control-c>", lambda e: self.copy_culprit())
        cv.bind("<Control-C>", lambda e: self.copy_culprit())
        cv.bind("<Control-a>", lambda e: self._select_all(cv))
        cv.bind("<Button-3>", self._on_culprit_right_click)
        self.ctree = cv
        pw.add(top, weight=3)

        det = ttk.Frame(pw, padding=6)
        self.c_title = ttk.Label(det, text="", style="Big.TLabel")
        self.c_title.pack(anchor="w")
        self.c_explain = self._readonly_text(det, height=4)
        self.c_explain.pack(fill="x", pady=(2, 4))
        ttk.Label(det, text="Safe way to reclaim it:").pack(anchor="w")
        self.c_cmd = self._readonly_text(det, height=4, mono=True)
        self.c_cmd.pack(fill="x")
        cb = ttk.Frame(det)
        cb.pack(fill="x", pady=4)
        ttk.Button(cb, text="Copy details  (Ctrl+C)", command=self.copy_culprit).pack(side="left")
        ttk.Button(cb, text="Copy command", command=self.copy_command).pack(side="left", padx=4)
        self.c_open = ttk.Button(cb, text="Open folder", command=self.open_culprit)
        self.c_open.pack(side="left", padx=4)
        self.c_empty = ttk.Button(cb, text="Empty this folder", command=self.empty_culprit)
        self.c_empty.pack(side="left", padx=4)
        self.c_show = ttk.Button(cb, text="Show in Folders tab", command=self.show_culprit_in_tree)
        self.c_show.pack(side="left", padx=4)
        pw.add(det, weight=2)

        self.cmenu = tk.Menu(self, tearoff=0)
        self.cmenu.add_command(label="Copy details", command=self.copy_culprit)
        self.cmenu.add_command(label="Copy command", command=self.copy_command)
        self.cmenu.add_command(label="Copy all rows", command=self.copy_all_culprits)
        self.cmenu.add_separator()
        self.cmenu.add_command(label="Open folder", command=self.open_culprit)

    def _build_dev_tab(self):
        f = ttk.Frame(self.nb)
        self.nb.add(f, text="  Developer folders  ")
        ttk.Label(f, padding=(0, 6),
                  text="node_modules, vendor, _build, deps and similar folders found by the last scan. "
                       "Select one to see if it's safe to delete and how to get it back."
                  ).pack(anchor="w")
        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)
        cols = ("size", "safe", "path")
        dv = ttk.Treeview(body, columns=cols, show="headings", selectmode="extended")
        dv.heading("size", text="Size")
        dv.heading("safe", text="Safe to delete?")
        dv.heading("path", text="Folder")
        dv.column("size", width=90, anchor="e", stretch=False)
        dv.column("safe", width=120, anchor="w", stretch=False)
        dv.column("path", width=760)
        ys = ttk.Scrollbar(body, orient="vertical", command=dv.yview)
        dv.configure(yscrollcommand=ys.set)
        dv.pack(side="left", fill="both", expand=True)
        ys.pack(side="left", fill="y")
        dv.bind("<<TreeviewSelect>>", self._on_dev_select)
        dv.bind("<Control-c>", lambda e: self.copy_dev())
        dv.bind("<Control-C>", lambda e: self.copy_dev())
        dv.bind("<Control-a>", lambda e: self._select_all(dv))
        dv.bind("<Button-3>", self._on_dev_right_click)
        side = ttk.Frame(body, padding=6)
        side.pack(side="left", fill="y")
        self.dev_total = ttk.Label(side, text="", style="Big.TLabel", wraplength=180)
        self.dev_total.pack(anchor="w", pady=(0, 8))
        ttk.Button(side, text="Open in Explorer", command=self.dev_open).pack(fill="x", pady=2)
        ttk.Button(side, text="Copy  (Ctrl+C)", command=self.copy_dev).pack(fill="x", pady=2)
        ttk.Button(side, text="Copy all", command=self.copy_all_dev).pack(fill="x", pady=2)
        ttk.Button(side, text="Move to Recycle Bin", command=lambda: self.dev_delete(False)).pack(fill="x", pady=2)
        ttk.Button(side, text="Delete permanently", command=lambda: self.dev_delete(True)).pack(fill="x", pady=2)
        det = ttk.LabelFrame(f, text="What happens if you delete it", padding=4)
        det.pack(fill="x", pady=(6, 0))
        self.d_details = self._readonly_text(det, height=4)
        self.d_details.pack(fill="x")
        self.dtree = dv
        self.dev_nodes: dict = {}
        self.dmenu = tk.Menu(self, tearoff=0)
        self.dmenu.add_command(label="Copy details", command=self.copy_dev)
        self.dmenu.add_command(label="Copy all rows", command=self.copy_all_dev)
        self.dmenu.add_separator()
        self.dmenu.add_command(label="Open in Explorer", command=self.dev_open)
        self.dmenu.add_command(label="Move to Recycle Bin", command=lambda: self.dev_delete(False))
        self.dmenu.add_command(label="Delete permanently…", command=lambda: self.dev_delete(True))

    # ------------------------------------------------------------ shared helpers
    def _readonly_text(self, parent, height=4, mono=False):
        t = tk.Text(parent, height=height, wrap="word", relief="flat",
                    font=("Consolas", 10) if mono else ("Segoe UI", 10))
        t.configure(state="disabled")
        # allow selecting and copying text with the mouse / Ctrl+C
        t.bind("<1>", lambda e: t.focus_set())
        return t

    @staticmethod
    def _set_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def _select_all(self, tv):
        def walk(parent):
            for i in tv.get_children(parent):
                yield i
                if tv.item(i, "open"):
                    yield from walk(i)
        tv.selection_set(list(walk("")))
        return "break"

    def _to_clipboard(self, text, what="Copied"):
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        lines = text.count("\n") + 1
        self.status.set(f"{what} to the clipboard ({lines} lines).")

    # ------------------------------------------------------------ actions
    def browse(self):
        d = filedialog.askdirectory(title="Pick a folder to scan")
        if d:
            self.target.set(os.path.normpath(d))

    def restart_admin(self):
        if core.relaunch_as_admin():
            self.destroy()
        else:
            messagebox.showinfo(APP_NAME, "Windows did not start the admin copy (UAC was cancelled).")

    def start_scan(self):
        path = self.target.get().strip()
        if not path or not os.path.isdir(path):
            messagebox.showerror(APP_NAME, f"Folder not found:\n{path}")
            return
        if self.busy:
            return
        self.busy = True
        self.scan_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.node_item.clear()
        self.advice_cache.clear()
        self._update_summary(path, None)
        self.scanner = core.Scanner(path, workers=8)
        self.status.set("Scanning…")

        def work():
            try:
                root = self.scanner.run()
                self.q.put(("scan_done", root))
            except Exception as e:  # noqa: BLE001
                self.q.put(("error", f"Scan failed: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def stop_scan(self):
        if self.scanner:
            self.scanner.cancel()
            self.status.set("Stopping…")

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "scan_done":
                    self._scan_done(data)
                elif kind == "error":
                    self.busy = False
                    self.scan_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    messagebox.showerror(APP_NAME, data)
                elif kind == "culprit":
                    self._show_culprit_row(data)
                elif kind == "culprits_done":
                    self.status.set("Checked common space users.")
                elif kind == "deleted":
                    self._after_delete(*data)
                elif kind == "status":
                    self.status.set(data)
        except queue.Empty:
            pass
        if self.busy and self.scanner and not self.scanner.cancelled:
            st = self.scanner.stats
            el = time.time() - st.started
            cur = st.current
            if len(cur) > 90:
                cur = "…" + cur[-89:]
            self.status.set(f"Scanning… {st.files:,} files, {st.folders:,} folders, "
                            f"{human_size(st.bytes)}  ({el:.0f}s)   {cur}")
        self.after(150, self._poll)

    def _scan_done(self, root: core.Node):
        self.busy = False
        self.scan_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.root_node = root
        cancelled = self.scanner.cancelled if self.scanner else False
        el = time.time() - self.scanner.stats.started if self.scanner else 0
        iid = self._insert_node("", root, root)
        self.tree.item(iid, open=True, text=root.path)
        self._fill_children(iid)
        self.tree.selection_set(iid)
        self._update_summary(root.path, root)
        self._fill_dev_tab()
        msg = (f"{'Stopped' if cancelled else 'Done'}: {root.file_total:,} files in "
               f"{root.dir_total:,} folders, {human_size(root.size)} in {el:.0f}s.")
        if root.errors:
            msg += f"  {root.errors:,} folders could not be read (shown in red)."
            if core.IS_WINDOWS and not core.is_admin():
                msg += " Restart as admin to include them."
        self.status.set(msg)

    def _update_summary(self, path, root):
        try:
            total, used, free = core.drive_usage(path)
        except OSError:
            self.summary.configure(text="")
            self.summary2.configure(text="")
            return
        drive = os.path.splitdrive(os.path.abspath(path))[0] or "/"
        text = (f"Drive {drive}  Total {human_size(total)}  ·  Used {human_size(used)}  ·  "
                f"Free {human_size(free)}")
        detail = ""
        if root is not None:
            text += f"  ·  Found by scan {human_size(root.size)}"
            is_drive_root = os.path.normpath(path) in (os.path.normpath(drive + "\\"), "/")
            if is_drive_root:
                hidden = used - root.size
                if hidden > 1024 ** 3:
                    text += f"  ·  Not visible to scan {human_size(hidden)}"
                    detail = ("Space the scan can't see: System Restore points, folders you have no "
                              "access to, and Windows system files. ")
                    if core.IS_WINDOWS and not core.is_admin():
                        detail += "Restart as admin to see more of it. "
                    detail += "Check the 'Where did my space go?' tab."
            if root.cloud_bytes:
                detail += (f"  OneDrive online-only files ({human_size(root.cloud_bytes)}) "
                           "are not counted because they are not on this disk.")
        self.summary.configure(text=text)
        self.summary2.configure(text=detail)

    # ------------------------------------------------------------ tree
    def _advice_for(self, node: core.Node) -> core.Advice:
        key = id(node)
        adv = self.advice_cache.get(key)
        if adv is None:
            adv = core.advise(node.path, True)
            self.advice_cache[key] = adv
        return adv

    def _file_advice(self, node: core.Node, name: str) -> core.Advice:
        key = (id(node), name)
        adv = self.advice_cache.get(key)
        if adv is None:
            adv = core.advise(os.path.join(node.path, name), False)
            self.advice_cache[key] = adv
        return adv

    def _values_for(self, node: core.Node, parent: core.Node):
        frac = node.size / parent.size if parent and parent.size else 1.0
        if node is parent:
            frac = 1.0
        safe = self._advice_for(node).label if node.parent is not None else ""
        return (human_size(node.size), safe, f"{frac * 100:.1f}%", bar(frac),
                f"{node.file_total:,}", f"{node.dir_total:,}")

    def _insert_node(self, parent_iid, node: core.Node, parent: core.Node, index="end"):
        tags = []
        if node.denied_self:
            tags.append("denied")
        if node.is_link:
            tags.append("link")
        text = node.name + ("   (no access)" if node.denied_self else "") + \
            ("   (link, not followed)" if node.is_link else "")
        iid = self.tree.insert(parent_iid, index, text=text,
                               values=self._values_for(node, parent), tags=tags)
        self.items[iid] = node
        self.node_item[id(node)] = iid
        if node.children or node.files_count:
            self.tree.insert(iid, "end", text="…", tags=("placeholder",))
        return iid

    def _fill_children(self, iid):
        node = self.items.get(iid)
        if not isinstance(node, core.Node):
            return
        kids = self.tree.get_children(iid)
        if len(kids) == 1 and "placeholder" in self.tree.item(kids[0], "tags"):
            self.tree.delete(kids[0])
        elif kids:
            return
        entries = [(c.size, 0, c) for c in node.children]
        entries += [(s, 1, n) for s, n in node.largest_files()]
        entries.sort(key=lambda e: e[0], reverse=True)
        for size, kind, obj in entries:
            if kind == 0:
                self._insert_node(iid, obj, node)
            else:
                frac = size / node.size if node.size else 0
                fid = self.tree.insert(iid, "end", text="📄 " + obj,
                                       values=(human_size(size), self._file_advice(node, obj).label,
                                               f"{frac * 100:.1f}%", bar(frac), "", ""),
                                       tags=("file",))
                self.items[fid] = ("file", node, obj, size)
        n_other, b_other = node.other_files()
        if n_other > 0:
            frac = b_other / node.size if node.size else 0
            mid = self.tree.insert(iid, "end", text=f"({n_other:,} smaller files)",
                                   values=(human_size(b_other), "", f"{frac * 100:.1f}%", bar(frac), "", ""),
                                   tags=("more",))
            self.items[mid] = ("more", node)

    def _on_open(self, _e):
        iid = self.tree.focus()
        self._fill_children(iid)

    def _on_double(self, e):
        iid = self.tree.identify_row(e.y)
        it = self.items.get(iid)
        if isinstance(it, tuple) and it[0] == "file":
            core.open_in_explorer(os.path.join(it[1].path, it[2]))

    def _on_right_click(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            if iid not in self.tree.selection():
                self.tree.selection_set(iid)
            self.menu.tk_popup(e.x_root, e.y_root)

    def _row_details(self, iid):
        """(path, size, Advice or None) for a Folders-tab row."""
        it = self.items.get(iid)
        if isinstance(it, core.Node):
            if it.parent is None:
                return it.path, it.size, core.Advice(
                    core.UNKNOWN, "The folder you scanned.", "Select folders inside it to see advice.")
            return it.path, it.size, self._advice_for(it)
        if isinstance(it, tuple) and it[0] == "file":
            return os.path.join(it[1].path, it[2]), it[3], self._file_advice(it[1], it[2])
        if isinstance(it, tuple) and it[0] == "more":
            n_other, b_other = it[1].other_files()
            return (f"{it[1].path}  ({n_other:,} smaller files)", b_other,
                    core.Advice(core.UNKNOWN, "Many small files in this folder.",
                                "Open the folder in Explorer to look at them."))
        return None

    def _on_select(self, _e):
        sel = self.tree.selection()
        paths = self._selected_paths()
        if paths:
            total = sum(s for _, s, _ in paths)
            first = paths[0][0]
            extra = f"  (+{len(paths) - 1} more)" if len(paths) > 1 else ""
            self.status.set(f"Selected {human_size(total)}: {first}{extra}")
        if sel:
            d = self._row_details(sel[0])
            if d:
                text = core.describe_for_copy(*d)
                if len(sel) > 1:
                    text += f"\n(+{len(sel) - 1} more selected; Ctrl+C copies all of them)"
                self._set_text(self.f_details, text)

    def copy_details(self):
        blocks = []
        for iid in self.tree.selection():
            d = self._row_details(iid)
            if d:
                blocks.append(core.describe_for_copy(*d))
        self._to_clipboard("\n\n".join(blocks), f"Copied {len(blocks)} item(s)")
        return "break"

    def copy_all_folders(self):
        lines = ["Path\tSize\tSafe to delete?\tWhat it is\tIf deleted"]

        def walk(parent):
            for i in self.tree.get_children(parent):
                d = self._row_details(i)
                if d:
                    p, size, adv = d
                    lines.append(f"{p}\t{human_size(size)}\t{adv.label}\t{adv.what}\t{adv.happens}")
                if self.tree.item(i, "open"):
                    walk(i)
        walk("")
        self._to_clipboard("\n".join(lines), f"Copied {len(lines) - 1} rows (tab-separated, paste into Excel)")

    def _selected_paths(self):
        """[(path, size, item_id)] for the selected rows that can be acted on."""
        out = []
        for iid in self.tree.selection():
            it = self.items.get(iid)
            if isinstance(it, core.Node):
                out.append((it.path, it.size, iid))
            elif isinstance(it, tuple) and it[0] == "file":
                out.append((os.path.join(it[1].path, it[2]), it[3], iid))
        return out

    def open_selected(self):
        for p, _, _ in self._selected_paths()[:5]:
            core.open_in_explorer(p)

    def copy_selected(self):
        paths = [p for p, _, _ in self._selected_paths()]
        if paths:
            self._to_clipboard("\n".join(paths), "Copied path")

    # ------------------------------------------------------------ deleting
    def _confirm_delete(self, targets, permanent: bool):
        """targets: [(path, size, ref)]. Returns allowed subset or []."""
        allowed, blocked, warned, dont = [], [], [], []
        advice = {}
        for t in targets:
            level, reason = core.protection(t[0])
            is_dir = os.path.isdir(t[0]) if not isinstance(t[2], core.Node) else True
            if isinstance(self.items.get(t[2]), tuple):
                is_dir = False
            adv = core.advise(t[0], is_dir)
            advice[t[0]] = adv
            if level == core.BLOCK:
                blocked.append((t[0], reason, adv))
            else:
                allowed.append(t)
                if level == core.WARN:
                    warned.append(t[0])
                if adv.level == core.DONT:
                    dont.append(t[0])
        if blocked:
            lines = "\n".join(f"• {p}\n   ({r})\n   If deleted: {a.happens}" for p, r, a in blocked[:6])
            messagebox.showwarning(APP_NAME, "These are protected and will not be deleted, "
                                             "so Windows keeps working:\n\n" + lines)
        if not allowed:
            return []
        total = sum(t[1] for t in allowed)
        parts = []
        for t in allowed[:6]:
            a = advice[t[0]]
            parts.append(f"• {t[0]}  ({human_size(t[1])})\n   {a.label}: {a.happens}")
        names = "\n".join(parts)
        if len(allowed) > 6:
            names += f"\n… and {len(allowed) - 6} more"
        if permanent:
            msg = (f"PERMANENTLY delete {len(allowed)} item(s), {human_size(total)}?\n\n{names}\n\n"
                   "This cannot be undone. They will NOT go to the Recycle Bin.")
        else:
            msg = (f"Move {len(allowed)} item(s), {human_size(total)}, to the Recycle Bin?\n\n{names}\n\n"
                   "The space is only freed when you empty the Recycle Bin.")
        if warned:
            msg += ("\n\nCareful: some of these are inside AppData or ProgramData. "
                    "An app may stop working or lose settings if you delete its data.")
        risky = permanent or warned or any(advice[t[0]].level != core.SAFE for t in allowed)
        if not messagebox.askyesno(APP_NAME, msg, icon="warning" if risky else "question", default="no"):
            return []
        if dont:
            if not messagebox.askyesno(APP_NAME, "These are marked Don't delete:\n\n" +
                                       "\n".join(f"• {p}\n   {advice[p].happens}" for p in dont[:5]) +
                                       "\n\nDelete them anyway?", icon="warning", default="no"):
                return []
        if permanent and total > 10 * 1024 ** 3:
            if not messagebox.askyesno(APP_NAME, f"Last check: permanently delete {human_size(total)}?",
                                       icon="warning", default="no"):
                return []
        return allowed

    def delete_selected(self, permanent: bool):
        targets = self._selected_paths()
        if not targets:
            return
        if self.root_node and any(core.norm(t[0]) == core.norm(self.root_node.path) for t in targets):
            messagebox.showinfo(APP_NAME, "That is the folder you scanned. "
                                          "Select folders inside it to delete.")
            return
        targets = core.drop_nested(targets)
        allowed = self._confirm_delete(targets, permanent)
        if not allowed:
            return
        self._run_delete(allowed, permanent, source="tree")

    def _run_delete(self, allowed, permanent, source):
        self.status.set("Deleting…")
        self.configure(cursor="watch")

        def work():
            results = []
            for path, size, ref in allowed:
                self.q.put(("status", f"Deleting {path}…"))
                r = core.delete_permanently(path, size) if permanent else core.recycle(path, size)
                results.append((path, size, ref, r))
            self.q.put(("deleted", (results, permanent, source)))
        threading.Thread(target=work, daemon=True).start()

    def _after_delete(self, results, permanent, source):
        self.configure(cursor="")
        freed = 0
        failed = []
        for path, size, ref, r in results:
            if r.ok:
                freed += size
                self._remove_from_tree(path, ref, source)
            else:
                failed.append(f"• {path}\n   {r.message}" + (f"\n   {r.errors[0]}" if r.errors else ""))
        if permanent:
            msg = f"Freed {human_size(freed)}."
        else:
            msg = f"Moved {human_size(freed)} to the Recycle Bin. Empty the bin to free the space."
        self.status.set(msg)
        if self.root_node:
            self._update_summary(self.root_node.path, self.root_node)
        if failed:
            messagebox.showwarning(APP_NAME, msg + "\n\nCould not delete:\n" + "\n".join(failed[:8]))
        self._fill_dev_tab()

    def _remove_from_tree(self, path, ref, source):
        # find the node / file entry for this path
        node_iid = ref if source == "tree" else self.node_item.get(id(ref))
        it = self.items.get(node_iid) if node_iid else None
        if source != "tree" and isinstance(ref, core.Node):
            it = ref
        if isinstance(it, core.Node):
            node = it
            parent = node.parent
            core.detach(node)
            if node_iid and self.tree.exists(node_iid):
                self.tree.delete(node_iid)
            self.items.pop(node_iid, None)
            self._refresh_ancestors(parent)
        elif isinstance(it, tuple) and it[0] == "file":
            _, node, name, size = it
            node.top_files = [x for x in node.top_files if x[1] != name]
            node.files_count -= 1
            node.files_size -= size
            a = node
            while a is not None:
                a.size -= size
                a.file_total -= 1
                a = a.parent
            if self.tree.exists(node_iid):
                self.tree.delete(node_iid)
            self.items.pop(node_iid, None)
            self._refresh_ancestors(node)

    def _refresh_ancestors(self, node):
        while node is not None:
            iid = self.node_item.get(id(node))
            if iid and self.tree.exists(iid):
                self.tree.item(iid, values=self._values_for(node, node.parent or node))
            node = node.parent

    def empty_bin(self):
        if not core.IS_WINDOWS:
            messagebox.showinfo(APP_NAME, "Only available on Windows.")
            return
        info = core.recycle_bin_size()
        if info and info[1] == 0:
            messagebox.showinfo(APP_NAME, "The Recycle Bin is already empty.")
            return
        core.empty_recycle_bin()  # Windows asks for confirmation itself
        self.status.set("Recycle Bin emptied (if you confirmed).")
        if self.root_node:
            self._update_summary(self.root_node.path, self.root_node)
        self.check_culprits()

    # ------------------------------------------------------------ culprits
    def check_culprits(self):
        self.culprit_cancel.set()
        self.culprit_cancel = threading.Event()
        cancel = self.culprit_cancel
        self.ctree.delete(*self.ctree.get_children())
        self.culprits = []
        self.status.set("Checking common space users…")

        def work():
            core.measure_culprits(cancel=cancel, on_item=lambda c: self.q.put(("culprit", c)))
            if not cancel.is_set():
                self.q.put(("culprits_done", None))
        threading.Thread(target=work, daemon=True).start()

    def _show_culprit_row(self, c: core.Culprit):
        self.culprits.append(c)
        if c.size is None:
            size = "?"
        elif c.note == "not found":
            size = "—"
        else:
            size = human_size(c.size)
        tags = ("big",) if (c.size or 0) > 5 * 1024 ** 3 else ()
        iid = self.ctree.insert("", "end", text=c.title,
                                values=(size, core.culprit_advice(c).label, c.note), tags=tags)
        c._iid = iid  # type: ignore[attr-defined]
        self._resort_culprits()

    def _resort_culprits(self):
        by_iid = {getattr(c, "_iid", None): c for c in self.culprits}
        order = sorted(self.ctree.get_children(""), key=lambda i: -(by_iid[i].size or 0))
        for idx, iid in enumerate(order):
            self.ctree.move(iid, "", idx)

    def _selected_culprit(self):
        sel = self.ctree.selection()
        if not sel:
            return None
        for c in self.culprits:
            if getattr(c, "_iid", None) == sel[0]:
                return c
        return None

    def _culprit_text(self, c: core.Culprit) -> str:
        adv = core.culprit_advice(c)
        size = human_size(c.size) if c.size is not None else "?"
        where = ("\nFound at: " + "; ".join(c.found_paths[:4])) if c.found_paths else ""
        cmd = f"\nSafe way to reclaim it:\n{c.command}" if c.command else ""
        return (f"{c.title}\nSize: {size}" + (f" ({c.note})" if c.note else "") +
                f"\nSafe to delete? {adv.label}\nWhat it is: {c.explain}\n"
                f"If deleted: {adv.happens}{where}{cmd}")

    def _on_culprit_select(self, _e):
        c = self._selected_culprit()
        if not c:
            return
        adv = core.culprit_advice(c)
        self.c_title.configure(text=f"{c.title}  —  {human_size(c.size) if c.size is not None else '?'}"
                                    f"   ·   {adv.label}")
        where = ""
        if c.found_paths:
            where = "\nFound at: " + "; ".join(c.found_paths[:4])
        self._set_text(self.c_explain, f"{c.explain}\nIf deleted: {adv.happens}{where}")
        self._set_text(self.c_cmd, c.command or "(No command needed. Open the folder and delete what you "
                                                "don't need, or use the buttons below.)")
        self.c_open.configure(state="normal" if (c.can_open and c.found_paths) else "disabled")
        self.c_empty.configure(state="normal" if (c.can_empty and c.found_paths) else "disabled")
        self.c_show.configure(state="normal" if (c.found_paths and self.root_node) else "disabled")

    def _selected_culprits(self):
        sel = set(self.ctree.selection())
        return [c for c in self.culprits if getattr(c, "_iid", None) in sel]

    def copy_culprit(self):
        items = self._selected_culprits()
        self._to_clipboard("\n\n".join(self._culprit_text(c) for c in items),
                           f"Copied {len(items)} item(s)")
        return "break"

    def copy_all_culprits(self):
        by_iid = {getattr(c, "_iid", None): c for c in self.culprits}
        lines = ["What\tSize\tSafe to delete?\tIf deleted\tFound at\tSafe way to reclaim it"]
        for iid in self.ctree.get_children(""):
            c = by_iid.get(iid)
            if not c:
                continue
            adv = core.culprit_advice(c)
            size = human_size(c.size) if c.size is not None else "?"
            lines.append("\t".join([c.title, size, adv.label, adv.happens,
                                     "; ".join(c.found_paths[:3]) or c.note,
                                     c.command.replace("\n", " | ")]))
        self._to_clipboard("\n".join(lines), f"Copied {len(lines) - 1} rows (tab-separated)")

    def _on_culprit_right_click(self, e):
        iid = self.ctree.identify_row(e.y)
        if iid:
            if iid not in self.ctree.selection():
                self.ctree.selection_set(iid)
            self.cmenu.tk_popup(e.x_root, e.y_root)

    def copy_command(self):
        c = self._selected_culprit()
        if c and c.command:
            self._to_clipboard(c.command, "Command copied. Paste it into an admin terminal "
                                          "(Win+X > Terminal (Admin)). Copied")

    def open_culprit(self):
        c = self._selected_culprit()
        if c and c.found_paths:
            core.open_in_explorer(c.found_paths[0])

    def empty_culprit(self):
        c = self._selected_culprit()
        if not c or not c.can_empty:
            return
        folders = [p for p in c.found_paths if os.path.isdir(p)]
        if not folders:
            return
        if not messagebox.askyesno(APP_NAME, "Delete everything inside:\n\n" + "\n".join(folders) +
                                   f"\n\n({human_size(c.size)}). Files in use are skipped. "
                                   "This is permanent.", icon="warning", default="no"):
            return
        self.status.set("Emptying…")

        def work():
            freed = 0
            for f in folders:
                r = core.empty_folder_contents(f)
                freed += r.freed
            self.q.put(("status", f"Freed {human_size(freed)} from {c.title}."))
            self.after(0, self.check_culprits)
        threading.Thread(target=work, daemon=True).start()

    def show_culprit_in_tree(self):
        c = self._selected_culprit()
        if not c or not c.found_paths or not self.root_node:
            return
        target = core.norm(c.found_paths[0])
        if c.key in ("wsl", "hyperv"):
            target = core.norm(os.path.dirname(c.found_paths[0]))
        node = self.root_node
        if not target.startswith(core.norm(node.path)):
            messagebox.showinfo(APP_NAME, "That folder is not inside the last scan.")
            return
        iid = self.node_item[id(node)]
        while core.norm(node.path) != target:
            nxt = None
            for ch in node.children:
                np = core.norm(ch.path)
                if target == np or target.startswith(np + os.sep):
                    nxt = ch
                    break
            if nxt is None:
                break
            self._fill_children(iid)
            self.tree.item(iid, open=True)
            node = nxt
            iid = self.node_item.get(id(node))
            if iid is None:
                break
        if iid:
            self.nb.select(0)
            self.tree.selection_set(iid)
            self.tree.see(iid)

    # ------------------------------------------------------------ dev tab
    def _fill_dev_tab(self):
        self.dtree.delete(*self.dtree.get_children())
        self.dev_nodes.clear()
        if not self.root_node:
            return
        found = core.find_named_folders(self.root_node, core.DEV_FOLDER_NAMES)
        total = 0
        for n in found:
            if n.size < 1024 * 1024:
                continue
            iid = self.dtree.insert("", "end", values=(human_size(n.size),
                                                       self._advice_for(n).label, n.path))
            self.dev_nodes[iid] = n
            total += n.size
        self.dev_total.configure(text=f"{len(self.dev_nodes)} folders\n{human_size(total)} total")

    def _on_dev_select(self, _e):
        nodes = self._dev_selected()
        if nodes:
            text = core.describe_for_copy(nodes[0].path, nodes[0].size, self._advice_for(nodes[0]))
            if len(nodes) > 1:
                text += f"\n(+{len(nodes) - 1} more selected, {human_size(sum(n.size for n in nodes))} in all)"
            self._set_text(self.d_details, text)

    def copy_dev(self):
        nodes = self._dev_selected()
        self._to_clipboard("\n\n".join(core.describe_for_copy(n.path, n.size, self._advice_for(n))
                                         for n in nodes), f"Copied {len(nodes)} item(s)")
        return "break"

    def copy_all_dev(self):
        lines = ["Folder\tSize\tSafe to delete?\tIf deleted"]
        for iid in self.dtree.get_children(""):
            n = self.dev_nodes.get(iid)
            if n:
                a = self._advice_for(n)
                lines.append(f"{n.path}\t{human_size(n.size)}\t{a.label}\t{a.happens}")
        self._to_clipboard("\n".join(lines), f"Copied {len(lines) - 1} rows (tab-separated)")

    def _on_dev_right_click(self, e):
        iid = self.dtree.identify_row(e.y)
        if iid:
            if iid not in self.dtree.selection():
                self.dtree.selection_set(iid)
            self.dmenu.tk_popup(e.x_root, e.y_root)

    def _dev_selected(self):
        return [self.dev_nodes[i] for i in self.dtree.selection() if i in self.dev_nodes]

    def dev_open(self):
        for n in self._dev_selected()[:5]:
            core.open_in_explorer(n.path)

    def dev_delete(self, permanent):
        nodes = self._dev_selected()
        if not nodes:
            return
        allowed = self._confirm_delete(core.drop_nested([(n.path, n.size, n) for n in nodes]),
                                       permanent)
        if allowed:
            self._run_delete(allowed, permanent, source="dev")


def main():
    if core.IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    app = App()
    if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
        app.target.set(sys.argv[1])
        app.after(500, app.start_scan)
    app.mainloop()


if __name__ == "__main__":
    main()
