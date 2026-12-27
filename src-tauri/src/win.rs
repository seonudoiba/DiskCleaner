//! The few Windows API calls the app needs, declared by hand.

use std::ffi::c_void;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::process::Command;

pub fn wide(s: &str) -> Vec<u16> {
    std::ffi::OsStr::new(s).encode_wide().chain(Some(0)).collect()
}

#[repr(C)]
struct ShFileOp {
    hwnd: *mut c_void,
    func: u32,
    from: *const u16,
    to: *const u16,
    flags: u16,
    aborted: i32,
    name_mappings: *mut c_void,
    progress_title: *const u16,
}

#[repr(C)]
struct RecycleBinInfo {
    cb: u32,
    size: i64,
    items: i64,
}

#[repr(C)]
struct ShellExecuteInfo {
    cb: u32,
    mask: u32,
    hwnd: *mut c_void,
    verb: *const u16,
    file: *const u16,
    params: *const u16,
    dir: *const u16,
    show: i32,
    inst_app: *mut c_void,
    id_list: *mut c_void,
    class: *const u16,
    hkey_class: *mut c_void,
    hot_key: u32,
    icon_or_monitor: *mut c_void,
    process: *mut c_void,
}

#[repr(C)]
#[derive(Default)]
struct ByHandleFileInfo {
    attrs: u32,
    created: [u32; 2],
    accessed: [u32; 2],
    written: [u32; 2],
    volume_serial: u32,
    size_high: u32,
    size_low: u32,
    links: u32,
    index_high: u32,
    index_low: u32,
}

#[link(name = "shell32")]
extern "system" {
    fn SHFileOperationW(op: *mut ShFileOp) -> i32;
    fn ShellExecuteW(hwnd: *mut c_void, op: *const u16, file: *const u16, params: *const u16,
                     dir: *const u16, show: i32) -> isize;
    fn ShellExecuteExW(info: *mut ShellExecuteInfo) -> i32;
    fn SHQueryRecycleBinW(root: *const u16, info: *mut RecycleBinInfo) -> i32;
    fn SHEmptyRecycleBinW(hwnd: *mut c_void, root: *const u16, flags: u32) -> i32;
    fn IsUserAnAdmin() -> i32;
}

#[link(name = "kernel32")]
extern "system" {
    fn GetLogicalDrives() -> u32;
    fn GetDriveTypeW(root: *const u16) -> u32;
    fn GetDiskFreeSpaceExW(path: *const u16, avail: *mut u64, total: *mut u64, free: *mut u64) -> i32;
    fn WaitForSingleObject(h: *mut c_void, ms: u32) -> u32;
    fn GetExitCodeProcess(h: *mut c_void, code: *mut u32) -> i32;
    fn CloseHandle(h: *mut c_void) -> i32;
    fn GetFileInformationByHandle(h: *mut c_void, info: *mut ByHandleFileInfo) -> i32;
    fn MultiByteToWideChar(cp: u32, flags: u32, src: *const u8, len: i32, dst: *mut u16, dst_len: i32) -> i32;
}

/// Text from console programs that is not UTF-8: it is in the OEM code page.
pub fn oem_to_string(raw: &[u8]) -> String {
    if raw.is_empty() {
        return String::new();
    }
    const CP_OEMCP: u32 = 1;
    let n = unsafe { MultiByteToWideChar(CP_OEMCP, 0, raw.as_ptr(), raw.len() as i32, std::ptr::null_mut(), 0) };
    if n <= 0 {
        return String::from_utf8_lossy(raw).to_string();
    }
    let mut buf = vec![0u16; n as usize];
    unsafe { MultiByteToWideChar(CP_OEMCP, 0, raw.as_ptr(), raw.len() as i32, buf.as_mut_ptr(), n) };
    String::from_utf16_lossy(&buf)
}

pub fn is_admin() -> bool {
    unsafe { IsUserAnAdmin() != 0 }
}

/// Fixed, removable and RAM drives, like "C:\".
pub fn list_drives() -> Vec<String> {
    let mask = unsafe { GetLogicalDrives() };
    let mut out = Vec::new();
    for i in 0..26u32 {
        if mask & (1 << i) != 0 {
            let d = format!("{}:\\", (b'A' + i as u8) as char);
            let t = unsafe { GetDriveTypeW(wide(&d).as_ptr()) };
            if matches!(t, 2 | 3 | 6) {
                out.push(d);
            }
        }
    }
    out
}

/// (total, used, free) bytes of the drive holding `path`.
pub fn drive_usage(path: &str) -> Option<(u64, u64, u64)> {
    let (mut avail, mut total, mut free) = (0u64, 0u64, 0u64);
    let ok = unsafe { GetDiskFreeSpaceExW(wide(path).as_ptr(), &mut avail, &mut total, &mut free) };
    if ok == 0 {
        return None;
    }
    Some((total, total.saturating_sub(free), avail))
}

