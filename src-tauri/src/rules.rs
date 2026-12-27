//! Safety rules: what may never be deleted, what each folder or file is, and
//! the common places where disk space goes. Also measuring and deleting paths.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs;
use std::os::windows::fs::MetadataExt;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::OnceLock;

pub const CLOUD_ONLY_MASK: u32 = 0x1000 | 0x40000 | 0x400000; // offline, recall on open/data

// --------------------------------------------------------------------- formatting
#[cfg(test)]
pub fn human_size(n: u64) -> String {
    let mut v = n as f64;
    for unit in ["B", "KB", "MB", "GB", "TB"] {
        if v < 1024.0 || unit == "TB" {
            return if unit == "B" { format!("{} B", n) } else { format!("{v:.1} {unit}") };
        }
        v /= 1024.0;
    }
    format!("{v:.1} TB")
}

/// Lower-case, backslashes, no trailing slash ("C:\" stays "c:\").
pub fn norm_win(path: &str) -> String {
    let p = path.replace('/', "\\");
    let mut out = String::with_capacity(p.len());
    let mut prev_slash = false;
    for (i, ch) in p.chars().enumerate() {
        if ch == '\\' {
            if prev_slash && i > 1 {
                continue;
            }
            prev_slash = true;
        } else {
            prev_slash = false;
        }
        out.push(ch);
    }
    let mut out = out.trim_end_matches('\\').to_string();
    if out.len() == 2 && out.as_bytes()[1] == b':' {
        out.push('\\');
    }
    out.to_lowercase()
}

pub fn same_path(a: &str, b: &str) -> bool {
    norm_win(a) == norm_win(b)
}

/// True if `path` is `tree` or inside it (both normalised).
pub fn inside(path: &str, tree: &str) -> bool {
    if path == tree {
        return true;
    }
    if tree.ends_with('\\') {
        path.starts_with(tree)
    } else {
        path.len() > tree.len() && path.starts_with(tree) && path.as_bytes()[tree.len()] == b'\\'
    }
}

pub fn join(a: &str, b: &str) -> String {
    if a.ends_with('\\') || a.ends_with('/') { format!("{a}{b}") } else { format!("{a}\\{b}") }
}

pub fn file_name(path: &str) -> String {
    path.trim_end_matches(['\\', '/']).rsplit(['\\', '/']).next().unwrap_or("").to_string()
}

pub fn parent_dir(path: &str) -> String {
    let t = path.trim_end_matches(['\\', '/']);
    match t.rfind(['\\', '/']) {
        Some(i) if i <= 2 => t[..=i].to_string(),
        Some(i) => t[..i].to_string(),
        None => String::new(),
    }
}

// --------------------------------------------------------------------- environment
#[derive(Clone)]
pub struct Env {
    vars: HashMap<String, String>,
}

impl Env {
    pub fn system() -> &'static Env {
        static E: OnceLock<Env> = OnceLock::new();
        E.get_or_init(|| Env { vars: std::env::vars().map(|(k, v)| (k.to_uppercase(), v)).collect() })
    }

    #[cfg(test)]
    pub fn from_pairs(pairs: &[(&str, &str)]) -> Env {
        Env { vars: pairs.iter().map(|(k, v)| (k.to_uppercase(), v.to_string())).collect() }
    }

    pub fn get(&self, key: &str) -> Option<&str> {
        self.vars.get(&key.to_uppercase()).map(|s| s.as_str()).filter(|s| !s.is_empty())
    }

    pub fn or(&self, key: &str, default: &str) -> String {
        self.get(key).unwrap_or(default).to_string()
    }

    /// Replace %VAR% with its value (unknown ones are left as they are).
    pub fn expand(&self, s: &str) -> String {
        let mut out = String::new();
        let mut rest = s;
        while let Some(a) = rest.find('%') {
            out.push_str(&rest[..a]);
            let after = &rest[a + 1..];
            match after.find('%') {
                Some(b) => {
                    let name = &after[..b];
                    match self.get(name) {
                        Some(v) => out.push_str(v),
                        None => { out.push('%'); out.push_str(name); out.push('%'); }
                    }
                    rest = &after[b + 1..];
                }
                None => { out.push_str(&rest[a..]); rest = ""; }
            }
        }
        out.push_str(rest);
        out
    }

    pub fn system_drive(&self) -> String {
        self.or("SystemDrive", "C:")
    }
}

// --------------------------------------------------------------------- protection
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Prot {
    Block,
    Warn,
    Ok,
}

pub struct SysPaths {
    trees: Vec<String>,
    exact: Vec<String>,
    warns: Vec<String>,
    users: String,
}

pub fn system_paths(env: &Env) -> SysPaths {
    let sd = env.system_drive();
    let windir = env.get("SystemRoot").or(env.get("windir")).map(String::from).unwrap_or(format!("{sd}\\Windows"));
    let pf = env.or("ProgramFiles", &format!("{sd}\\Program Files"));
    let pf86 = env.or("ProgramFiles(x86)", &format!("{sd}\\Program Files (x86)"));
    let pdata = env.or("ProgramData", &format!("{sd}\\ProgramData"));
    let users = format!("{sd}\\Users");
    let mut trees = vec![windir, pf, pf86, format!("{sd}\\System Volume Information"),
                         format!("{sd}\\$Recycle.Bin"), format!("{sd}\\Recovery"), format!("{sd}\\Boot"),
                         format!("{sd}\\EFI"), format!("{sd}\\Config.Msi"),
                         format!("{sd}\\Documents and Settings"), join(&pdata, "Microsoft")];
    let mut exact = vec![format!("{sd}\\"), users.clone(), pdata.clone(), join(&users, "Public"),
                         join(&users, "Default")];
    if let Some(p) = env.get("USERPROFILE") {
        for sub in ["", "AppData", "Documents", "Desktop", "Downloads", "OneDrive"] {
            exact.push(if sub.is_empty() { p.to_string() } else { join(p, sub) });
        }
    }
    if let Some(a) = env.get("APPDATA") {
        exact.push(a.to_string());
    }
    let mut warns = vec![pdata];
    if let Some(l) = env.get("LOCALAPPDATA") {
        exact.extend([l.to_string(), join(l, "Microsoft"), join(l, "Packages")]);
    }
    warns.extend(env.get("APPDATA").map(String::from));
    warns.extend(env.get("LOCALAPPDATA").map(String::from));
    let n = |v: &mut Vec<String>| { *v = v.iter().map(|p| norm_win(p)).collect() };
    n(&mut trees);
    n(&mut exact);
    n(&mut warns);
    SysPaths { trees, exact, warns, users: norm_win(&users) }
}

