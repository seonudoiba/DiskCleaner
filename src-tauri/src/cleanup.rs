//! Smart Clean (a fixed, vetted list of junk locations), the big-file query,
//! dependency folders and the duplicate finder.

use crate::rules::{self, Env, Prot, CLOUD_ONLY_MASK};
use crate::scan::{secs, BigFile, Tree};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::os::windows::fs::MetadataExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::SystemTime;

pub const DAY: f64 = 86400.0;

pub fn now() -> f64 {
    secs(Ok(SystemTime::now()))
}

#[derive(Clone, Debug, Default)]
pub struct CleanCategory {
    pub key: String,
    pub title: String,
    pub explain: String,
    pub group: &'static str, // system | browser | apps | dev
    pub roots: Vec<String>,
    pub patterns: Vec<String>, // lower-case globs, e.g. thumbcache_*.db
    pub recursive: bool,
    pub min_age_days: f64,
    pub default: bool,
    pub admin: bool,
    pub special: &'static str, // recycle | delivery | devdeps
    pub note: String,
    pub size: u64,
    pub count: u64,
    pub found: Vec<String>,
    pub status: String,
}

impl CleanCategory {
    fn new(key: &str, title: &str, explain: &str, group: &'static str, roots: Vec<String>) -> Self {
        CleanCategory { key: key.into(), title: title.into(), explain: explain.into(), group, roots,
                        recursive: true, default: true, ..Default::default() }
    }
    fn age(mut self, days: f64) -> Self { self.min_age_days = days; self }
    fn admin(mut self) -> Self { self.admin = true; self }
    fn off(mut self) -> Self { self.default = false; self }
    fn note(mut self, n: &str) -> Self { self.note = n.into(); self }
    fn special(mut self, s: &'static str) -> Self { self.special = s; self }

    pub fn to_json(&self) -> Value {
        json!({"key": self.key, "title": self.title, "explain": self.explain, "group": self.group,
               "default": self.default, "admin": self.admin, "note": self.note, "size": self.size,
               "count": self.count, "found": self.found.iter().take(50).collect::<Vec<_>>(),
               "status": self.status})
    }
}

fn j(a: &str, b: &str) -> String {
    rules::join(a, b)
}

fn list_dir(d: &str) -> Vec<String> {
    fs::read_dir(d).map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().to_string()).collect())
        .unwrap_or_default()
}

fn is_dir(p: &str) -> bool {
    fs::metadata(p).map(|m| m.is_dir()).unwrap_or(false)
}

fn chromium_caches(user_data: &str) -> Vec<String> {
    let mut out = vec![];
    if !is_dir(user_data) {
        return out;
    }
    let mut profiles: Vec<String> = ["Default", "Guest Profile", "System Profile"].iter().map(|s| s.to_string()).collect();
    profiles.extend(list_dir(user_data).into_iter().filter(|d| d.starts_with("Profile ")));
    for prof in profiles {
        let base = j(user_data, &prof);
        if !is_dir(&base) {
            continue;
        }
        for sub in ["Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
                    "Service Worker\\ScriptCache"] {
            out.push(j(&base, sub));
        }
    }
    for sub in ["ShaderCache", "GrShaderCache", "GraphiteDawnCache"] {
        out.push(j(user_data, sub));
    }
    out
}

fn electron_caches(app_dir: &str) -> Vec<String> {
    ["Cache", "Code Cache", "GPUCache", "DawnCache"].iter().map(|s| j(app_dir, s)).collect()
}

