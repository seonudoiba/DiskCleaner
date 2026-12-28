//! Everything the page can call. The page calls window.pywebview.api.name(...args)
//! (see ui/bridge.js); that arrives here as call(name, args). Long jobs run on
//! their own thread and report back with events (emit).

use crate::cleanup::{self, CleanCategory, FileQuery};
use crate::fixes;
use crate::rules::{self, Prot, SAFE, UNKNOWN};
use crate::scan::{self, BigFile, Found, Stats, Tree};
use crate::security;
use crate::win;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub struct ScanData {
    pub tree: Tree,
    pub big: Vec<BigFile>,
}

#[derive(Default)]
pub struct App {
    data: RwLock<Option<ScanData>>,
    scanning: AtomicBool,
    scan_cancel: Mutex<Arc<AtomicBool>>,
    smart: Mutex<HashMap<String, CleanCategory>>,
    smart_run: AtomicU64,
    smart_cancel: Mutex<Arc<AtomicBool>>,
    dup_cancel: Mutex<Arc<AtomicBool>>,
    space_cancel: Mutex<Arc<AtomicBool>>,
    deleting: AtomicBool,
    sec_cancel: Mutex<Arc<AtomicBool>>,
    defender_cancel: Mutex<Arc<AtomicBool>>,
    defender_running: AtomicBool,
}

/// Cancel the job behind `slot` and give a fresh flag for the next one.
fn renew(slot: &Mutex<Arc<AtomicBool>>) -> Arc<AtomicBool> {
    let mut s = slot.lock().unwrap();
    s.store(true, Ordering::Relaxed);
    *s = Arc::new(AtomicBool::new(false));
    s.clone()
}

fn arg<'a>(args: &'a [Value], i: usize) -> &'a Value {
    args.get(i).unwrap_or(&Value::Null)
}

fn emit(h: &AppHandle, event: &str, data: Value) {
    let _ = h.emit("dc", json!({"event": event, "data": data}));
}

fn drive_info(d: &str) -> Option<Value> {
    win::drive_usage(d).map(|(total, used, free)| json!({"path": d, "total": total, "used": used, "free": free}))
}

pub fn drives() -> Value {
    Value::Array(win::list_drives().iter().filter_map(|d| drive_info(d)).collect())
}

fn link_advice() -> Value {
    json!({"level": SAFE, "label": "Link", "what": "A link (junction) to another folder. Not counted, not followed.",
           "happens": "Deleting removes only the link, not what it points to."})
}

/// Arena index <-> id the page uses (0 is never used as an id).
fn nid(i: usize) -> u64 {
    i as u64 + 1
}

fn tail_chars(s: &str, n: usize) -> String {
    let count = s.chars().count();
    s.chars().skip(count.saturating_sub(n)).collect()
}

/// Folders given for deletion, without those inside another one also given.
pub fn drop_nested(items: Vec<(String, u64)>) -> Vec<(String, u64)> {
    let mut sorted = items;
    sorted.sort_by_key(|(p, _)| rules::norm_win(p).len());
    let mut kept: Vec<(String, u64)> = vec![];
    for (p, s) in sorted {
        let n = rules::norm_win(&p);
        if !kept.iter().any(|(k, _)| rules::inside(&n, &rules::norm_win(k))) {
            kept.push((p, s));
        }
    }
    kept
}

impl App {
    fn summary(d: &ScanData) -> Value {
        let r = d.tree.root();
        let info = drive_info(&r.path).unwrap_or(json!({}));
        let drive = format!("{}\\", &r.path.chars().take(2).collect::<String>());
        let is_root = rules::same_path(&r.path, &drive);
        let used = info.get("used").and_then(|v| v.as_u64()).unwrap_or(0);
        json!({"id": nid(0), "path": r.path, "size": r.size, "files": r.file_total, "folders": r.dir_total,
               "errors": r.errors, "cloud": r.cloud_bytes, "drive": info, "isDriveRoot": is_root,
               "hidden": if is_root { used.saturating_sub(r.size) } else { 0 }, "bigCount": d.big.len()})
    }