fn sys_paths_cached() -> &'static SysPaths {
    static P: OnceLock<SysPaths> = OnceLock::new();
    P.get_or_init(|| system_paths(Env::system()))
}

pub const SYSTEM_FILES: [&str; 4] = ["pagefile.sys", "hiberfil.sys", "swapfile.sys", "dumpstack.log.tmp"];

pub fn protection(path: &str) -> (Prot, &'static str) {
    protection_with(path, sys_paths_cached())
}

pub fn protection_with(path: &str, sp: &SysPaths) -> (Prot, &'static str) {
    let p = norm_win(path);
    if p.len() <= 3 && p.ends_with(":\\") {
        return (Prot::Block, "a whole drive");
    }
    if SYSTEM_FILES.contains(&file_name(&p).as_str()) {
        return (Prot::Block, "a Windows system file (see System Space for the safe way to shrink it)");
    }
    if sp.trees.iter().any(|t| inside(&p, t)) {
        return (Prot::Block, "a protected Windows folder");
    }
    if sp.exact.iter().any(|e| &p == e) {
        return (Prot::Block, "a core Windows or user folder (you can delete things inside it)");
    }
    if parent_dir(&p) == sp.users {
        return (Prot::Block, "a user profile folder");
    }
    if sp.warns.iter().any(|w| inside(&p, w)) {
        return (Prot::Warn, "inside program or app data; an app may need it");
    }
    (Prot::Ok, "")
}

// --------------------------------------------------------------------- advice
pub const SAFE: &str = "Safe";
pub const CAUTION: &str = "Caution";
pub const DONT: &str = "Don't delete";
pub const UNKNOWN: &str = "Check first";

#[derive(Clone, Debug)]
pub struct Advice {
    pub level: &'static str,
    pub what: String,
    pub happens: String,
}

impl Advice {
    pub fn new(level: &'static str, what: &str, happens: &str) -> Advice {
        Advice { level, what: what.into(), happens: happens.into() }
    }
    pub fn label(&self) -> &'static str {
        match self.level {
            SAFE => "✔ Safe",
            CAUTION => "⚠ Caution",
            DONT => "✖ Don't delete",
            _ => "? Check first",
        }
    }
    pub fn to_json(&self) -> Value {
        json!({"level": self.level, "label": self.label(), "what": self.what, "happens": self.happens})
    }
}

// (folder name, sibling file that confirms it or "", level, what, happens)
const DEV_RULES: &[(&str, &str, &str, &str, &str)] = &[
    ("node_modules", "", SAFE, "npm/yarn/pnpm packages for a JavaScript project.",
     "The project won't run until you run npm install (or yarn / pnpm install) again. Your own code is not touched."),
    ("bower_components", "", SAFE, "Old Bower packages for a web project.", "Run bower install to get them back."),
    ("vendor", "composer.json", SAFE, "Composer packages for a PHP/Laravel project.",
     "The app won't run until you run composer install again. Your own code is not touched."),
    ("vendor", "", CAUTION, "A folder named vendor. In PHP and Go projects it holds downloaded packages, but in other places it can hold real files.",
     "If it's a Composer folder, run composer install to get it back. Otherwise you may lose files."),
    ("deps", "mix.exs", SAFE, "Downloaded Hex dependencies for an Elixir project.", "Run mix deps.get to download them again."),
    ("_build", "mix.exs", SAFE, "Compiled output of an Elixir project.",
     "Elixir recompiles it on the next mix compile or mix phx.server (takes a little time)."),
    ("deps", "", CAUTION, "A folder named deps, usually project dependencies.",
     "If it's an Elixir project, run mix deps.get; otherwise check what is inside first."),
    ("_build", "", CAUTION, "A build output folder.", "It is usually re-created by the next build."),
    (".next", "", SAFE, "Next.js build cache.", "Rebuilt on the next npm run dev / build."),
    (".nuxt", "", SAFE, "Nuxt build cache.", "Rebuilt on the next dev or build run."),
    (".angular", "", SAFE, "Angular build cache.", "Rebuilt on the next ng serve / build."),
    (".parcel-cache", "", SAFE, "Parcel build cache.", "Rebuilt on the next build."),
    (".turbo", "", SAFE, "Turborepo cache.", "Rebuilt on the next build."),
    ("__pycache__", "", SAFE, "Compiled Python files.", "Python re-creates them automatically."),
    (".pytest_cache", "", SAFE, "pytest cache.", "Nothing important; re-created on the next test run."),
    (".mypy_cache", "", SAFE, "mypy cache.", "Re-created on the next type check."),
    (".gradle", "", SAFE, "Gradle build cache.", "Gradle downloads and rebuilds it next build."),
    ("target", "Cargo.toml", SAFE, "Rust build output.", "cargo build recompiles it."),
    ("target", "pom.xml", SAFE, "Maven build output.", "mvn package rebuilds it."),
    ("bin", "*.csproj", SAFE, ".NET build output.", "dotnet build recreates it."),
    ("obj", "*.csproj", SAFE, ".NET intermediate build files.", "dotnet build recreates them."),
    (".venv", "", CAUTION, "A Python virtual environment.",
     "Re-create it with python -m venv .venv and pip install -r requirements.txt."),
    ("venv", "", CAUTION, "A Python virtual environment.",
     "Re-create it with python -m venv venv and pip install -r requirements.txt."),
    (".git", "", DONT, "The Git history of a project.",
     "You lose all commits, branches and unpushed work. Delete the whole project folder instead if you don't need it."),
];