/// The Smart Clean list for this PC.
pub fn clean_categories(env: &Env) -> Vec<CleanCategory> {
    let l = env.or("LOCALAPPDATA", "");
    let a = env.or("APPDATA", "");
    let u = env.or("USERPROFILE", "");
    let w = env.or("SystemRoot", r"C:\Windows");
    let pd = env.or("ProgramData", r"C:\ProgramData");
    let temp = env.get("TEMP").map(String::from).unwrap_or_else(|| j(&l, "Temp"));
    let mut cats = vec![
        CleanCategory::new("temp", "Temporary files",
            "Files apps and installers leave in your temp folder. Files changed in the last 24 hours and files in use are kept.",
            "system", vec![temp]).age(1.0),
        CleanCategory::new("wintemp", "Windows temporary files", "Temporary files Windows and services leave behind.",
            "system", vec![j(&w, "Temp")]).age(1.0).admin(),
        CleanCategory::new("wu", "Windows Update downloads",
            "Update files Windows already installed. Windows downloads them again if it ever needs them.",
            "system", vec![j(&w, r"SoftwareDistribution\Download")]).age(1.0).admin(),
        CleanCategory::new("delivery", "Delivery Optimization files", "Update files Windows keeps to share with other PCs.",
            "system", vec![j(&w, r"ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization\Cache"),
                           j(&w, r"SoftwareDistribution\DeliveryOptimization")]).admin().special("delivery"),
        CleanCategory::new("dumps", "Crash dumps and error reports",
            "Memory dumps and reports saved when apps or Windows crashed. Only useful for troubleshooting an old crash.",
            "system", vec![j(&l, "CrashDumps"), j(&pd, r"Microsoft\Windows\WER\ReportArchive"),
                           j(&pd, r"Microsoft\Windows\WER\ReportQueue"), j(&l, r"Microsoft\Windows\WER\ReportArchive"),
                           j(&l, r"Microsoft\Windows\WER\ReportQueue"), j(&w, "Minidump"), j(&w, "LiveKernelReports"),
                           j(&w, "MEMORY.DMP")]).note("Some of these need admin."),
        {
            let mut c = CleanCategory::new("thumbs", "Thumbnail cache",
                "Picture and video previews Explorer saved. Windows makes them again as you browse folders.",
                "system", vec![j(&l, r"Microsoft\Windows\Explorer")]);
            c.patterns = vec!["thumbcache_*.db".into()];
            c.recursive = false;
            c
        },
        CleanCategory::new("shaders", "Graphics shader caches",
            "DirectX and graphics driver caches. Games may stutter briefly the first time while they are rebuilt.",
            "system", ["D3DSCache", r"NVIDIA\DXCache", r"NVIDIA\GLCache", r"AMD\DxCache", r"AMD\DxcCache", r"AMD\GLCache",
                       r"Intel\ShaderCache"].iter().map(|s| j(&l, s)).collect()),
        CleanCategory::new("recycle", "Recycle Bin", "Things you already deleted. They are gone for good once it is emptied.",
            "system", vec![]).off().special("recycle"),
    ];
    for (key, name, ud) in [("chrome", "Google Chrome", r"Google\Chrome\User Data"), ("edge", "Microsoft Edge", r"Microsoft\Edge\User Data"),
                            ("brave", "Brave", r"BraveSoftware\Brave-Browser\User Data"), ("vivaldi", "Vivaldi", r"Vivaldi\User Data")] {
        let ud = j(&l, ud);
        if is_dir(&ud) {
            cats.push(CleanCategory::new(&format!("br_{key}"), &format!("{name} cache"),
                "Saved copies of web pages and images. Your history, passwords, cookies and sign-ins are not touched. Pages load a bit slower once.",
                "browser", chromium_caches(&ud)).note(&format!("Close {name} to clean all of it.")));
        }
    }
    let ff = j(&l, r"Mozilla\Firefox\Profiles");
    if is_dir(&ff) {
        let profs = list_dir(&ff);
        let mut roots: Vec<String> = profs.iter().map(|d| j(&j(&ff, d), "cache2")).collect();
        roots.extend(profs.iter().map(|d| j(&j(&ff, d), "startupCache")));
        cats.push(CleanCategory::new("br_firefox", "Firefox cache",
            "Saved copies of web pages and images. Your history, passwords and sign-ins are not touched.",
            "browser", roots).note("Close Firefox to clean all of it."));
    }
    let opera = j(&l, r"Opera Software\Opera Stable");
    if is_dir(&opera) {
        let mut roots = electron_caches(&opera);
        roots.extend(electron_caches(&j(&opera, "Default")));
        cats.push(CleanCategory::new("br_opera", "Opera cache", "Saved copies of web pages and images.", "browser", roots)
            .note("Close Opera to clean all of it."));
    }
    let mut apps = vec![];
    for folder in ["discord", "Slack", "Code", "Microsoft Teams", "Notion", "Figma", "Postman", "obsidian", "WhatsApp", "Zoom", "Spotify"] {
        let d = j(&a, folder);
        if is_dir(&d) {
            apps.extend(electron_caches(&d));
        }
    }
    let code = j(&a, "Code");
    if is_dir(&code) {
        apps.extend(["CachedData", "CachedExtensionVSIXs", "logs"].iter().map(|s| j(&code, s)));
    }
    if !apps.is_empty() {
        cats.push(CleanCategory::new("appcache", "App caches",
            "Caches of apps like Discord, Slack, VS Code and Teams. Your messages, files and settings are not touched.",
            "apps", apps).note("Close those apps to clean all of it."));
    }
    let mut dev: Vec<String> = ["npm-cache", r"Yarn\Cache", r"pip\Cache", r"NuGet\v3-cache", r"NuGet\plugins-cache", "Composer",
                                "go-build", r"Temp\chocolatey", r"uv\cache", r"pypoetry\Cache"].iter().map(|s| j(&l, s)).collect();
    dev.insert(1, j(&a, "npm-cache"));
    dev.push(j(&u, r".cargo\registry\cache"));
    cats.push(CleanCategory::new("devcache", "Developer package caches",
        "Downloaded packages kept by npm, Yarn, pip, NuGet, Composer, Go and Cargo. They download again the next time a project needs them.",
        "dev", dev).off().note("Re-downloading uses internet data."));
    cats.push(CleanCategory::new("devdeps", "Unused project dependencies",
        "node_modules, vendor, build and cache folders in projects you haven't touched for 3 months or more. Each comes back with npm install, composer install and similar.",
        "dev", vec![]).off().special("devdeps").note("Found by the last Disk Map scan."));
    cats
}