    fn alive(t: &Tree, mut i: usize) -> bool {
        if i >= t.nodes.len() {
            return false;
        }
        while i != 0 {
            let n = &t.nodes[i];
            match n.parent {
                Some(p) if !n.removed => i = p,
                _ => return false,
            }
        }
        true
    }

    fn node_json(t: &Tree, i: usize, parent_size: u64, depth: u32) -> Value {
        let n = &t.nodes[i];
        let mut d = json!({"id": nid(i), "kind": if n.is_link { "link" } else { "dir" }, "name": n.name, "path": n.path,
                           "size": n.size, "files": n.file_total, "folders": n.dir_total, "denied": n.denied_self,
                           "mtime": n.mtime, "pct": if parent_size > 0 { n.size as f64 / parent_size as f64 } else { 0.0 }});
        if depth > 0 && !n.children.is_empty() && !n.is_link {
            d["kids"] = Value::Array(Self::kids(t, i, depth - 1, 24, false));
        }
        d
    }

    fn kids(t: &Tree, i: usize, depth: u32, limit: usize, advice: bool) -> Vec<Value> {
        let node = &t.nodes[i];
        // (size, is_file, child index or file name)
        let mut entries: Vec<(u64, Option<usize>, &str)> = node.children.iter().map(|&c| (t.nodes[c].size, Some(c), "")).collect();
        entries.extend(node.top_files.iter().map(|(s, name)| (*s, None, name.as_str())));
        entries.sort_by(|a, b| b.0.cmp(&a.0));
        let pct = |s: u64| if node.size > 0 { s as f64 / node.size as f64 } else { 0.0 };
        let mut out = vec![];
        let mut shown = 0u64;
        for &(size, child, name) in entries.iter().take(limit) {
            let d = match child {
                Some(c) => {
                    let mut d = Self::node_json(t, c, node.size, depth);
                    if advice {
                        d["advice"] = if t.nodes[c].is_link { link_advice() } else { rules::advice_json(&t.nodes[c].path, true) };
                    }
                    d
                }
                None => {
                    let p = rules::join(&node.path, name);
                    let mut d = json!({"kind": "file", "name": name, "path": p, "size": size, "pct": pct(size),
                                       "type": cleanup::file_type(name)});
                    if advice {
                        d["advice"] = rules::advice_json(&p, false);
                    }
                    d
                }
            };
            shown += size;
            out.push(d);
        }
        let rest = node.size.saturating_sub(shown);
        let hidden = entries.len().saturating_sub(limit) as u64 + t.other_files(i).0;
        if rest > 0 && hidden > 0 {
            out.push(json!({"kind": "other", "name": format!("{} smaller items", thousands(hidden)), "path": node.path,
                            "size": rest, "pct": pct(rest),
                            "advice": {"level": UNKNOWN, "label": "", "what": "Many small files in this folder.",
                                       "happens": "Open the folder in Explorer to look at them."}}));
        }
        out
    }

    fn forget(&self, path: &str, size: u64) {
        let mut g = self.data.write().unwrap();
        let Some(d) = g.as_mut() else { return };
        let key = rules::norm_win(path);
        d.big.retain(|b| !rules::inside(&rules::norm_win(&b.path), &key));
        match d.tree.find(path) {
            Some(Found::Dir(i)) if i != 0 => d.tree.detach(i),
            Some(Found::File(i, name)) => d.tree.remove_file(i, &name, size),
            _ => {}
        }
    }