const NAME_RULES: &[(&str, &str, &str, &str)] = &[
    ("temp", SAFE, "Temporary files.", "Nothing important. Better: let Smart Clean empty it, so the folder itself stays; files in use are skipped."),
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
     "You can no longer roll back to the old Windows. Prefer System Space > Previous Windows installation."),
    ("$windows.~bt", CAUTION, "Windows upgrade leftovers.", "Use Disk Cleanup to remove it safely."),
    ("$windows.~ws", CAUTION, "Windows upgrade leftovers.", "Use Disk Cleanup to remove it safely."),
    ("softwaredistribution", DONT, "Windows Update's working folder.",
     "Windows Update can break. Use System Space > Windows Update Cleanup instead."),
    ("winsxs", DONT, "Windows component store.", "Windows can stop working. Use System Space > Clean up component store."),
    ("installer", DONT, "Windows Installer cache.", "Programs can no longer be repaired, updated or uninstalled."),
    ("system32", DONT, "Core Windows files.", "Windows stops working."),
    ("program files", DONT, "Installed programs.", "Programs break. Uninstall them in Settings > Apps instead."),
    ("program files (x86)", DONT, "Installed programs.", "Programs break. Uninstall them in Settings > Apps instead."),
    ("system volume information", DONT, "System Restore points and indexes.",
     "Use System Space > System Restore points instead."),
    ("$recycle.bin", DONT, "The Recycle Bin.", "Empty it with Smart Clean instead."),
    ("onedrive", CAUTION, "Your OneDrive folder.",
     "Deleting here also deletes the files from OneDrive in the cloud and on your other devices. To free space but keep them online, right-click > Free up space."),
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
     "You lose all containers, images and database volumes. Prefer System Space > Remove unused Docker images."),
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
];

const FILE_EXT_RULES: &[(&[&str], &str, &str, &str)] = &[
    (&[".tmp", ".temp", ".bak", ".old"], SAFE, "A temporary or backup file.", "Usually nothing important."),
    (&[".log"], SAFE, "A log file.", "You lose old logs only."),
    (&[".dmp", ".mdmp", ".hdmp"], SAFE, "A crash dump.", "You lose an old crash report only."),
    (&[".iso", ".img"], CAUTION, "A disk image (installer or backup).",
     "Delete it if you can download it again or don't need it."),
    (&[".exe", ".msi", ".msix"], CAUTION, "An installer or program.",
     "If it's a downloaded installer, you can download it again. Don't delete programs inside Program Files."),
    (&[".zip", ".rar", ".7z", ".tar", ".gz"], CAUTION, "An archive.",
     "Check you have the contents (or don't need them) first."),
    (&[".vhdx", ".vhd", ".vmdk", ".vdi"], CAUTION, "A virtual machine / WSL / Docker disk.",
     "You lose everything inside that VM, Linux distro or Docker install. Compact it in System Space instead."),
    (&[".mp4", ".mkv", ".mov", ".avi", ".jpg", ".jpeg", ".png", ".heic", ".mp3", ".wav", ".docx", ".xlsx",
       ".pptx", ".pdf", ".psd"], CAUTION, "One of your own files (media or document).",
     "It's gone unless you have a backup. Recycle it rather than deleting permanently."),
    (&[".sys"], DONT, "A Windows system file.", "Windows may not start."),
    (&[".dll"], DONT, "A program library.", "The program that uses it breaks."),
    (&[".sql", ".sqlite", ".db", ".mdf", ".ldf"], CAUTION, "A database file.",
     "You lose the data in it unless you have a backup."),
];

pub fn extension(name: &str) -> String {
    match name.rfind('.') {
        Some(i) if i > 0 => name[i..].to_lowercase(),
        _ => String::new(),
    }
}

fn sibling_match(pattern: &str, siblings: Option<&[String]>, path: &str) -> bool {
    let owned;
    let sibs: &[String] = match siblings {
        Some(s) => s,
        None => {
            owned = fs::read_dir(parent_dir(path))
                .map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().to_string()).collect::<Vec<_>>())
                .unwrap_or_default();
            &owned
        }
    };
    let pat = pattern.to_lowercase();
    if let Some(ext) = pat.strip_prefix('*') {
        sibs.iter().any(|s| s.to_lowercase().ends_with(ext))
    } else {
        sibs.iter().any(|s| s.to_lowercase() == pat)
    }
}

pub fn advise(path: &str, is_dir: bool) -> Advice {
    advise_with(path, is_dir, None, sys_paths_cached())
}

pub fn advise_with(path: &str, is_dir: bool, siblings: Option<&[String]>, sp: &SysPaths) -> Advice {
    let (level, reason) = protection_with(path, sp);
    let mut name = file_name(path).to_lowercase();
    if name.is_empty() {
        name = path.to_lowercase();
    }
    let p = norm_win(path);
    if SYSTEM_FILES.contains(&name.as_str()) {
        return Advice::new(DONT, "A Windows system file.",
                           "Don't delete it by hand. See System Space for the safe way to shrink it.");
    }
    if level == Prot::Block {
        return Advice::new(DONT, &format!("This is {reason}."),
                           "Windows or your programs can stop working, so the app won't delete it.");
    }
    let in_temp = p.contains("\\appdata\\local\\temp") || p.contains("\\windows\\temp");
    if is_dir {
        for (fname, sib, lvl, what, happens) in DEV_RULES {
            if name == *fname && (sib.is_empty() || sibling_match(sib, siblings, path)) {
                return Advice::new(lvl, what, happens);
            }
        }
        for (fname, lvl, what, happens) in NAME_RULES {
            if name == *fname {
                if *fname == "temp" && !in_temp {
                    break;
                }
                return Advice::new(lvl, what, happens);
            }
        }
        if in_temp {
            return Advice::new(SAFE, "Inside a temp folder.", "Nothing important for most apps.");
        }
        if p.split('\\').any(|c| matches!(c, "cache" | "caches" | "code cache" | "gpucache")) {
            return Advice::new(SAFE, "Inside an app's cache.", "The app rebuilds it.");
        }
        if p.contains("\\onedrive") {
            return Advice::new(CAUTION, "Inside your OneDrive folder.",
                               "Deleting also removes it from OneDrive in the cloud and your other devices.");
        }
        if p.contains("\\appdata\\") {
            return Advice::new(CAUTION, "Data or settings of an app.",
                               "That app may lose its settings, sign-in or saved data, or stop working. Uninstalling the app is safer.");
        }
        if p.contains("\\programdata\\") {
            return Advice::new(CAUTION, "Shared data of an installed program.",
                               "That program may stop working. Uninstall it in Settings > Apps instead.");
        }
        return Advice::new(UNKNOWN, "A folder the app can't identify.",
                           "Unknown. Open it in Explorer and check what's inside before deleting; recycle it rather than deleting permanently.");
    }
    let ext = extension(&name);
    for (exts, lvl, what, happens) in FILE_EXT_RULES {
        if exts.contains(&ext.as_str()) {
            return Advice::new(lvl, what, happens);
        }
    }
    if in_temp {
        return Advice::new(SAFE, "A temp file.", "Nothing important.");
    }
    if p.contains("\\appdata\\") || p.contains("\\programdata\\") {
        return Advice::new(CAUTION, "A data file of an app.", "That app may lose data or settings.");
    }
    Advice::new(UNKNOWN, "A file the app can't identify.", "Unknown. Open it or check where it came from before deleting.")
}