/// A folder is only cleaned once even if two categories list it.
pub fn dedupe_roots(cats: &mut [CleanCategory]) {
    let mut seen = HashSet::new();
    for c in cats.iter_mut() {
        c.roots.retain(|r| seen.insert(rules::norm_win(r)));
    }
}

/// Simple glob: `*` matches anything, `?` one character. Both lower case.
pub fn glob(pat: &str, name: &str) -> bool {
    let (p, n): (Vec<char>, Vec<char>) = (pat.chars().collect(), name.chars().collect());
    let (mut pi, mut ni, mut star, mut mark) = (0, 0, None, 0);
    while ni < n.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == n[ni]) {
            pi += 1;
            ni += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star = Some(pi);
            mark = ni;
            pi += 1;
        } else if let Some(s) = star {
            pi = s + 1;
            mark += 1;
            ni = mark;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

fn matches(patterns: &[String], name: &str) -> bool {
    patterns.is_empty() || patterns.iter().any(|p| glob(p, &name.to_lowercase()))
}

pub struct WalkedFile {
    pub path: String,
    pub size: u64,
    pub mtime: f64,
}

/// Files under `root` (or root itself if it is a file). Never enters links or
/// junctions, skips cloud-only files. Sub-folders go into `dirs_out`.
pub fn walk_files(root: &str, patterns: &[String], recursive: bool, cancel: Option<&AtomicBool>,
                  mut dirs_out: Option<&mut Vec<(String, f64)>>) -> Vec<WalkedFile> {
    let mut out = vec![];
    let Ok(md) = fs::symlink_metadata(root) else { return out };
    if md.file_type().is_symlink() {
        return out;
    }
    if !md.is_dir() {
        if matches(patterns, &rules::file_name(root)) {
            out.push(WalkedFile { path: root.into(), size: md.len(), mtime: secs(md.modified()) });
        }
        return out;
    }
    let mut stack = vec![root.to_string()];
    while let Some(d) = stack.pop() {
        if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
            break;
        }
        let Ok(rd) = fs::read_dir(&d) else { continue };
        for e in rd.flatten() {
            let Ok(m) = e.metadata() else { continue };
            if m.file_type().is_symlink() {
                continue;
            }
            let name = e.file_name().to_string_lossy().to_string();
            let full = j(&d, &name);
            if m.is_dir() {
                if recursive {
                    if let Some(v) = dirs_out.as_deref_mut() {
                        v.push((full.clone(), secs(m.modified())));
                    }
                    stack.push(full);
                }
                continue;
            }
            if m.file_attributes() & CLOUD_ONLY_MASK != 0 || !matches(patterns, &name) {
                continue;
            }
            out.push(WalkedFile { path: full, size: m.len(), mtime: secs(m.modified()) });
        }
    }
    out
}