    /// Handle one call from the page.
    pub fn call(self: &Arc<Self>, h: &AppHandle, method: &str, args: &[Value]) -> Result<Value, String> {
        match method {
            "init" => {
                let scanned = self.data.read().unwrap().as_ref().map(Self::summary);
                Ok(json!({"admin": win::is_admin(), "windows": true, "drives": drives(),
                          "systemDrive": format!("{}\\", rules::Env::system().system_drive()),
                          "version": VERSION, "scanned": scanned}))
            }
            "log_error" => {
                log_error(arg(args, 0).as_str().map(String::from).unwrap_or_else(|| arg(args, 0).to_string()).as_str());
                Ok(Value::Null)
            }
            "drives" => Ok(drives()),
            "restart_admin" => {
                if win::relaunch_as_admin() {
                    let h = h.clone();
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_millis(300));
                        h.exit(0);
                    });
                    Ok(json!(true))
                } else {
                    Ok(json!(false))
                }
            }
            "open_path" => {
                let p = arg(args, 0).as_str().unwrap_or("");
                if !p.is_empty() && std::fs::symlink_metadata(p).is_ok() {
                    win::open_in_explorer(p);
                    Ok(json!(true))
                } else {
                    Ok(json!(false))
                }
            }
            "open_uri" => {
                let u = arg(args, 0).as_str().unwrap_or("");
                if u.starts_with("ms-settings:") || u.starts_with("windowsdefender:") || u == "cleanmgr.exe" || u == "taskschd.msc" {
                    win::shell_open(u);
                }
                Ok(Value::Null)
            }
            "pick_folder" => {
                let mut dlg = rfd::FileDialog::new();
                if let Some(w) = h.get_webview_window("main") {
                    dlg = dlg.set_parent(&w);
                }
                Ok(dlg.pick_folder().map(|p| json!(p.to_string_lossy())).unwrap_or(Value::Null))
            }
            "start_scan" => self.start_scan(h, arg(args, 0).as_str().unwrap_or("").trim()),
            "cancel_scan" => {
                self.scan_cancel.lock().unwrap().store(true, Ordering::Relaxed);
                Ok(json!(true))
            }
            "children" => {
                let g = self.data.read().unwrap();
                let Some(d) = g.as_ref() else { return Ok(Value::Null) };
                let t = &d.tree;
                let depth = arg(args, 1).as_u64().unwrap_or(1) as u32;
                let mut i = arg(args, 0).as_u64().filter(|&x| x > 0).map(|x| x as usize - 1).unwrap_or(0);
                if !Self::alive(t, i) {
                    i = 0; // it was deleted
                }
                let mut crumbs = vec![];
                let mut a = Some(i);
                while let Some(k) = a {
                    let n = &t.nodes[k];
                    crumbs.push(json!({"id": nid(k), "name": if n.parent.is_some() { &n.name } else { &n.path }}));
                    a = n.parent;
                }
                crumbs.reverse();
                let n = &t.nodes[i];
                let psize = n.parent.map(|p| t.nodes[p].size).unwrap_or(n.size);
                let mut me = Self::node_json(t, i, psize, 0);
                me["advice"] = if n.parent.is_some() { rules::advice_json(&n.path, true) } else {
                    json!({"level": UNKNOWN, "label": "", "what": "The folder you scanned.", "happens": "Select something inside it."})
                };
                Ok(json!({"node": me, "crumbs": crumbs, "items": Self::kids(t, i, depth, 300, true), "summary": Self::summary(d)}))
            }
            "locate" => {
                let g = self.data.read().unwrap();
                let Some(d) = g.as_ref() else { return Ok(Value::Null) };
                Ok(match d.tree.find(arg(args, 0).as_str().unwrap_or("")) {
                    Some(Found::Dir(i)) | Some(Found::File(i, _)) => json!(nid(i)),
                    None => Value::Null,
                })
            }
            "preview_delete" => {
                let paths: Vec<String> = serde_json::from_value(arg(args, 0).clone()).unwrap_or_default();
                Ok(Value::Array(paths.iter().map(|p| {
                    let (lvl, reason) = rules::protection(p);
                    let is_dir = std::fs::metadata(p).map(|m| m.is_dir()).unwrap_or(false);
                    json!({"path": p, "blocked": lvl == Prot::Block, "reason": reason, "warn": lvl == Prot::Warn,
                           "advice": rules::advice_json(p, is_dir), "isDir": is_dir})
                }).collect()))
            }
            "delete" => self.delete(h, arg(args, 0), arg(args, 1).as_bool().unwrap_or(false)),
            "smart_measure" => Ok(self.smart_measure(h)),
            "smart_clean" => {
                let keys: Vec<String> = serde_json::from_value(arg(args, 0).clone()).unwrap_or_default();
                self.smart_clean(h, keys);
                Ok(json!(true))
            }
            "query_files" => {
                let g = self.data.read().unwrap();
                let Some(d) = g.as_ref() else { return Ok(Value::Null) };
                let q = FileQuery {
                    min_size: arg(args, 0).as_f64().unwrap_or(100.0 * 1024.0 * 1024.0) as u64,
                    older_than_days: arg(args, 1).as_f64().unwrap_or(0.0),
                    types: serde_json::from_value(arg(args, 2).clone()).unwrap_or_default(),
                    text: arg(args, 3).as_str().unwrap_or("").to_string(),
                    limit: 1000,
                    include_system: false,
                };
                Ok(Value::Array(cleanup::query_files(&d.big, &q).into_iter().map(|f| json!({
                    "path": f.path, "name": f.name, "size": f.size, "mtime": f.mtime, "type": cleanup::file_type(&f.name),
                    "folder": rules::parent_dir(&f.path), "advice": rules::advice_json(&f.path, false)})).collect()))
            }
            "dev_folders" => {
                let g = self.data.read().unwrap();
                let Some(d) = g.as_ref() else { return Ok(Value::Null) };
                let t = &d.tree;
                Ok(Value::Array(cleanup::dev_folders(t, 1024 * 1024).into_iter().map(|i| {
                    let n = &t.nodes[i];
                    json!({"path": n.path, "name": n.name, "size": n.size, "files": n.file_total,
                           "project": n.parent.map(|p| t.nodes[p].path.clone()).unwrap_or_default(),
                           "lastUsed": cleanup::project_last_used(t, i), "advice": rules::advice_json(&n.path, true)})
                }).collect()))
            }
            "find_duplicates" => Ok(json!(self.find_duplicates(h))),
            "cancel_duplicates" => {
                self.dup_cancel.lock().unwrap().store(true, Ordering::Relaxed);
                Ok(Value::Null)
            }
            "fixes" => Ok(Value::Array(fixes::system_fixes_cached(arg(args, 0).as_bool().unwrap_or(false)).iter().map(|f| f.to_json()).collect())),
            "run_fix" => {
                let (fk, ak) = (arg(args, 0).as_str().unwrap_or("").to_string(), arg(args, 1).as_str().unwrap_or("").to_string());
                let h = h.clone();
                std::thread::spawn(move || {
                    let (ok, out) = fixes::run_fix(&fk, &ak);
                    let list: Vec<Value> = fixes::system_fixes_cached(true).iter().map(|f| f.to_json()).collect();
                    emit(&h, "fix_done", json!({"fix": fk, "action": ak, "ok": ok, "output": tail_chars(out.trim(), 6000),
                                               "fixes": list, "drives": drives()}));
                });
                Ok(json!(true))
            }
            "space_report" => {
                let cancel = renew(&self.space_cancel);
                let h = h.clone();
                std::thread::spawn(move || {
                    rules::measure_culprits(&cancel, |c| {
                        if cancel.load(Ordering::Relaxed) {
                            return;
                        }
                        emit(&h, "space_item", json!({"key": c.key, "title": c.title, "explain": c.explain, "size": c.size,
                            "note": c.note, "command": c.command, "paths": c.found_paths.iter().take(6).collect::<Vec<_>>(),
                            "canOpen": c.can_open, "advice": rules::culprit_advice(c.key).to_json()}));
                    });
                    if !cancel.load(Ordering::Relaxed) {
                        emit(&h, "space_done", Value::Null);
                    }
                });
                Ok(json!(true))
            }
            "security_check" => {
                let cancel = renew(&self.sec_cancel);
                let h1 = h.clone();
                std::thread::spawn(move || emit(&h1, "sec_defender", security::defender_status()));
                let (h2, c2) = (h.clone(), cancel.clone());
                std::thread::spawn(move || {
                    let items = security::check_files(&c2);
                    if !c2.load(Ordering::Relaxed) {
                        emit(&h2, "sec_files", json!({"items": items}));
                    }
                });
                let h3 = h.clone();
                std::thread::spawn(move || {
                    let r = security::check_startup();
                    if !cancel.load(Ordering::Relaxed) {
                        emit(&h3, "sec_startup", match r { Ok(items) => json!({"items": items}), Err(e) => json!({"error": e}) });
                    }
                });
                Ok(json!(true))
            }
            "defender_status" => {
                let h = h.clone();
                std::thread::spawn(move || emit(&h, "sec_defender", security::defender_status()));
                Ok(json!(true))
            }
            "defender_scan" => {
                if self.defender_running.swap(true, Ordering::SeqCst) {
                    return Ok(json!(false));
                }
                let target = arg(args, 0).as_str().map(String::from).filter(|p| !p.is_empty());
                let cancel = renew(&self.defender_cancel);
                let (me, h) = (self.clone(), h.clone());
                std::thread::spawn(move || {
                    let r = security::defender_scan(target.as_deref(), &cancel);
                    me.defender_running.store(false, Ordering::SeqCst);
                    emit(&h, "defender_scan_done", json!({"path": target, "ok": r.ok, "code": r.code, "threats": r.threats,
                        "output": tail_chars(&r.output, 4000), "cancelled": r.cancelled}));
                    emit(&h, "sec_defender", security::defender_status());
                });
                Ok(json!(true))
            }
            "cancel_defender_scan" => {
                self.defender_cancel.lock().unwrap().store(true, Ordering::Relaxed);
                Ok(Value::Null)
            }
            _ => Err(format!("Unknown action: {method}")),
        }
    }

    fn start_scan(self: &Arc<Self>, h: &AppHandle, path: &str) -> Result<Value, String> {
        if !std::fs::metadata(path).map(|m| m.is_dir()).unwrap_or(false) {
            return Ok(json!({"error": format!("Folder not found: {path}")}));
        }
        if self.scanning.swap(true, Ordering::SeqCst) {
            return Ok(json!({"error": "A scan is already running."}));
        }
        let cancel = renew(&self.scan_cancel);
        let stats = Arc::new(Stats::default());
        let started = Instant::now();
        let done = Arc::new(AtomicBool::new(false));
        {
            let (h, stats, done) = (h.clone(), stats.clone(), done.clone());
            std::thread::spawn(move || {
                while !done.load(Ordering::Relaxed) {
                    let current = stats.current.lock().map(|c| c.clone()).unwrap_or_default();
                    emit(&h, "scan_progress", json!({"files": stats.files.load(Ordering::Relaxed),
                        "folders": stats.folders.load(Ordering::Relaxed), "bytes": stats.bytes.load(Ordering::Relaxed),
                        "current": current, "elapsed": started.elapsed().as_secs_f64()}));
                    std::thread::sleep(Duration::from_millis(250));
                }
            });
        }
        let (me, h, path) = (self.clone(), h.clone(), path.to_string());
        std::thread::spawn(move || {
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| scan::scan(&path, &cancel, &stats)));
            done.store(true, Ordering::Relaxed);
            match result {
                Ok((tree, big)) => {
                    let mut s = {
                        let mut g = me.data.write().unwrap();
                        *g = Some(ScanData { tree, big });
                        Self::summary(g.as_ref().unwrap())
                    };
                    s["cancelled"] = json!(cancel.load(Ordering::Relaxed));
                    s["elapsed"] = json!(started.elapsed().as_secs_f64());
                    me.scanning.store(false, Ordering::SeqCst);
                    emit(&h, "scan_done", s);
                }
                Err(_) => {
                    me.scanning.store(false, Ordering::SeqCst);
                    emit(&h, "scan_error", json!("The scan stopped because of an internal error."));
                }
            }
        });
        Ok(json!({"ok": true}))
    }

    fn delete(&self, h: &AppHandle, items: &Value, permanent: bool) -> Result<Value, String> {
        if self.deleting.swap(true, Ordering::SeqCst) {
            return Ok(json!({"error": "Already deleting."}));
        }
        struct Reset<'a>(&'a AtomicBool);
        impl Drop for Reset<'_> {
            fn drop(&mut self) { self.0.store(false, Ordering::SeqCst); }
        }
        let _reset = Reset(&self.deleting);
        let list: Vec<(String, u64)> = items.as_array().map(|a| a.iter().filter_map(|i| {
            let p = i.get("path")?.as_str()?.to_string();
            Some((p, i.get("size").and_then(|s| s.as_f64()).unwrap_or(0.0) as u64))
        }).collect()).unwrap_or_default();
        let targets = drop_nested(list);
        let scan_root = self.data.read().unwrap().as_ref().map(|d| d.tree.root().path.clone());
        let (mut freed, mut done, mut failed) = (0u64, vec![], vec![]);
        for (n, (path, size)) in targets.iter().enumerate() {
            if scan_root.as_deref().is_some_and(|r| rules::same_path(r, path)) {
                failed.push(json!({"path": path, "message": "That is the folder you scanned."}));
                continue;
            }
            let (lvl, reason) = rules::protection(path);
            if lvl == Prot::Block {
                failed.push(json!({"path": path, "message": format!("Protected: {reason}.")}));
                continue;
            }
            emit(h, "delete_progress", json!({"done": n, "total": targets.len(), "path": path}));
            let r = if permanent { rules::delete_permanently(path) } else { rules::recycle(path) };
            if r.ok {
                freed += size;
                done.push(path.clone());
                self.forget(path, *size);
            } else {
                failed.push(json!({"path": path, "message": r.message, "detail": r.errors.first().cloned().unwrap_or_default()}));
            }
        }
        let summary = self.data.read().unwrap().as_ref().map(Self::summary);
        Ok(json!({"freed": freed, "deleted": done, "failed": failed, "permanent": permanent, "summary": summary}))
    }

    fn smart_measure(self: &Arc<Self>, h: &AppHandle) -> Value {
        let cancel = renew(&self.smart_cancel);
        let mut cats = cleanup::clean_categories(rules::Env::system());
        cleanup::dedupe_roots(&mut cats);
        *self.smart.lock().unwrap() = cats.iter().map(|c| (c.key.clone(), c.clone())).collect();
        let run = self.smart_run.fetch_add(1, Ordering::SeqCst) + 1;
        let admin = win::is_admin();
        let item = move |c: &CleanCategory, measuring: bool| {
            let mut v = c.to_json();
            v["measuring"] = json!(measuring);
            v["locked"] = json!(c.admin && !admin);
            v["run"] = json!(run);
            v
        };
        let listing: Vec<Value> = cats.iter().map(|c| item(c, true)).collect();
        let (me, h) = (self.clone(), h.clone());
        std::thread::spawn(move || {
            let pool = rayon::ThreadPoolBuilder::new().num_threads(4).build().unwrap();
            pool.install(|| {
                use rayon::prelude::*;
                cats.par_iter_mut().for_each(|c| {
                    if cancel.load(Ordering::Relaxed) {
                        return;
                    }
                    {
                        let g = me.data.read().unwrap();
                        let tree = g.as_ref().map(|d| &d.tree);
                        if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| cleanup::measure_category(c, Some(&cancel), tree))).is_err() {
                            c.status = "Could not measure it.".into();
                        }
                    }
                    if !cancel.load(Ordering::Relaxed) {
                        emit(&h, "smart_item", item(c, false));
                    }
                });
            });
            if !cancel.load(Ordering::Relaxed) {
                emit(&h, "smart_done", Value::Null);
            }
        });
        Value::Array(listing)
    }

    fn smart_clean(self: &Arc<Self>, h: &AppHandle, keys: Vec<String>) {
        let admin = win::is_admin();
        let cats: Vec<CleanCategory> = {
            let s = self.smart.lock().unwrap();
            keys.iter().filter_map(|k| s.get(k)).filter(|c| admin || !c.admin).cloned().collect()
        };
        let (me, h) = (self.clone(), h.clone());
        std::thread::spawn(move || {
            let never = AtomicBool::new(false);
            let (mut results, mut total) = (vec![], 0u64);
            for (i, c) in cats.iter().enumerate() {
                emit(&h, "clean_progress", json!({"key": c.key, "title": c.title, "index": i, "count": cats.len()}));
                let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    if c.special == "devdeps" {
                        let mut g = me.data.write().unwrap();
                        cleanup::clean_category(c, &never, g.as_mut().map(|d| &mut d.tree), |_| {})
                    } else {
                        cleanup::clean_category(c, &never, None, |_| {})
                    }
                }));
                let v = match r {
                    Ok(r) => {
                        total += r.freed;
                        json!({"freed": r.freed, "deleted": r.deleted, "skipped": r.skipped, "key": c.key, "title": c.title})
                    }
                    Err(_) => json!({"freed": 0, "deleted": 0, "skipped": 0, "error": "Something went wrong while cleaning this.",
                                     "key": c.key, "title": c.title}),
                };
                results.push(v);
            }
            if cats.iter().any(|c| c.special == "devdeps") {
                // deleted folders are gone from the big-file list too
                let mut g = me.data.write().unwrap();
                if let Some(d) = g.as_mut() {
                    let t = &d.tree;
                    d.big.retain(|b| Self::alive(t, b.node));
                }
            }
            emit(&h, "clean_done", json!({"results": results, "freed": total, "drives": drives()}));
        });
    }

    fn find_duplicates(self: &Arc<Self>, h: &AppHandle) -> bool {
        let cancel = renew(&self.dup_cancel);
        let files = match self.data.read().unwrap().as_ref() {
            Some(d) => d.big.clone(),
            None => return false,
        };
        let h = h.clone();
        std::thread::spawn(move || {
            let mut last = Instant::now() - Duration::from_secs(1);
            let groups = cleanup::find_duplicates(&files, 1024 * 1024, &cancel, true, |done, total| {
                if last.elapsed() > Duration::from_millis(100) || done == total {
                    last = Instant::now();
                    emit(&h, "dup_progress", json!({"done": done, "total": total}));
                }
            });
            if cancel.load(Ordering::Relaxed) {
                return;
            }
            let out: Vec<Value> = groups.into_iter().map(|mut g| {
                g.sort_by(|a, b| files[*a].mtime.total_cmp(&files[*b].mtime));
                let size = files[g[0]].size;
                json!({"size": size, "wasted": size * (g.len() as u64 - 1), "files": g.iter().map(|&i| {
                    let f = &files[i];
                    json!({"path": f.path, "name": f.name, "mtime": f.mtime, "folder": rules::parent_dir(&f.path),
                           "type": cleanup::file_type(&f.name)})
                }).collect::<Vec<_>>()})
            }).collect();
            emit(&h, "dup_done", Value::Array(out));
        });
        true
    }
}