/// Advice for the page, marking protected container folders (Users, your profile...).
pub fn advice_json(path: &str, is_dir: bool) -> Value {
    let a = advise(path, is_dir);
    let mut v = a.to_json();
    if is_dir {
        let (lvl, reason) = protection(path);
        if lvl == Prot::Block && (reason.contains("inside it") || reason.contains("profile")) {
            v["container"] = json!(true);
            v["happens"] = json!("The folder itself is protected, but you can delete things inside it. Look inside.");
        }
    }
    v
}

// --------------------------------------------------------------------- measuring & deleting
/// True for symlinks and junctions (which point elsewhere and must not be followed).
pub fn is_link(md: &fs::Metadata) -> bool {
    md.file_type().is_symlink()
}

pub fn path_size(path: &str, cancel: Option<&AtomicBool>) -> u64 {
    let md = match fs::symlink_metadata(path) {
        Ok(m) => m,
        Err(_) => return 0,
    };
    if !md.is_dir() {
        return if md.file_type().is_symlink() { 0 } else { md.len() };
    }
    let mut total = 0u64;
    let mut stack = vec![path.to_string()];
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
            if m.is_dir() {
                stack.push(e.path().to_string_lossy().to_string());
            } else if m.file_attributes() & CLOUD_ONLY_MASK == 0 {
                total += m.len();
            }
        }
    }
    total
}

pub struct DeleteResult {
    pub ok: bool,
    pub errors: Vec<String>,
    pub message: String,
}

fn remove_file_forced(p: &Path) -> std::io::Result<()> {
    match fs::remove_file(p) {
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
            if let Ok(m) = fs::symlink_metadata(p) {
                let mut perm = m.permissions();
                #[allow(clippy::permissions_set_readonly_false)]
                perm.set_readonly(false);
                let _ = fs::set_permissions(p, perm);
            }
            fs::remove_file(p)
        }
        r => r,
    }
}

/// Delete a file or folder for good. Links and junctions are removed, never followed.
pub fn delete_permanently(path: &str) -> DeleteResult {
    let mut errors = Vec::new();
    let root = Path::new(path);
    match fs::symlink_metadata(root) {
        Err(_) => {}
        Ok(md) if md.file_type().is_symlink() => {
            if fs::remove_dir(root).is_err() {
                if let Err(e) = fs::remove_file(root) {
                    errors.push(format!("{path}: {e}"));
                }
            }
        }
        Ok(md) if md.is_dir() => {
            // depth-first: files first, then folders bottom-up
            let mut dirs = vec![root.to_path_buf()];
            let mut order = Vec::new();
            while let Some(d) = dirs.pop() {
                order.push(d.clone());
                let Ok(rd) = fs::read_dir(&d) else { continue };
                for e in rd.flatten() {
                    let p = e.path();
                    match fs::symlink_metadata(&p) {
                        Ok(m) if m.file_type().is_symlink() => {
                            if fs::remove_dir(&p).is_err() {
                                if let Err(er) = fs::remove_file(&p) {
                                    errors.push(format!("{}: {er}", p.display()));
                                }
                            }
                        }
                        Ok(m) if m.is_dir() => dirs.push(p),
                        Ok(_) => {
                            if let Err(er) = remove_file_forced(&p) {
                                errors.push(format!("{}: {er}", p.display()));
                            }
                        }
                        Err(_) => {}
                    }
                }
            }
            for d in order.iter().rev() {
                if let Err(e) = fs::remove_dir(d) {
                    if fs::symlink_metadata(d).is_ok() {
                        errors.push(format!("{}: {e}", d.display()));
                    }
                }
            }
        }
        Ok(_) => {
            if let Err(e) = remove_file_forced(root) {
                errors.push(format!("{path}: {e}"));
            }
        }
    }
    let gone = fs::symlink_metadata(root).is_err();
    DeleteResult {
        ok: gone,
        message: if gone { "Deleted.".into() } else { "Some items could not be deleted (in use or access denied).".into() },
        errors,
    }
}

pub fn recycle(path: &str) -> DeleteResult {
    match crate::win::recycle(path) {
        Ok(()) => DeleteResult { ok: true, errors: vec![], message: "Moved to the Recycle Bin.".into() },
        Err(m) => DeleteResult { ok: false, errors: vec![], message: m },
    }
}