fn delete_file(path: &str) -> bool {
    match fs::remove_file(path) {
        Ok(()) => true,
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
            if let Ok(m) = fs::symlink_metadata(path) {
                let mut p = m.permissions();
                #[allow(clippy::permissions_set_readonly_false)]
                p.set_readonly(false);
                let _ = fs::set_permissions(path, p);
            }
            fs::remove_file(path).is_ok()
        }
        Err(_) => false,
    }
}

fn cutoff(c: &CleanCategory) -> Option<f64> {
    (c.min_age_days > 0.0).then(|| now() - c.min_age_days * DAY)
}

pub fn measure_category(c: &mut CleanCategory, cancel: Option<&AtomicBool>, tree: Option<&Tree>) {
    c.size = 0;
    c.count = 0;
    c.found.clear();
    match c.special {
        "recycle" => {
            if let Some((s, n)) = crate::win::recycle_bin_size() {
                c.size = s;
                c.count = n;
            }
            return;
        }
        "devdeps" => {
            match tree {
                Some(t) => for i in unused_dev_folders(t, UNUSED_DAYS) {
                    c.size += t.nodes[i].size;
                    c.count += 1;
                    c.found.push(t.nodes[i].path.clone());
                },
                None => c.status = "Scan a drive in Disk Map to find these.".into(),
            }
            return;
        }
        _ => {}
    }
    let cut = cutoff(c);
    for r in c.roots.clone() {
        if fs::symlink_metadata(&r).is_err() {
            continue;
        }
        c.found.push(r.clone());
        for f in walk_files(&r, &c.patterns, c.recursive, cancel, None) {
            if cut.is_some_and(|t| f.mtime > t) {
                continue;
            }
            c.size += f.size;
            c.count += 1;
        }
    }
    if c.admin && !crate::win::is_admin() && c.size == 0 && !c.found.is_empty() {
        c.status = "Needs admin to measure.".into();
    }
}

#[derive(Default, Debug)]
pub struct CleanResult {
    pub freed: u64,
    pub deleted: u64,
    pub skipped: u64,
}

/// Clean one category. For devdeps, `tree` is changed (deleted folders are detached).
pub fn clean_category(c: &CleanCategory, cancel: &AtomicBool, tree: Option<&mut Tree>,
                      mut progress: impl FnMut(&str)) -> CleanResult {
    let mut res = CleanResult::default();
    match c.special {
        "recycle" => {
            let before = crate::win::recycle_bin_size().unwrap_or((0, 0));
            crate::win::empty_recycle_bin();
            let after = crate::win::recycle_bin_size().unwrap_or((0, 0));
            return CleanResult { freed: before.0.saturating_sub(after.0), deleted: before.1.saturating_sub(after.1), skipped: after.1 };
        }
        "delivery" if crate::win::is_admin() => {
            let before: u64 = c.roots.iter().map(|r| rules::path_size(r, None)).sum();
            crate::fixes::run_ps("Delete-DeliveryOptimizationCache -Force -ErrorAction SilentlyContinue");
            let after: u64 = c.roots.iter().map(|r| rules::path_size(r, None)).sum();
            if before > after || before == 0 {
                return CleanResult { freed: before.saturating_sub(after), ..Default::default() };
            }
            // the cmdlet is missing or did nothing: delete the files below
        }
        "devdeps" => {
            let Some(t) = tree else { return res };
            for i in unused_dev_folders(t, UNUSED_DAYS) {
                if cancel.load(Ordering::Relaxed) {
                    break;
                }
                let (path, size) = (t.nodes[i].path.clone(), t.nodes[i].size);
                progress(&path);
                if rules::delete_permanently(&path).ok {
                    res.freed += size;
                    res.deleted += 1;
                    t.detach(i);
                } else {
                    res.skipped += 1;
                }
            }
            return res;
        }
        _ => {}
    }
    let cut = cutoff(c);
    for r in &c.roots {
        if cancel.load(Ordering::Relaxed) {
            break;
        }
        let mut dirs = vec![];
        for f in walk_files(r, &c.patterns, c.recursive, Some(cancel), Some(&mut dirs)) {
            if cancel.load(Ordering::Relaxed) {
                break;
            }
            if cut.is_some_and(|t| f.mtime > t) {
                continue;
            }
            if delete_file(&f.path) {
                res.freed += f.size;
                res.deleted += 1;
            } else {
                res.skipped += 1;
            }
        }
        progress(r);
        // remove folders left empty, deepest first, never the root itself
        dirs.sort_by_key(|d| std::cmp::Reverse(d.0.len()));
        for (d, m) in dirs {
            if cut.is_some_and(|t| m > t) {
                continue;
            }
            let _ = fs::remove_dir(&d); // only succeeds when empty
        }
    }
    res
}