fn thousands(n: u64) -> String {
    let s = n.to_string();
    let mut out = String::new();
    for (i, ch) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

pub fn app_dir() -> std::path::PathBuf {
    let base = std::env::var_os("LOCALAPPDATA").map(std::path::PathBuf::from).unwrap_or_else(std::env::temp_dir);
    base.join("DiskCleaner")
}

/// UTC "YYYY-MM-DD HH:MM:SS" without a date library.
fn timestamp() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0) as i64;
    let (days, rem) = (secs.div_euclid(86400), secs.rem_euclid(86400));
    // civil-from-days (Howard Hinnant)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + if m <= 2 { 1 } else { 0 };
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02} UTC", rem / 3600, rem % 3600 / 60, rem % 60)
}

/// Errors from the page, kept in %LOCALAPPDATA%\DiskCleaner\errors.log.
pub fn log_error(message: &str) {
    use std::io::Write;
    let dir = app_dir();
    let _ = std::fs::create_dir_all(&dir);
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(dir.join("errors.log")) {
        let msg: String = message.chars().take(4000).collect();
        let _ = writeln!(f, "{} {msg}", timestamp());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nested_items_dropped() {
        let r = drop_nested(vec![(r"C:\a\b".into(), 1), (r"C:\a".into(), 2), (r"C:\ab".into(), 3)]);
        let paths: Vec<_> = r.iter().map(|x| x.0.as_str()).collect();
        assert_eq!(paths, vec![r"C:\a", r"C:\ab"]);
    }

    #[test]
    fn helpers() {
        assert_eq!(thousands(1234567), "1,234,567");
        assert_eq!(thousands(12), "12");
        assert_eq!(tail_chars("héllo", 3), "llo");
        assert!(timestamp().starts_with("20"));
    }
}