/// Move to the Recycle Bin. Windows asks first if it is too big for the bin.
pub fn recycle(path: &str) -> Result<(), String> {
    let mut from = wide(path);
    from.push(0); // double-null terminated list
    const FO_DELETE: u32 = 3;
    let flags: u16 = 0x40 /*ALLOWUNDO*/ | 0x10 /*NOCONFIRMATION*/ | 0x4000 /*WANTNUKEWARNING*/
        | 0x4 /*SILENT*/ | 0x400 /*NOERRORUI*/;
    let mut op = ShFileOp {
        hwnd: std::ptr::null_mut(), func: FO_DELETE, from: from.as_ptr(), to: std::ptr::null(),
        flags, aborted: 0, name_mappings: std::ptr::null_mut(), progress_title: std::ptr::null(),
    };
    let rc = unsafe { SHFileOperationW(&mut op) };
    if op.aborted != 0 {
        return Err("Cancelled.".into());
    }
    if rc == 0 && std::fs::symlink_metadata(path).is_err() {
        return Ok(());
    }
    Err(format!("Windows could not recycle it (in use or access denied, code {rc})."))
}

/// (bytes, items) in all Recycle Bins.
pub fn recycle_bin_size() -> Option<(u64, u64)> {
    let mut info = RecycleBinInfo { cb: std::mem::size_of::<RecycleBinInfo>() as u32, size: 0, items: 0 };
    let hr = unsafe { SHQueryRecycleBinW(std::ptr::null(), &mut info) };
    (hr == 0).then(|| (info.size.max(0) as u64, info.items.max(0) as u64))
}

/// Empty the Recycle Bin without Windows' own prompt (the app asked already).
pub fn empty_recycle_bin() -> bool {
    // SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
    unsafe { SHEmptyRecycleBinW(std::ptr::null_mut(), std::ptr::null(), 7) == 0 }
}

/// Start this exe again with the UAC prompt.
pub fn relaunch_as_admin() -> bool {
    let exe = match std::env::current_exe() {
        Ok(p) => p.to_string_lossy().to_string(),
        Err(_) => return false,
    };
    let rc = unsafe {
        ShellExecuteW(std::ptr::null_mut(), wide("runas").as_ptr(), wide(&exe).as_ptr(),
                      std::ptr::null(), std::ptr::null(), 1)
    };
    rc > 32
}

/// Run a program with admin rights (UAC) and wait for it. Ok(exit code), or Err if
/// the person said No / Windows refused.
pub fn run_elevated_wait(file: &str, params: &str) -> Result<u32, String> {
    let (verb, f, p) = (wide("runas"), wide(file), wide(params));
    let mut info = ShellExecuteInfo {
        cb: std::mem::size_of::<ShellExecuteInfo>() as u32,
        mask: 0x40 | 0x100, // SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
        hwnd: std::ptr::null_mut(), verb: verb.as_ptr(), file: f.as_ptr(), params: p.as_ptr(),
        dir: std::ptr::null(), show: 0, inst_app: std::ptr::null_mut(), id_list: std::ptr::null_mut(),
        class: std::ptr::null(), hkey_class: std::ptr::null_mut(), hot_key: 0,
        icon_or_monitor: std::ptr::null_mut(), process: std::ptr::null_mut(),
    };
    if unsafe { ShellExecuteExW(&mut info) } == 0 {
        let e = std::io::Error::last_os_error();
        return Err(if e.raw_os_error() == Some(1223) {
            "Cancelled: Windows asked for admin rights and the answer was No.".into()
        } else {
            format!("Windows could not start the command with admin rights ({e}).")
        });
    }
    if info.process.is_null() {
        return Ok(0);
    }
    let mut code = 0u32;
    unsafe {
        WaitForSingleObject(info.process, 0xFFFF_FFFF);
        GetExitCodeProcess(info.process, &mut code);
        CloseHandle(info.process);
    }
    Ok(code)
}

/// (volume serial, file index): the same for every hard link to one file.
pub fn file_id(path: &str) -> Option<(u32, u64)> {
    let f = std::fs::File::open(path).ok()?;
    let mut info = ByHandleFileInfo::default();
    let ok = unsafe { GetFileInformationByHandle(f.as_raw_handle() as *mut c_void, &mut info) };
    (ok != 0).then(|| (info.volume_serial, ((info.index_high as u64) << 32) | info.index_low as u64))
}

pub fn open_in_explorer(path: &str) {
    let p = path.replace('/', "\\");
    let is_dir = std::fs::metadata(&p).map(|m| m.is_dir()).unwrap_or(false);
    let _ = if is_dir {
        Command::new("explorer").arg(&p).spawn()
    } else {
        Command::new("explorer").raw_arg(format!("/select,\"{p}\"")).spawn()
    };
}

/// ms-settings: links and similar, opened by Windows.
pub fn shell_open(target: &str) {
    unsafe {
        ShellExecuteW(std::ptr::null_mut(), wide("open").as_ptr(), wide(target).as_ptr(),
                      std::ptr::null(), std::ptr::null(), 1);
    }
}