// --------------------------------------------------------------------- dependency folders
pub const DEP_FOLDERS: [&str; 15] = ["node_modules", "vendor", ".next", ".nuxt", ".angular", ".parcel-cache", ".turbo",
                                     "bower_components", "_build", "deps", "target", ".gradle", "__pycache__",
                                     ".pytest_cache", ".mypy_cache"];
pub const UNUSED_DAYS: f64 = 90.0;

/// Dependency / build folders the app rates Safe, largest first.
pub fn dev_folders(t: &Tree, min_size: u64) -> Vec<usize> {
    t.find_named(&DEP_FOLDERS)
        .into_iter()
        .filter(|&i| {
            let n = &t.nodes[i];
            n.size >= min_size && !n.is_link && rules::advise(&n.path, true).level == rules::SAFE
        })
        .collect()
}

/// Best guess of when the project a dependency folder belongs to was last worked on.
pub fn project_last_used(t: &Tree, i: usize) -> f64 {
    let n = &t.nodes[i];
    let mut m = n.mtime;
    if let Some(p) = n.parent {
        m = m.max(t.nodes[p].mtime);
        for &c in &t.nodes[p].children {
            let cn = &t.nodes[c];
            if c != i && !DEP_FOLDERS.contains(&cn.name.to_lowercase().as_str()) && !cn.name.starts_with('.') {
                m = m.max(cn.mtime);
            }
        }
    }
    m
}

pub fn unused_dev_folders(t: &Tree, days: f64) -> Vec<usize> {
    let cut = now() - days * DAY;
    dev_folders(t, 1024 * 1024).into_iter().filter(|&i| project_last_used(t, i) < cut).collect()
}

// --------------------------------------------------------------------- big files
const FILE_TYPES: &[(&str, &[&str])] = &[
    ("video", &[".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm", ".m4v", ".flv", ".mts", ".m2ts"]),
    ("audio", &[".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma"]),
    ("image", &[".jpg", ".jpeg", ".png", ".gif", ".heic", ".raw", ".cr2", ".nef", ".arw", ".tif", ".tiff", ".psd", ".bmp", ".webp"]),
    ("archive", &[".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"]),
    ("installer", &[".exe", ".msi", ".msix", ".msixbundle", ".appx", ".dmg", ".pkg", ".apk"]),
    ("diskimage", &[".iso", ".img", ".vhd", ".vhdx", ".vmdk", ".vdi", ".qcow2", ".wim", ".esd"]),
    ("document", &[".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".txt", ".csv", ".epub"]),
    ("data", &[".db", ".sqlite", ".sql", ".bak", ".mdf", ".ldf", ".log", ".dmp", ".pst", ".ost"]),
];

pub fn file_type(name: &str) -> &'static str {
    let ext = rules::extension(name);
    FILE_TYPES.iter().find(|(_, exts)| exts.contains(&ext.as_str())).map(|(t, _)| *t).unwrap_or("other")
}

pub struct FileQuery {
    pub min_size: u64,
    pub older_than_days: f64,
    pub types: Vec<String>,
    pub text: String,
    pub limit: usize,
    pub include_system: bool,
}

pub fn query_files<'a>(big: &'a [BigFile], q: &FileQuery) -> Vec<&'a BigFile> {
    let cut = (q.older_than_days > 0.0).then(|| now() - q.older_than_days * DAY);
    let text = q.text.trim().to_lowercase();
    let mut out: Vec<&BigFile> = big
        .iter()
        .filter(|f| f.size >= q.min_size)
        .filter(|f| !cut.is_some_and(|c| f.mtime > c))
        .filter(|f| q.types.is_empty() || q.types.iter().any(|t| t == file_type(&f.name)))
        .filter(|f| text.is_empty() || f.path.to_lowercase().contains(&text))
        .filter(|f| q.include_system || rules::protection(&f.path).0 != Prot::Block)
        .collect();
    out.sort_by(|a, b| b.size.cmp(&a.size));
    out.truncate(q.limit);
    out
}

