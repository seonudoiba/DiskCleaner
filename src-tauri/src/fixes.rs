//! System Space: the built-in, supported ways to shrink what Windows keeps.
//! Each action is a PowerShell script, run with admin rights (UAC) when needed.

use crate::rules::{self, Env, CAUTION, DONT, SAFE};
use serde_json::{json, Value};
use std::os::windows::process::CommandExt;
use std::process::Command;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const NO_WINDOW: u32 = 0x0800_0000;

fn b64(data: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for c in data.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for k in 0..4 {
            if k <= c.len() {
                out.push(T[(n >> (18 - 6 * k) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

fn encoded(script: &str) -> String {
    let utf16: Vec<u8> = script.encode_utf16().flat_map(|u| u.to_le_bytes()).collect();
    b64(&utf16)
}

const PS_ARGS: &str = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand";

/// Run PowerShell with this process's rights. (exit code, output)
pub fn run_ps(script: &str) -> (i32, String) {
    let out = Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", &encoded(script)])
        .creation_flags(NO_WINDOW)
        .output();
    match out {
        Ok(o) => (o.status.code().unwrap_or(-1), rules::decode(&[o.stdout, o.stderr].concat())),
        Err(e) => (-1, e.to_string()),
    }
}

/// Run a script, asking Windows for admin rights first if `admin` and we don't have them.
pub fn run_powershell(script: &str, admin: bool) -> (bool, String) {
    if !admin || crate::win::is_admin() {
        let (rc, out) = run_ps(script);
        return (rc == 0, out);
    }
    let out_path = std::env::temp_dir().join(format!("diskcleaner_{}_{}.txt", std::process::id(),
                                                     std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0)));
    let safe_out = out_path.to_string_lossy().replace('\'', "''");
    let wrapped = format!("$ErrorActionPreference = 'Continue'\n$global:LASTEXITCODE = 0\n& {{\n{script}\n}} *>&1 | Out-File -LiteralPath '{safe_out}' -Encoding utf8 -Width 400\nexit $LASTEXITCODE\n");
    let params = format!("{PS_ARGS} {}", encoded(&wrapped));
    let res = crate::win::run_elevated_wait("powershell.exe", &params);
    let output = std::fs::read(&out_path).map(|b| rules::decode(&b)).unwrap_or_default();
    let _ = std::fs::remove_file(&out_path);
    match res {
        Ok(code) => (code == 0, output),
        Err(msg) => (false, msg),
    }
}

#[derive(Clone)]
pub struct FixAction {
    pub key: &'static str,
    pub label: &'static str,
    pub script: String,
    pub admin: bool,
    pub confirm: &'static str,
    pub danger: bool,
    pub long: bool,
    pub primary: bool,
}

fn act(key: &'static str, label: &'static str, script: impl Into<String>, confirm: &'static str) -> FixAction {
    FixAction { key, label, script: script.into(), admin: true, confirm, danger: false, long: false, primary: false }
}

impl FixAction {
    fn primary(mut self) -> Self { self.primary = true; self }
    fn long(mut self) -> Self { self.long = true; self }
    fn danger(mut self) -> Self { self.danger = true; self }
    fn user(mut self) -> Self { self.admin = false; self }
    fn to_json(&self) -> Value {
        json!({"key": self.key, "label": self.label, "admin": self.admin, "confirm": self.confirm,
               "danger": self.danger, "long": self.long, "primary": self.primary})
    }
}

#[derive(Clone)]
pub struct Fix {
    pub key: &'static str,
    pub title: &'static str,
    pub explain: &'static str,
    pub size: Option<u64>,
    pub size_label: String,
    pub state: &'static str,
    pub actions: Vec<FixAction>,
    pub level: &'static str,
}

impl Fix {
    fn new(key: &'static str, title: &'static str, explain: &'static str, size: Option<u64>, level: &'static str) -> Fix {
        Fix { key, title, explain, size, size_label: String::new(), state: "", actions: vec![], level }
    }
    pub fn to_json(&self) -> Value {
        json!({"key": self.key, "title": self.title, "explain": self.explain, "size": self.size,
               "sizeLabel": self.size_label, "state": self.state, "level": self.level,
               "actions": self.actions.iter().map(|a| a.to_json()).collect::<Vec<_>>()})
    }
}

const SAGE_ID: u32 = 4242;
const VOLUME_CACHES: &str = r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\VolumeCaches";

/// Windows Disk Cleanup (cleanmgr) run with only the given handlers ticked.
pub fn cleanmgr_script(handlers: &[&str], drive: &str) -> String {
    let names = handlers.iter().map(|h| format!("'{}'", h.replace('\'', "''"))).collect::<Vec<_>>().join(", ");
    let letter = &drive[..1];
    format!("$root = '{VOLUME_CACHES}'\n\
Get-ChildItem $root | ForEach-Object {{ Remove-ItemProperty -LiteralPath $_.PSPath -Name StateFlags{SAGE_ID} -ErrorAction SilentlyContinue }}\n\
$set = 0\n\
foreach ($h in @({names})) {{\n\
  $k = Join-Path $root $h\n\
  if (Test-Path -LiteralPath $k) {{ New-ItemProperty -LiteralPath $k -Name StateFlags{SAGE_ID} -Value 2 -PropertyType DWord -Force | Out-Null; $set++ }}\n\
}}\n\
if ($set -eq 0) {{ 'Nothing to clean on this PC.'; exit 0 }}\n\
$before = (Get-PSDrive '{letter}').Free\n\
Start-Process cleanmgr.exe -ArgumentList '/sagerun:{SAGE_ID}' -Wait\n\
$after = (Get-PSDrive '{letter}').Free\n\
'Disk Cleanup finished. Free space changed by {{0:N1}} GB.' -f (($after - $before) / 1GB)\n")
}

/// diskpart script that compacts each .vhdx (after shutting WSL down).
pub fn compact_script(files: &[String]) -> String {
    let mut lines = vec!["wsl --shutdown".to_string(), "Start-Sleep -Seconds 3".to_string()];
    for p in files {
        let q = p.replace('"', "");
        lines.extend([
            "$t = New-TemporaryFile".to_string(),
            "@'".into(),
            format!("select vdisk file=\"{q}\""),
            "attach vdisk readonly".into(),
            "compact vdisk".into(),
            "detach vdisk".into(),
            "'@ | Set-Content -LiteralPath $t -Encoding ascii".into(),
            format!("'Compacting {}'", q.replace('\'', "''")),
            "diskpart /s $t".into(),
            "Remove-Item -LiteralPath $t".into(),
        ]);
    }
    lines.join("\n")
}

fn file_size_in_root(root: &str, name: &str) -> Option<u64> {
    // these files are locked, but their directory entries still give the size
    std::fs::read_dir(root).ok()?.flatten()
        .find(|e| e.file_name().to_string_lossy().eq_ignore_ascii_case(name))
        .and_then(|e| e.metadata().ok())
        .map(|m| m.len())
}

fn on_path(exe: &str) -> bool {
    std::env::var_os("PATH").is_some_and(|p| std::env::split_paths(&p).any(|d| {
        ["", ".exe", ".cmd", ".bat"].iter().any(|ext| d.join(format!("{exe}{ext}")).is_file())
    }))
}

pub fn system_fixes() -> Vec<Fix> {
    let env = Env::system();
    let sd = env.system_drive();
    let root = format!("{sd}\\");
    let mut fixes = vec![];

    let hib = file_size_in_root(&root, "hiberfil.sys");
    let mut f = Fix::new("hibernate", "Hibernation file",
        "Windows saves your memory to hiberfil.sys for Hibernate and Fast Startup. It is often 40% of your RAM. Shrinking it keeps Fast Startup; turning it off frees all of it but you lose Hibernate and Fast Startup (the PC boots a little slower).",
        hib, CAUTION);
    if hib.is_some_and(|s| s > 0) {
        f.state = "On";
        f.actions = vec![
            act("reduce", "Shrink it (keep Fast Startup)", "powercfg /h /type reduced",
                "Shrink the hibernation file? Hibernate stops working but Fast Startup keeps working. You can undo it later from this page."),
            act("off", "Turn off hibernation", "powercfg /h off",
                "Turn off hibernation? This frees the whole file. You lose Hibernate and Fast Startup. You can turn it back on from this page.").primary(),
        ];
    } else {
        f.state = "Off";
        f.size_label = "Off".into();
        f.actions = vec![act("on", "Turn hibernation back on", "powercfg /h on", "")];
    }
    fixes.push(f);

    let shadow = rules::shadow_copy_usage();
    let mut f = Fix::new("restore", "System Restore points",
        "Snapshots Windows takes before updates so you can roll back. Windows can let them grow to 10% or more of the drive. Limiting the space keeps the newest points; your own files are never touched.",
        shadow, CAUTION);
    if shadow.is_none() {
        f.size_label = if crate::win::is_admin() { "Off".into() } else { "Needs admin".into() };
    }
    f.actions = vec![
        act("limit5", "Limit to 5% of the drive", format!("vssadmin resize shadowstorage /for={sd} /on={sd} /maxsize=5%"),
            "Limit restore points to 5% of the drive? Windows deletes the oldest points if they don't fit. The newest ones are kept.").primary(),
        act("oldest", "Delete the oldest restore point", format!("vssadmin delete shadows /for={sd} /oldest /quiet"),
            "Delete the oldest restore point? You can no longer roll back to it."),
        act("open", "Open System Protection", "Start-Process SystemPropertiesProtection.exe", "").user(),
    ];
    fixes.push(f);

    let mut f = Fix::new("components", "Windows Update leftovers",
        "Old versions of Windows components and superseded updates. Cleaning them is the built-in, supported way to shrink the WinSxS folder. It can take 5-30 minutes.",
        None, SAFE);
    f.size_label = "Varies".into();
    f.actions = vec![
        act("update", "Run Windows Update Cleanup",
            cleanmgr_script(&["Update Cleanup", "Windows Upgrade Log Files", "Delivery Optimization Files", "Device Driver Packages"], &sd),
            "Run Windows Update Cleanup? Windows Disk Cleanup removes superseded updates. You can't uninstall those old updates afterwards.").primary().long(),
        act("dism", "Clean up component store (DISM)", "Dism.exe /Online /Cleanup-Image /StartComponentCleanup",
            "Run DISM component cleanup? It can take up to 30 minutes. You can't uninstall already-replaced updates afterwards.").long(),
    ];
    fixes.push(f);

    let old: Vec<String> = ["Windows.old", "$Windows.~BT", "$Windows.~WS"].iter().map(|n| format!("{root}{n}"))
        .filter(|p| std::fs::metadata(p).map(|m| m.is_dir()).unwrap_or(false)).collect();
    if !old.is_empty() {
        let size: u64 = old.iter().map(|p| rules::path_size(p, None)).sum();
        let mut f = Fix::new("winold", "Previous Windows installation",
            "Left after a Windows upgrade so you can go back. Once you are happy with this version you can remove it. Windows removes it on its own after about 10 days.",
            (size > 0).then_some(size), CAUTION);
        if size == 0 {
            f.size_label = "Needs admin".into();
        }
        f.actions = vec![act("remove", "Remove previous Windows",
            cleanmgr_script(&["Previous Installations", "Temporary Setup Files", "Windows ESD installation files", "Setup Log Files"], &sd),
            "Remove the previous Windows installation? You can no longer go back to the older version of Windows.").primary().long().danger()];
        fixes.push(f);
    }

    let l = env.or("LOCALAPPDATA", "");
    let mut places: Vec<String> = ["Docker", "wsl", "Packages"].iter().map(|p| rules::join(&l, p)).collect();
    places.push(rules::join(&env.or("ProgramData", r"C:\ProgramData"), "DockerDesktop"));
    let vhdx: Vec<(String, u64)> = rules::find_vhdx(&places, None, 6).into_iter()
        .filter(|(p, _)| p.to_lowercase().ends_with(".vhdx")).collect();
    if !vhdx.is_empty() {
        let size = vhdx.iter().map(|v| v.1).sum();
        let mut f = Fix::new("vhdx", "WSL and Docker virtual disks",
            "Linux distros and Docker Desktop keep everything in .vhdx files that grow but never shrink on their own. Compacting gives back the empty space inside them and keeps all your data.",
            Some(size), CAUTION);
        let files: Vec<String> = vhdx.iter().map(|v| v.0.clone()).collect();
        f.actions = vec![act("compact", "Compact virtual disks", compact_script(&files),
            "Compact the WSL / Docker disks? This shuts down WSL. Quit Docker Desktop first. Your data is kept.").primary().long()];
        if on_path("docker") {
            f.actions.push(act("prune", "Remove unused Docker images", "docker system prune -a -f",
                "Remove all Docker images, stopped containers, networks and build cache that aren't in use? Volumes (database data) are kept. Docker Desktop must be running.").user().danger());
        }
        fixes.push(f);
    }

    let pf = file_size_in_root(&root, "pagefile.sys").unwrap_or(0) + file_size_in_root(&root, "swapfile.sys").unwrap_or(0);
    let mut f = Fix::new("pagefile", "Page file (virtual memory)",
        "Disk space Windows uses as extra memory. Don't delete it. You can set a smaller fixed size, but apps may crash if memory runs out.",
        (pf > 0).then_some(pf), DONT);
    f.actions = vec![act("open", "Open virtual memory settings", "Start-Process SystemPropertiesPerformance.exe", "").user()];
    fixes.push(f);

    let mut f = Fix::new("storagesense", "Storage Sense",
        "Windows can clean temp files and the Recycle Bin automatically on a schedule.", None, SAFE);
    f.size_label = "Settings".into();
    f.actions = vec![act("open", "Open Storage Sense settings", "Start-Process 'ms-settings:storagepolicies'", "").user()];
    fixes.push(f);
    fixes
}

static CACHE: Mutex<Option<(Instant, Vec<Fix>)>> = Mutex::new(None);

pub fn system_fixes_cached(refresh: bool) -> Vec<Fix> {
    let mut c = CACHE.lock().unwrap();
    let stale = c.as_ref().is_none_or(|(t, _)| t.elapsed() > Duration::from_secs(300));
    if refresh || stale {
        *c = Some((Instant::now(), system_fixes()));
    }
    c.as_ref().unwrap().1.clone()
}

/// Run one action of one fix. (ok, output)
pub fn run_fix(fix_key: &str, action_key: &str) -> (bool, String) {
    let fixes = system_fixes_cached(false);
    let action = fixes.iter().find(|f| f.key == fix_key).and_then(|f| f.actions.iter().find(|a| a.key == action_key));
    match action {
        Some(a) => run_powershell(&a.script, a.admin),
        None => (false, "That action is no longer available. Refresh the page.".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_matches_known_values() {
        assert_eq!(b64(b""), "");
        assert_eq!(b64(b"f"), "Zg==");
        assert_eq!(b64(b"fo"), "Zm8=");
        assert_eq!(b64(b"foo"), "Zm9v");
        assert_eq!(b64(b"foobar"), "Zm9vYmFy");
    }

    #[test]
    fn powershell_round_trip() {
        let (rc, out) = run_ps("'héllo ' + (1+2); exit 3");
        assert_eq!(rc, 3);
        assert!(out.contains("héllo 3"), "{out}");
    }

    #[test]
    fn scripts_are_well_formed() {
        let s = cleanmgr_script(&["Update Cleanup", "It's"], "C:");
        assert!(s.contains("'Update Cleanup', 'It''s'"));
        assert!(s.contains("/sagerun:4242"));
        assert!(s.contains("Get-PSDrive 'C'"));
        let c = compact_script(&[r#"C:\a "b"\ext4.vhdx"#.into()]);
        assert!(c.starts_with("wsl --shutdown"));
        assert!(c.contains(r#"select vdisk file="C:\a b\ext4.vhdx""#));
    }

    #[test]
    fn fixes_list_has_known_cards() {
        let keys: Vec<_> = system_fixes().iter().map(|f| f.key).collect();
        for k in ["hibernate", "restore", "components", "pagefile", "storagesense"] {
            assert!(keys.contains(&k), "{k}");
        }
    }
}
