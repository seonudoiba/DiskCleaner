# Disk Cleaner

A small Windows app that shows what is using your disk, lets you drill into folders
largest-first, and delete what you don't need. It also checks the hidden places
where space usually disappears.

## Download

**[Download DiskCleaner.exe](../../releases/latest)** from the latest release.
It's free and needs nothing else installed. It runs on Windows 10 and 11.

1. Double-click **DiskCleaner.exe**. Windows SmartScreen may say "Windows protected
   your PC" because the exe isn't code-signed: click **More info > Run anyway**.
2. Pick a drive (for example `C:\`) and press **Scan**.
3. Press **Restart as admin (see hidden space)** to include folders that need
   admin rights and to measure System Restore points.

## Run from source

1. Install Python 3.10 or newer from https://www.python.org/downloads/windows/
   (tick **Add python.exe to PATH**). Tkinter comes with it; nothing else is needed.
2. Double-click **run.bat** (or run `py DiskCleaner.py`).

## Build the .exe yourself

Double-click **build.bat**. It installs PyInstaller and writes
`dist\DiskCleaner.exe`, which runs on any Windows 10/11 PC without Python.
Windows SmartScreen may warn the first time because the exe isn't signed:
click **More info > Run anyway**.

## What it does

**Folders tab**
- Fast multi-threaded scan of a drive or folder; every folder sorted largest first.
- Size, % of parent, a bar, file and folder counts; expand to drill down.
- The 40 largest files in each folder are listed; the rest are grouped as "smaller files".
- Junctions and symlinks are shown but not followed, so nothing is counted twice.
- OneDrive "online-only" files are left out of the totals, because they aren't on the disk.
- Folders it can't read are shown in red.
- The summary line compares the drive's used space with what the scan found.
  The difference ("Not visible to scan") is space in System Restore points, protected
  folders and system files.

**Safe to delete? and copying**
- Every row in all three tabs has a **Safe to delete?** label: ✔ Safe, ⚠ Caution,
  ✖ Don't delete, or ? Check first (for folders the app can't identify).
- Select a row to see what it is and what happens if you delete it, for example
  node_modules: "won't run until you run npm install again"; a WSL .vhdx: "you lose
  everything inside that Linux distro"; a OneDrive folder: "also deletes it from the cloud".
- **Ctrl+C** (or right-click > Copy details) copies the selected rows with path, size,
  safety and advice. **Copy all** copies every row of a tab as tab-separated text you
  can paste into Excel or a chat. Right-click > Copy path only copies just the paths.
- The delete confirmation repeats the advice for each item, and asks a second time
  for anything marked Don't delete.

**Deleting**
- **Del** moves the selection to the Recycle Bin (Windows asks before deleting
  permanently if an item is too big for the bin).
- **Shift+Del** deletes permanently, after a confirmation (and a second one for more than 10 GB).
- Space from the Recycle Bin is only freed when you empty it: use **Empty Recycle Bin**.
- Protected and never deleted: drive roots, `Windows`, `Program Files`,
  `Program Files (x86)`, `System Volume Information`, `$Recycle.Bin`, `Recovery`,
  `Boot`, `ProgramData\Microsoft`, `pagefile.sys`, `hiberfil.sys`, `swapfile.sys`,
  and the user profile, `AppData`, `Documents`, `Desktop` and `Downloads` folders
  themselves (you can still delete things inside them).
- Extra warning for anything inside `AppData` or `ProgramData`.

**Where did my space go? tab**
Measures each common hidden space user and shows what it is and the safe way to
reclaim it, with a **Copy command** button:

| Item | Safe way to reclaim |
|---|---|
| hiberfil.sys | `powercfg -h off` (admin) |
| pagefile.sys | System Properties > Performance > Virtual memory |
| System Restore / shadow copies | `vssadmin resize shadowstorage /for=C: /on=C: /maxsize=10GB`, or System Protection > Delete |
| WinSxS | `DISM /Online /Cleanup-Image /StartComponentCleanup` |
| Windows Update downloads, Delivery Optimization, Windows.old | Disk Cleanup or Settings > Storage > Temporary files |
| %TEMP%, Windows\Temp | **Empty this folder** button (files in use are skipped) |
| Recycle Bin | **Empty Recycle Bin** |
| Docker / WSL .vhdx disks | `docker system prune -a --volumes`, `wsl --shutdown`, then `Optimize-VHD` or `diskpart compact vdisk` |
| Hyper-V / VirtualBox / VMware disks | delete old VMs in their own app |
| Android SDK and emulators | Android Studio Device Manager / SDK Manager |
| npm, yarn, pnpm, Composer, pip, NuGet, Gradle, Maven, Cargo, Hex caches | `npm cache clean --force`, `composer clear-cache`, etc. |
| JetBrains, VS Code, Visual Studio caches, browser caches, iPhone backups, Downloads | open the folder and delete what you don't need |

System files are never deleted by the app; it shows the built-in command instead.

**Developer folders tab**
After a scan, lists every `node_modules`, `vendor`, `_build`, `deps`, `.next`,
`.gradle`, `__pycache__` and similar folder over 1 MB with its size, so you can
recycle old projects' dependencies in one go. (Check `vendor` and `deps` folders
before deleting; in PHP and Elixir projects they are re-created by
`composer install` and `mix deps.get`.)

## Tests

`python -m unittest discover tests` (or `python tests\test_core.py`).
They cover the Safe to delete? rules, scanning totals, link handling, the largest-files list, cancel,
access-denied folders, permanent delete (including read-only files), emptying a
folder, protected-path rules for Windows paths, and parsing `vssadmin` output.

## Files

- `DiskCleaner.py` — the app window (Tkinter)
- `diskcleaner_core.py` — scanning, safety rules, deleting, space checks
- `run.bat`, `build.bat` — run with Python / build the exe
- `tests/test_core.py` — unit tests
- `LICENSE` — MIT license

## License

MIT. See [LICENSE](LICENSE).