// --------------------------------------------------------------------- restore points
pub fn parse_shadow_storage(text: &str) -> Vec<(String, u64, u64, u64)> {
    // (volume, used, allocated, maximum)
    let mut out: Vec<(String, u64, u64, u64)> = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix("For volume:") {
            let rest = rest.trim();
            if let (Some(a), Some(b)) = (rest.find('('), rest.find(')')) {
                out.push((rest[a + 1..b].to_string(), 0, 0, 0));
            }
            continue;
        }
        let Some(cur) = out.last_mut() else { continue };
        let lower = line.to_lowercase();
        let which = if lower.starts_with("used shadow copy storage space:") {
            1
        } else if lower.starts_with("allocated shadow copy storage space:") {
            2
        } else if lower.starts_with("maximum shadow copy storage space:") {
            3
        } else {
            continue;
        };
        let val = line.splitn(2, ':').nth(1).unwrap_or("").trim();
        let mut it = val.split_whitespace();
        let (Some(n), Some(u)) = (it.next(), it.next()) else { continue };
        let Ok(num) = n.replace(',', "").parse::<f64>() else { continue };
        let mult: f64 = match u.to_uppercase().as_str() {
            "B" | "BYTES" => 1.0,
            "KB" => 1024.0,
            "MB" => 1024f64.powi(2),
            "GB" => 1024f64.powi(3),
            "TB" => 1024f64.powi(4),
            "PB" => 1024f64.powi(5),
            _ => continue,
        };
        let bytes = (num * mult) as u64;
        match which {
            1 => cur.1 = bytes,
            2 => cur.2 = bytes,
            _ => cur.3 = bytes,
        }
    }
    out
}

pub fn run_capture(program: &str, args: &[&str]) -> String {
    use std::os::windows::process::CommandExt;
    match std::process::Command::new(program).args(args).creation_flags(0x0800_0000).output() {
        Ok(o) => decode(&[o.stdout, o.stderr].concat()),
        Err(e) => format!("ERROR: {e}"),
    }
}

pub fn decode(raw: &[u8]) -> String {
    let raw = raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(raw);
    if raw.len() >= 2 && raw[0] == 0xFF && raw[1] == 0xFE {
        let w: Vec<u16> = raw[2..].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        return String::from_utf16_lossy(&w);
    }
    match std::str::from_utf8(raw) {
        Ok(t) => t.to_string(),
        Err(_) => crate::win::oem_to_string(raw),
    }
}

pub fn shadow_copy_usage() -> Option<u64> {
    let out = run_capture("vssadmin", &["list", "shadowstorage"]);
    let data = parse_shadow_storage(&out);
    (!data.is_empty()).then(|| data.iter().map(|d| d.1).sum())
}

// --------------------------------------------------------------------- where did my space go
pub struct Culprit {
    pub key: &'static str,
    pub title: &'static str,
    pub explain: &'static str,
    pub paths: Vec<String>,
    pub size: Option<u64>,
    pub note: String,
    pub command: &'static str,
    pub can_open: bool,
    pub found_paths: Vec<String>,
}

fn culprit(key: &'static str, title: &'static str, explain: &'static str, paths: Vec<String>, command: &'static str) -> Culprit {
    Culprit { key, title, explain, paths, size: None, note: String::new(), command, can_open: true, found_paths: vec![] }
}