// --------------------------------------------------------------------- duplicates
// Duplicates are only offered for people's own content. App binaries, package
// stores and build output often hold identical files on purpose.
const DUP_TYPES: [&str; 7] = ["video", "audio", "image", "archive", "installer", "diskimage", "document"];
const DUP_SKIP_DIRS: [&str; 21] = ["node_modules", "vendor", "bower_components", "site-packages", "dist-packages", "build", "dist",
                                   "out", "bin", "obj", "target", "intermediates", "_build", "deps", "packages", "program files",
                                   "program files (x86)", "windows", "appdata", "programdata", "$recycle.bin"];

pub fn is_user_content(path: &str) -> bool {
    if !DUP_TYPES.contains(&file_type(&rules::file_name(path))) {
        return false;
    }
    let n = rules::norm_win(path);
    let parts: Vec<&str> = n.split('\\').collect();
    if parts.len() < 3 {
        return true;
    }
    !parts[1..parts.len() - 1].iter().any(|p| p.starts_with('.') || DUP_SKIP_DIRS.contains(p))
}

const PART: usize = 64 * 1024;

fn hash_file(path: &str, size: u64, partial: bool, cancel: &AtomicBool) -> Option<[u8; 32]> {
    let mut f = fs::File::open(path).ok()?;
    let mut h = blake3::Hasher::new();
    let mut buf = vec![0u8; if partial { PART } else { 1024 * 1024 }];
    if partial {
        let n = f.read(&mut buf).ok()?;
        h.update(&buf[..n]);
        if size > 2 * PART as u64 {
            f.seek(SeekFrom::End(-(PART as i64))).ok()?;
            let n = f.read(&mut buf).ok()?;
            h.update(&buf[..n]);
        }
    } else {
        loop {
            if cancel.load(Ordering::Relaxed) {
                return None;
            }
            let n = f.read(&mut buf).ok()?;
            if n == 0 {
                break;
            }
            h.update(&buf[..n]);
        }
    }
    Some(*h.finalize().as_bytes())
}

