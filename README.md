<p align="center"><img src="assets/icon-256.png" width="96" alt=""></p>

# Disk Cleaner

A free Windows app that finds what is filling your disk and cleans it up safely.
It removes junk in one click, shows the drive as a map so the big folders stand out,
finds big, old and duplicate files, and reclaims the space Windows keeps for itself.
Every item says whether it is safe to delete and what happens if you do.

## Download

**[Download Disk Cleaner](../../releases/latest)** from the latest release: either
`DiskCleaner.exe` or `DiskCleaner-windows-x64.zip` (the same app, zipped).
It's free and needs nothing else installed. It runs on Windows 10 and 11.

Double-click **DiskCleaner.exe**. Windows SmartScreen may say "Windows protected
your PC" because the exe isn't code-signed: click **More info > Run anyway**.

## What it does

### Smart Clean
Opens straight away and looks for junk that is safe to remove:

- Temporary files (yours and Windows'), keeping anything changed in the last 24 hours
- Windows Update downloads and Delivery Optimization files
- Crash dumps and error reports, thumbnail and graphics shader caches
- Browser caches for Chrome, Edge, Brave, Vivaldi, Opera and Firefox (history,
  passwords, cookies and sign-ins are not touched)
- App caches (Discord, Slack, VS Code, Teams, Spotify...)
- The Recycle Bin, developer package caches (npm, Yarn, pip, NuGet, Composer, Go, Cargo)
  and dependency folders of projects untouched for 3+ months: listed but not ticked
  by default

Tick what you want and press **Clean**. Files that are in use are skipped, links
are never followed, and your own files are never part of Smart Clean.

### Disk Map
Scans a drive or folder with several threads (a whole drive usually takes about a minute) and
shows it as a treemap: each block is a folder or file, sized by how much space it
takes and coloured by whether it is safe to delete. Click a block to look inside.
Below the map, a sortable list shows size, share, safety, file count and date for
everything in the folder. A side panel explains what the selected item is and what
happens if you delete it.

- Folders like Users, your profile and Documents are shown as **Protected**: the
  folder itself can't be deleted, but what's inside can.
- Junctions and symlinks are shown but not followed, so nothing is counted twice.
- OneDrive "online-only" files are left out of the totals, because they aren't on the disk.
- The summary compares the drive's used space with what the scan found, and points to
  System Space for the rest (restore points, protected folders).

### Big & Old Files
- **Large & old files**: filter by size (10 MB to 1 GB), by how long since a file
  changed (3 months to 2 years), by type (videos, archives, installers, disk images,
  documents, images, audio, data) and by name.
- **Duplicates**: finds exact copies of your videos, photos, music, documents,
  archives, installers and disk images by comparing their contents. App, program and project
  folders are left out, because their copies are needed. Hard links count as one file.
  **Select extra copies** keeps the oldest copy of each, and the app won't let you
  delete every copy.
- **Project folders**: `node_modules`, `vendor`, `target`, `.next`, `.gradle`, `__pycache__`
  and other folders that come back with `npm install`, `composer install` or a build, with
  when the project was last worked on.
- **Ask an AI about a file**: the question-mark button on each file (and **Copy question
  for AI** in the Disk Map) copies a ready-made question with the file's name, path, size,
  date and the app's own rating. Paste it into ChatGPT, Claude or any AI chat to find out what
  the file is, whether it's safe to delete and what happens after you delete it.

### Security Check
Warning signs on your PC. It isn't an antivirus: Microsoft Defender does the malware
scanning, and a clean result doesn't prove a file is safe. Nothing is changed or sent anywhere.
- **Microsoft Defender**: whether it's on, when its virus definitions were updated, and the
  threats it has found. **Quick scan with Defender** runs Defender's own quick scan, and
  **Scan** (on any flagged file, startup program or Disk Map item) asks Defender to scan just that.
- **Files that need a closer look**, in Downloads, Desktop, Documents and email attachments:
  fake file types (`invoice.pdf.exe`), hidden text-direction characters, long runs of spaces
  that hide a file's real type, scripts and shortcuts that arrived by download or email, Office files
  with macros from the internet, and programs that aren't signed, or whose signature is broken.
  Each shows where it was downloaded from, when Windows recorded that.
- **Starts with Windows**: every startup entry (registry, Startup folders and scheduled tasks
  that aren't Microsoft's own), who signed the program, and red flags such as hidden PowerShell
  commands, programs running from Temp or Downloads, and copies of Windows file names outside Windows.

### System Space
One-click fixes for space Windows keeps for itself, using Windows' own tools. Each
fix says what it changes before it runs, and asks Windows for admin rights only when needed:

| Fix | What it runs |
|---|---|
| Shrink or turn off the hibernation file | `powercfg /h /type reduced` or `powercfg /h off` (undo on the same card) |
| Limit restore points to 5% of the drive, or delete the oldest | `vssadmin resize shadowstorage`, `vssadmin delete shadows /oldest` |
| Windows Update Cleanup | Windows Disk Cleanup (`cleanmgr /sagerun`) with only the update handlers ticked |
| Clean up the component store | `DISM /Online /Cleanup-Image /StartComponentCleanup` |
| Remove the previous Windows installation (when there is one) | Windows Disk Cleanup, previous installation handlers |
| Compact WSL and Docker virtual disks | `wsl --shutdown`, then `diskpart compact vdisk` on each `.vhdx` (data is kept) |
| Remove unused Docker images | `docker system prune -a -f` (volumes are kept) |
| Page file, Storage Sense | opens the Windows settings |

Below the fixes, **Everything else using space** measures every other common space
user (Android emulators, phone backups, IDE caches, the Windows Installer cache...)
and shows the safe way to reclaim each one, with a **Copy command** button.

### Deleting safely
- Every item has a **Safe to delete?** label: Safe, Caution, Don't delete, Check first
  or Protected.
- **Del** moves the selection to the Recycle Bin, and **Shift+Del** deletes it permanently.
  Both open a confirmation dialog that lists what happens for each item. For anything
  marked Don't delete, or more than 10 GB deleted permanently, you have to tick an
  extra box first.
- Never deleted: drive roots, `Windows`, `Program Files`, `System Volume Information`,
  `$Recycle.Bin`, `Recovery`, `Boot`, `ProgramData\Microsoft`, `pagefile.sys`,
  `hiberfil.sys`, `swapfile.sys`, and the profile, `AppData`, `Documents`, `Desktop` and
  `Downloads` folders themselves.

Light and dark themes follow Windows; switch them at the bottom of the sidebar.

## Run from source

Disk Cleaner is written in Rust with [Tauri](https://tauri.app). The window is HTML
shown in Microsoft Edge WebView2, which is part of Windows 10 and 11.

1. Install Rust from https://rustup.rs and, when it asks, the Visual Studio C++ Build Tools.
2. Double-click **run.bat** (or run `cargo run --manifest-path src-tauri/Cargo.toml`).
   Add `--debug` to open the web inspector: `run.bat --debug`.

## Build it yourself

Double-click **build.bat**. It writes two files to `dist\`:

- `DiskCleaner.exe`: a single file that runs on any Windows 10/11 PC.
- `DiskCleaner-windows-x64.zip`: the same exe with this README and the license.
  Some browsers and antivirus programs are less suspicious of a zip than of a bare exe.

## Tests

`cargo test --manifest-path src-tauri/Cargo.toml`

They cover the Safe to delete? rules, protected paths, scanning totals, link and
junction handling, the largest-files list, cancel, access-denied folders, deleting
(including read-only files and junctions), `vssadmin` parsing, Smart Clean (age filter,
links never followed, empty folders removed), the big/old file filters, duplicates
(including hard links and the own-files-only rule), unused project folders and the
PowerShell scripts behind System Space.

## Files

- `ui/`: the interface (`index.html`, `style.css`, `app.js`; `bridge.js` connects it to Rust)
- `src-tauri/src/main.rs`: opens the window
- `src-tauri/src/api.rs`: everything the page can ask for
- `src-tauri/src/scan.rs`: the parallel folder scan
- `src-tauri/src/rules.rs`: safety rules, advice, deleting, the "where did my space go" list
- `src-tauri/src/cleanup.rs`: Smart Clean, big/old/duplicate finders
- `src-tauri/src/fixes.rs`: System Space fixes
- `src-tauri/src/win.rs`: the Windows API calls
- `assets/`: the app icon
- `run.bat`, `build.bat`: run from source / build the exe and zip
- `LICENSE`: MIT license

## License

MIT. See [LICENSE](LICENSE).