pub fn culprit_definitions(env: &Env) -> Vec<Culprit> {
    let e = |p: &str| env.expand(p);
    let root = format!("{}\\", env.system_drive());
    let mut v = vec![
        culprit("hiberfil", "Hibernation file (hiberfil.sys)",
                "Windows saves RAM here for hibernate / Fast Startup. Often 40% of your RAM.",
                vec![format!("{root}hiberfil.sys")], "powercfg -h off    (or use System Space > Hibernation file)"),
        culprit("pagefile", "Page file (pagefile.sys, swapfile.sys)",
                "Virtual memory. Can grow to many GB. Resize it in System > About > Advanced system settings > Performance > Virtual memory.",
                vec![format!("{root}pagefile.sys"), format!("{root}swapfile.sys")],
                "SystemPropertiesPerformance.exe   (Advanced tab > Virtual memory)"),
        culprit("shadow", "System Restore points / shadow copies",
                "Hidden in System Volume Information. Windows can use up to 10% or more of the drive.",
                vec![], "vssadmin resize shadowstorage /for=C: /on=C: /maxsize=10GB\nor: System Properties > System Protection > Configure > Delete"),
        culprit("winsxs", "WinSxS component store",
                "Old versions of Windows components. The size shown is overstated because of hard links; DISM gives the real number.",
                vec![e(r"%SystemRoot%\WinSxS")],
                "DISM /Online /Cleanup-Image /AnalyzeComponentStore\nDISM /Online /Cleanup-Image /StartComponentCleanup"),
        culprit("wu", "Windows Update downloads", "Downloaded updates that are already installed.",
                vec![e(r"%SystemRoot%\SoftwareDistribution\Download")], "Smart Clean > Windows Update downloads (as admin)"),
        culprit("delivery", "Delivery Optimization cache", "Update files shared with other PCs.",
                vec![e(r"%SystemRoot%\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization\Cache"),
                     e(r"%SystemRoot%\SoftwareDistribution\DeliveryOptimization")],
                "Smart Clean > Delivery Optimization files (as admin)"),
        culprit("winold", "Previous Windows installation (Windows.old)",
                "Left after a Windows upgrade. Safe to remove once you won't roll back.",
                vec![format!("{root}Windows.old"), format!("{root}$Windows.~BT"), format!("{root}$Windows.~WS"), format!("{root}ESD")],
                "System Space > Previous Windows installation"),
        culprit("temp", "Your temp folder (%TEMP%)",
                "Temporary files from apps and installers. Safe to empty; files in use are skipped.",
                vec![e("%TEMP%")], ""),
        culprit("wintemp", "Windows temp folder", "System temporary files. Needs admin to empty fully.",
                vec![e(r"%SystemRoot%\Temp")], ""),
        culprit("recycle", "Recycle Bin", "Deleted files still take space until you empty the bin.", vec![], ""),
        culprit("dumps", "Crash dumps and error reports", "Memory dumps written when apps or Windows crash.",
                vec![e(r"%SystemRoot%\MEMORY.DMP"), e(r"%SystemRoot%\Minidump"), e(r"%SystemRoot%\LiveKernelReports"),
                     e(r"%LOCALAPPDATA%\CrashDumps"), e(r"%ProgramData%\Microsoft\Windows\WER")],
                "Smart Clean > Crash dumps and error reports"),
        culprit("installer", "Windows Installer cache", "Needed to repair or uninstall programs. Do NOT delete by hand.",
                vec![e(r"%SystemRoot%\Installer")], "Uninstall programs you don't use (Settings > Apps)"),
        culprit("wsl", "WSL / Docker virtual disks (.vhdx)",
                "Linux distros and Docker Desktop store everything in .vhdx files that grow but never shrink on their own.",
                vec![e(r"%LOCALAPPDATA%\Docker"), e(r"%LOCALAPPDATA%\Packages"), e(r"%LOCALAPPDATA%\wsl"),
                     e(r"%ProgramData%\DockerDesktop")],
                "docker system prune -a --volumes   (removes unused images/containers)\nwsl --shutdown\nOptimize-VHD -Path <file.vhdx> -Mode Full   (Hyper-V PowerShell, admin)\nor: diskpart > select vdisk file=\"<file.vhdx>\" > compact vdisk\nor (WSL 2.0+): wsl --manage <distro> --set-sparse true"),
        culprit("hyperv", "Hyper-V / VirtualBox / VMware virtual machines", "Virtual machine disks are often tens of GB each.",
                vec![e(r"%ProgramData%\Microsoft\Windows\Virtual Hard Disks"), e(r"%PUBLIC%\Documents\Hyper-V\Virtual hard disks"),
                     e(r"%USERPROFILE%\VirtualBox VMs"), e(r"%USERPROFILE%\Documents\Virtual Machines")], ""),
        culprit("android", "Android SDK and emulator images", "Emulator system images and AVDs are 2-10 GB each.",
                vec![e(r"%LOCALAPPDATA%\Android\Sdk"), e(r"%USERPROFILE%\.android\avd")],
                "Android Studio > Device Manager (delete old AVDs) and SDK Manager"),
        culprit("pkgcache", "Package manager caches (npm, yarn, pnpm, Composer, pip, NuGet...)",
                "Downloaded packages kept for reuse. Safe to clear; they re-download when needed.",
                ["%LOCALAPPDATA%\\npm-cache", "%APPDATA%\\npm-cache", "%LOCALAPPDATA%\\Yarn\\Cache", "%LOCALAPPDATA%\\pnpm\\store",
                 "%LOCALAPPDATA%\\pnpm-cache", "%LOCALAPPDATA%\\Composer", "%APPDATA%\\Composer\\cache", "%LOCALAPPDATA%\\pip\\Cache",
                 "%USERPROFILE%\\.nuget\\packages", "%USERPROFILE%\\.gradle\\caches", "%USERPROFILE%\\.m2\\repository",
                 "%USERPROFILE%\\.cargo\\registry", "%LOCALAPPDATA%\\go-build", "%USERPROFILE%\\.hex", "%LOCALAPPDATA%\\Temp\\chocolatey"]
                    .iter().map(|p| e(p)).collect(),
                "npm cache clean --force\nyarn cache clean\npnpm store prune\ncomposer clear-cache\npip cache purge\ndotnet nuget locals all --clear"),
        culprit("ide", "IDE and tool caches (JetBrains, VS Code, Visual Studio)", "Indexes and caches; rebuilt automatically.",
                ["%LOCALAPPDATA%\\JetBrains", "%APPDATA%\\Code\\Cache", "%APPDATA%\\Code\\CachedData", "%APPDATA%\\Code\\User\\workspaceStorage",
                 "%LOCALAPPDATA%\\Microsoft\\VisualStudio", "%ProgramData%\\Package Cache"].iter().map(|p| e(p)).collect(), ""),
        culprit("browser", "Browser caches", "Chrome, Edge and Firefox caches. Smart Clean empties them safely.",
                [r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache", r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Service Worker",
                 r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Cache", r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles"]
                    .iter().map(|p| e(p)).collect(), ""),
        culprit("phone", "Phone backups (iTunes / Apple Devices)", "Full iPhone backups can be 50+ GB.",
                vec![e(r"%APPDATA%\Apple Computer\MobileSync\Backup"), e(r"%USERPROFILE%\Apple\MobileSync\Backup")], ""),
        culprit("downloads", "Downloads folder", "Old installers, ISOs and zips pile up here.",
                vec![e(r"%USERPROFILE%\Downloads")], ""),
    ];
    for c in v.iter_mut() {
        if matches!(c.key, "shadow" | "recycle") {
            c.can_open = false;
        }
    }
    v
}

pub fn culprit_advice(key: &str) -> Advice {
    let (l, w, h) = match key {
        "hiberfil" => (CAUTION, "Hibernation file.", "With powercfg -h off you lose Hibernate and Fast Startup; PC boots a bit slower. Never delete the file by hand."),
        "pagefile" => (DONT, "Virtual memory.", "Don't delete. Making it smaller frees space but apps may crash if RAM runs out."),
        "shadow" => (CAUTION, "System Restore points.", "You lose the ability to roll Windows back to those restore points. Your files are not touched."),
        "winsxs" => (DONT, "Windows components.", "Never delete by hand. DISM cleanup removes only old versions; you can't uninstall those old updates afterwards."),
        "wu" => (SAFE, "Downloaded updates already installed.", "Nothing important; updates re-download if needed."),
        "delivery" => (SAFE, "Update sharing cache.", "Nothing important; other PCs just can't fetch updates from you."),
        "winold" => (CAUTION, "Old Windows install.", "You can no longer go back to the previous Windows version."),
        "temp" => (SAFE, "Temporary files.", "Nothing important. Files in use are skipped."),
        "wintemp" => (SAFE, "Windows temporary files.", "Nothing important. Files in use are skipped."),
        "recycle" => (CAUTION, "Things you already deleted.", "They are gone for good once you empty the bin."),
        "dumps" => (SAFE, "Crash reports.", "You lose old crash reports only."),
        "installer" => (DONT, "Installer cache.", "Programs can no longer be repaired, updated or uninstalled."),
        "wsl" => (CAUTION, "WSL / Docker virtual disks.", "Deleting a .vhdx loses everything in that Linux distro or all Docker images and volumes. Compacting it (System Space) keeps your data."),
        "hyperv" => (CAUTION, "Virtual machine disks.", "You lose that virtual machine and everything in it."),
        "android" => (CAUTION, "Android SDK and emulators.", "Deleting old emulators loses their data; the SDK must be downloaded again if removed."),
        "pkgcache" => (SAFE, "Package download caches.", "Packages download again the next time a project needs them."),
        "ide" => (SAFE, "IDE caches.", "The IDE re-indexes your projects (slower the first time)."),
        "browser" => (SAFE, "Browser caches.", "Websites load a bit slower once."),
        "phone" => (CAUTION, "Phone backups.", "You lose those backups; check iCloud or a newer backup first."),
        "downloads" => (CAUTION, "Your downloads.", "Check for anything you still need; installers can be downloaded again."),
        _ => (UNKNOWN, "Something on your disk.", "Check before deleting."),
    };
    Advice::new(l, w, h)
}