/// Groups of identical files (indexes into `big`), most wasted space first.
/// Hard links to one file count as one file.
pub fn find_duplicates(big: &[BigFile], min_size: u64, cancel: &AtomicBool, only_user_files: bool,
                       mut progress: impl FnMut(usize, usize)) -> Vec<Vec<usize>> {
    let mut by_size: HashMap<u64, Vec<usize>> = HashMap::new();
    for (i, f) in big.iter().enumerate() {
        if f.size >= min_size && (!only_user_files || (rules::protection(&f.path).0 == Prot::Ok && is_user_content(&f.path))) {
            by_size.entry(f.size).or_default().push(i);
        }
    }
    let mut groups: Vec<Vec<usize>> = vec![];
    for g in by_size.into_values().filter(|g| g.len() > 1) {
        let mut seen = HashSet::new();
        let uniq: Vec<usize> = g.into_iter().filter(|&i| match crate::win::file_id(&big[i].path) {
            Some(id) => seen.insert(id),
            None => false,
        }).collect();
        if uniq.len() > 1 {
            groups.push(uniq);
        }
    }
    groups.sort_by(|a, b| big[b[0]].size.cmp(&big[a[0]].size));
    let total: usize = groups.iter().map(|g| g.len()).sum();
    let mut done = 0;
    let mut result = vec![];
    for g in groups {
        if cancel.load(Ordering::Relaxed) {
            break;
        }
        let size = big[g[0]].size;
        let mut part: HashMap<[u8; 32], Vec<usize>> = HashMap::new();
        for i in g {
            if let Some(k) = hash_file(&big[i].path, size, true, cancel) {
                part.entry(k).or_default().push(i);
            }
            done += 1;
            progress(done, total);
        }
        for cand in part.into_values().filter(|c| c.len() > 1) {
            if size <= 2 * PART as u64 {
                result.push(cand);
                continue;
            }
            let mut full: HashMap<[u8; 32], Vec<usize>> = HashMap::new();
            for i in cand {
                if let Some(k) = hash_file(&big[i].path, size, false, cancel) {
                    full.entry(k).or_default().push(i);
                }
            }
            result.extend(full.into_values().filter(|v| v.len() > 1));
        }
    }
    result.sort_by_key(|g| std::cmp::Reverse(big[g[0]].size * (g.len() as u64 - 1)));
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::scan::{scan, Stats};
    use std::path::Path;

    fn make(p: &Path, data: &[u8]) {
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, data).unwrap();
    }

    fn set_old(p: &Path, days: u64) {
        let t = SystemTime::now() - std::time::Duration::from_secs(days * 86400);
        let f = fs::OpenOptions::new().write(true).open(p).unwrap();
        f.set_modified(t).unwrap();
    }

    fn set_dir_old(p: &Path, days: u64) {
        use std::os::windows::fs::OpenOptionsExt;
        let t = SystemTime::now() - std::time::Duration::from_secs(days * 86400);
        let f = fs::OpenOptions::new().write(true).custom_flags(0x0200_0000).open(p).unwrap(); // BACKUP_SEMANTICS
        f.set_modified(t).unwrap();
    }

    fn junction(target: &Path, link: &Path) {
        assert!(std::process::Command::new("cmd").args(["/c", "mklink", "/J"]).arg(link).arg(target)
            .output().unwrap().status.success());
    }

    fn cat(root: &Path) -> CleanCategory {
        CleanCategory::new("t", "T", "", "system", vec![root.to_string_lossy().to_string()])
    }

    #[test]
    fn age_filter_and_links_are_skipped() {
        let t = tempfile::tempdir().unwrap();
        let junk = t.path().join("junk");
        make(&junk.join("old.tmp"), &[1; 1000]);
        set_old(&junk.join("old.tmp"), 5);
        make(&junk.join("new.tmp"), &[1; 500]);
        let keep = t.path().join("keep");
        make(&keep.join("precious.txt"), &[1; 300]);
        set_old(&keep.join("precious.txt"), 5);
        junction(&keep, &junk.join("link"));
        let mut c = cat(&junk).age(1.0);
        measure_category(&mut c, None, None);
        assert_eq!((c.size, c.count), (1000, 1));
        let r = clean_category(&c, &AtomicBool::new(false), None, |_| {});
        assert_eq!((r.freed, r.deleted), (1000, 1));
        assert!(!junk.join("old.tmp").exists());
        assert!(junk.join("new.tmp").exists());
        assert!(keep.join("precious.txt").exists(), "a junction was followed");
        assert!(junk.exists(), "the root itself must stay");
    }

    #[test]
    fn patterns_non_recursive_and_empty_dirs() {
        let t = tempfile::tempdir().unwrap();
        make(&t.path().join("thumbcache_32.db"), &[1; 10]);
        make(&t.path().join("iconcache_32.db"), &[1; 10]);
        make(&t.path().join("sub").join("thumbcache_x.db"), &[1; 10]);
        let mut c = cat(t.path());
        c.patterns = vec!["thumbcache_*.db".into()];
        c.recursive = false;
        measure_category(&mut c, None, None);
        assert_eq!(c.count, 1);
        let t2 = tempfile::tempdir().unwrap();
        make(&t2.path().join("a").join("b").join("x.tmp"), &[1; 10]);
        let c2 = cat(t2.path());
        clean_category(&c2, &AtomicBool::new(false), None, |_| {});
        assert!(!t2.path().join("a").exists(), "emptied folders are pruned");
        assert!(t2.path().exists());
    }

    #[test]
    fn missing_root_and_unique_keys() {
        let mut c = cat(Path::new(r"C:\definitely\not\here"));
        measure_category(&mut c, None, None);
        assert_eq!((c.size, c.found.len()), (0, 0));
        let cats = clean_categories(Env::system());
        let keys: HashSet<_> = cats.iter().map(|c| c.key.clone()).collect();
        assert_eq!(keys.len(), cats.len());
        let mut a = vec![cat(Path::new(r"C:\X")), cat(Path::new(r"c:\x\"))];
        dedupe_roots(&mut a);
        assert_eq!(a[1].roots.len(), 0);
    }

    #[test]
    fn globbing() {
        assert!(glob("thumbcache_*.db", "thumbcache_256.db"));
        assert!(!glob("thumbcache_*.db", "thumbcache_256.dbx"));
        assert!(glob("a?c", "abc"));
        assert!(glob("*", ""));
    }

    #[test]
    fn finders() {
        let t = tempfile::tempdir().unwrap();
        let p = t.path();
        let mb = 1024 * 1024;
        let mut data = vec![7u8; 2 * mb];
        make(&p.join("Videos").join("a.mp4"), &data);
        make(&p.join("Backup").join("a copy.mp4"), &data);
        data[mb] = 8; // same size, different middle
        make(&p.join("Other").join("b.mp4"), &data);
        make(&p.join("proj").join("node_modules").join("x.mp4"), &vec![7u8; 2 * mb]);
        make(&p.join("old.iso"), &vec![1u8; 3 * mb]);
        set_old(&p.join("old.iso"), 400);
        make(&p.join("proj").join("package.json"), b"{}");
        set_old(&p.join("proj").join("package.json"), 200);
        make(&p.join("proj").join("node_modules").join("pkg").join("i.js"), &vec![1u8; mb + 10]);
        set_dir_old(&p.join("proj").join("node_modules"), 200);
        set_dir_old(&p.join("proj"), 200);

        let (tree, big) = scan(&p.to_string_lossy(), &AtomicBool::new(false), &Stats::default());
        assert_eq!(big.len(), 6);
        let q = FileQuery { min_size: mb as u64, older_than_days: 365.0, types: vec![], text: String::new(), limit: 10, include_system: false };
        let old = query_files(&big, &q);
        assert_eq!(old.len(), 1);
        assert_eq!(old[0].name, "old.iso");
        let q = FileQuery { older_than_days: 0.0, types: vec!["video".into()], text: "videos".into(), ..q };
        assert_eq!(query_files(&big, &q).len(), 1);

        let cancel = AtomicBool::new(false);
        // temp dirs are in AppData, so only_user_files rejects them all
        assert!(find_duplicates(&big, mb as u64, &cancel, true, |_, _| {}).is_empty());
        let groups = find_duplicates(&big, mb as u64, &cancel, false, |_, _| {});
        assert_eq!(groups.len(), 1);
        assert_eq!(groups[0].len(), 3); // a.mp4, a copy.mp4 and the node_modules copy

        let dev = dev_folders(&tree, mb as u64);
        assert_eq!(dev.len(), 1);
        assert_eq!(unused_dev_folders(&tree, 90.0), dev);
        assert!(unused_dev_folders(&tree, 365.0).is_empty());
    }

    #[test]
    fn user_content_rule() {
        assert!(is_user_content(r"D:\Photos\2020\x.jpg"));
        assert!(!is_user_content(r"D:\dev\app\node_modules\x.png"));
        assert!(!is_user_content(r"C:\Users\Ade\.cache\x.zip"));
        assert!(!is_user_content(r"C:\Users\Ade\AppData\Local\x.mp4"));
        assert!(!is_user_content(r"D:\Photos\x.dll"));
        assert_eq!(file_type("A.MKV"), "video");
        assert_eq!(file_type("noext"), "other");
    }
}