/// Virtual disk files under `folders`, each once, largest first.
pub fn find_vhdx(folders: &[String], cancel: Option<&AtomicBool>, max_depth: usize) -> Vec<(String, u64)> {
    let mut found = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for base in folders {
        if !Path::new(base).is_dir() {
            continue;
        }
        let mut stack = vec![(base.clone(), 0usize)];
        while let Some((d, depth)) = stack.pop() {
            if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
                return found;
            }
            let Ok(rd) = fs::read_dir(&d) else { continue };
            for e in rd.flatten() {
                let Ok(m) = e.metadata() else { continue };
                let name = e.file_name().to_string_lossy().to_lowercase();
                let p = e.path().to_string_lossy().to_string();
                if m.file_type().is_symlink() {
                    continue;
                }
                if m.is_dir() {
                    if depth < max_depth {
                        stack.push((p, depth + 1));
                    }
                } else if [".vhdx", ".vhd", ".vmdk", ".vdi", ".img"].iter().any(|x| name.ends_with(x))
                    && seen.insert(norm_win(&p))
                {
                    found.push((p, m.len()));
                }
            }
        }
    }
    found.sort_by(|a, b| b.1.cmp(&a.1));
    found
}

pub fn measure_culprits(cancel: &AtomicBool, mut on_item: impl FnMut(&Culprit)) {
    for mut c in culprit_definitions(Env::system()) {
        if cancel.load(Ordering::Relaxed) {
            break;
        }
        match c.key {
            "shadow" => match shadow_copy_usage() {
                Some(u) => c.size = Some(u),
                None => c.note = if crate::win::is_admin() { "could not read; check System Protection > Configure".into() }
                                 else { "needs admin (use 'Restart as admin')".into() },
            },
            "recycle" => match crate::win::recycle_bin_size() {
                Some((s, n)) => { c.size = Some(s); c.note = format!("{n} items"); }
                None => c.note = "could not read".into(),
            },
            "wsl" | "hyperv" => {
                let files = find_vhdx(&c.paths, Some(cancel), 6);
                c.size = Some(files.iter().map(|f| f.1).sum());
                if let Some(first) = files.first() {
                    c.note = format!("{} disk file(s); largest: {}", files.len(), first.0);
                }
                c.found_paths = files.into_iter().map(|f| f.0).collect();
            }
            _ => {
                let mut total = 0;
                for p in &c.paths {
                    if fs::symlink_metadata(p).is_ok() {
                        total += path_size(p, Some(cancel));
                        c.found_paths.push(p.clone());
                    }
                }
                c.size = Some(total);
                if c.found_paths.is_empty() {
                    c.note = "not found".into();
                }
            }
        }
        on_item(&c);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env() -> Env {
        Env::from_pairs(&[("SystemDrive", "C:"), ("SystemRoot", r"C:\Windows"), ("ProgramFiles", r"C:\Program Files"),
                          ("ProgramFiles(x86)", r"C:\Program Files (x86)"), ("ProgramData", r"C:\ProgramData"),
                          ("USERPROFILE", r"C:\Users\Ade"), ("APPDATA", r"C:\Users\Ade\AppData\Roaming"),
                          ("LOCALAPPDATA", r"C:\Users\Ade\AppData\Local"), ("TEMP", r"C:\Users\Ade\AppData\Local\Temp")])
    }

    #[test]
    fn blocks_system() {
        let sp = system_paths(&env());
        for p in [r"C:\Windows", r"c:\windows\System32", r"C:\Windows\WinSxS\x", r"C:\Program Files",
                  r"C:\Program Files\App", r"C:\Program Files (x86)\X", r"C:\System Volume Information",
                  r"C:\$Recycle.Bin", r"C:\\", "C:", r"D:\\", r"C:\Users", r"C:\Users\Ade", r"C:\Users\SomeoneElse",
                  r"C:\Users\Ade\AppData", r"C:\Users\Ade\AppData\Local", r"C:\Users\Ade\Documents", r"C:\ProgramData",
                  r"C:\ProgramData\Microsoft\X", r"C:\pagefile.sys", r"C:\hiberfil.sys", r"C:\Recovery", r"C:\Boot\x"] {
            assert_eq!(protection_with(p, &sp).0, Prot::Block, "{p}");
        }
    }

    #[test]
    fn warns_app_data() {
        let sp = system_paths(&env());
        for p in [r"C:\Users\Ade\AppData\Local\Docker", r"C:\ProgramData\Something", r"C:\Users\Ade\AppData\Roaming\Code\Cache"] {
            assert_eq!(protection_with(p, &sp).0, Prot::Warn, "{p}");
        }
    }

    #[test]
    fn allows_user_stuff() {
        let sp = system_paths(&env());
        for p in [r"C:\Users\Ade\Downloads\big.iso", r"C:\Users\Ade\Documents\old", r"D:\Games\Old",
                  r"C:\dev\proj\node_modules", r"C:\Windows.old", r"C:\Users\Ade\Videos\x.mp4", r"C:\WindowsApps2"] {
            assert_eq!(protection_with(p, &sp).0, Prot::Ok, "{p}");
        }
    }

    #[test]
    fn advice_levels() {
        let sp = system_paths(&env());
        let s = |v: &[&str]| v.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        let cases: Vec<(&str, bool, Option<Vec<String>>, &str)> = vec![
            (r"C:\dev\app\node_modules", true, Some(vec![]), SAFE),
            (r"C:\dev\app\vendor", true, Some(s(&["composer.json", "app"])), SAFE),
            (r"C:\stuff\vendor", true, Some(s(&["readme.txt"])), CAUTION),
            (r"C:\dev\phx\deps", true, Some(s(&["mix.exs"])), SAFE),
            (r"C:\dev\phx\_build", true, Some(s(&["mix.exs"])), SAFE),
            (r"C:\dev\api\bin", true, Some(s(&["Api.csproj"])), SAFE),
            (r"C:\dev\app\.git", true, Some(vec![]), DONT),
            (r"C:\Users\Ade\AppData\Local\Temp", true, Some(vec![]), SAFE),
            (r"C:\Users\Ade\AppData\Local\Temp\x.dat", false, None, SAFE),
            (r"C:\Windows", true, Some(vec![]), DONT),
            (r"C:\Program Files\App", true, Some(vec![]), DONT),
            (r"C:\pagefile.sys", false, None, DONT),
            (r"C:\Users\Ade\AppData\Local\Slack", true, Some(vec![]), CAUTION),
            (r"C:\Users\Ade\OneDrive\Photos", true, Some(vec![]), CAUTION),
            (r"C:\Users\Ade\Downloads\ubuntu.iso", false, None, CAUTION),
            (r"C:\Users\Ade\AppData\Local\Docker\wsl\disk\docker_data.vhdx", false, None, CAUTION),
            (r"C:\Users\Ade\AppData\Local\Google\Chrome\User Data\Default\Cache", true, Some(vec![]), SAFE),
            (r"D:\RandomStuff", true, Some(vec![]), UNKNOWN),
            (r"D:\RandomStuff\thing.xyz", false, None, UNKNOWN),
        ];
        for (p, d, sib, want) in cases {
            let a = advise_with(p, d, sib.as_deref(), &sp);
            assert_eq!(a.level, want, "{p}: {a:?}");
            assert!(!a.what.is_empty() && !a.happens.is_empty());
        }
        assert!(advise_with(r"D:\RandomStuff", true, Some(&[]), &sp).happens.to_lowercase().contains("check"));
    }

    #[test]
    fn sibling_check_on_disk() {
        let t = tempfile::tempdir().unwrap();
        let proj = t.path().join("proj");
        fs::create_dir_all(proj.join("vendor")).unwrap();
        fs::write(proj.join("composer.json"), b"{}").unwrap();
        let a = advise(&proj.join("vendor").to_string_lossy(), true);
        assert_eq!(a.level, SAFE);
    }

    #[test]
    fn shadow_storage() {
        let text = "vssadmin 1.1\n\nShadow Copy Storage association\n   For volume: (C:)\\\\?\\Volume{abc}\\\n   Shadow Copy Storage volume: (C:)\\\\?\\Volume{abc}\\\n   Used Shadow Copy Storage space: 24.5 GB (5%)\n   Allocated Shadow Copy Storage space: 25.1 GB (5%)\n   Maximum Shadow Copy Storage space: 47.6 GB (10%)\n\nShadow Copy Storage association\n   For volume: (D:)\\\\?\\Volume{def}\\\n   Used Shadow Copy Storage space: 512 MB (1%)\n";
        let r = parse_shadow_storage(text);
        assert_eq!(r.len(), 2);
        assert_eq!(r[0].0, "C:");
        assert_eq!(r[0].1, (24.5 * 1024f64.powi(3)) as u64);
        assert_eq!(r[0].3, (47.6 * 1024f64.powi(3)) as u64);
        assert_eq!(r[1].1, 512 * 1024 * 1024);
    }

    #[test]
    fn sizes_and_paths() {
        assert_eq!(human_size(0), "0 B");
        assert_eq!(human_size(1536), "1.5 KB");
        assert_eq!(human_size(128 * 1024u64.pow(3)), "128.0 GB");
        assert_eq!(norm_win(r"C:/Users//Ade\"), r"c:\users\ade");
        assert_eq!(norm_win("C:"), r"c:\");
        assert_eq!(parent_dir(r"C:\a\b"), r"C:\a");
        assert_eq!(parent_dir(r"C:\a"), r"C:\");
        assert!(inside(r"c:\windows\x", r"c:\windows"));
        assert!(!inside(r"c:\windows.old", r"c:\windows"));
    }

    #[test]
    fn culprits_expand_and_have_advice() {
        let items = culprit_definitions(&env());
        let temp = items.iter().find(|c| c.key == "temp").unwrap();
        assert_eq!(temp.paths, vec![r"C:\Users\Ade\AppData\Local\Temp".to_string()]);
        assert_eq!(items.iter().find(|c| c.key == "hiberfil").unwrap().paths, vec![r"C:\hiberfil.sys".to_string()]);
        for c in &items {
            assert!(c.paths.iter().all(|p| !p.contains('%') || p.contains("%PUBLIC%")), "{}", c.key);
            assert_ne!(culprit_advice(c.key).level, UNKNOWN, "{}", c.key);
        }
    }

    #[test]
    fn delete_handles_readonly_and_links() {
        let t = tempfile::tempdir().unwrap();
        let keep = t.path().join("keep");
        fs::create_dir_all(&keep).unwrap();
        fs::write(keep.join("precious.txt"), b"x").unwrap();
        let gone = t.path().join("gone");
        fs::create_dir_all(gone.join("sub")).unwrap();
        let ro = gone.join("sub").join("ro.txt");
        fs::write(&ro, b"x").unwrap();
        let mut p = fs::metadata(&ro).unwrap().permissions();
        p.set_readonly(true);
        fs::set_permissions(&ro, p).unwrap();
        // a junction inside the folder must be removed without touching its target
        let status = std::process::Command::new("cmd").args(["/c", "mklink", "/J"])
            .arg(gone.join("link")).arg(&keep).output().unwrap();
        assert!(status.status.success());
        // the junction is not counted
        assert_eq!(path_size(&gone.to_string_lossy(), None), 1);
        assert_eq!(path_size(&ro.to_string_lossy(), None), 1);
        let r = delete_permanently(&gone.to_string_lossy());
        assert!(r.ok, "{:?}", r.errors);
        assert!(keep.join("precious.txt").exists());
    }
}
