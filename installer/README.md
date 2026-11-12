# Windows installer (Inno Setup)

This builds a real Windows installer so Cyber Controller shows up under **Settings → Apps → Installed apps**
with a proper icon and an uninstaller — instead of a loose `.exe` the user has to manage by hand.

## What it does
- Packages a **`--onedir`** PyInstaller build (instant startup; no ~15 s self-extract).
- Installs per-user to `%LOCALAPPDATA%\Programs\CyberController` (**no admin/UAC prompt**).
- Creates Start-menu (and optional desktop) shortcuts.
- Registers the standard **Add/Remove Programs** keys automatically (Inno writes `DisplayName`,
  `DisplayVersion`, `Publisher`, `DisplayIcon`, `UninstallString`, `InstallLocation`, `EstimatedSize`), so
  the app appears in *Installed apps* and uninstalls cleanly.
- On an upgrade it empties the old `_internal` folder first, so no file of the previous version stays behind.
- It will not install over, or uninstall, a Cyber Controller that is running. It asks for it to be closed.
- Uninstalling leaves your settings and data in `%USERPROFILE%\.cyber-controller` alone.

## Build it locally
```bat
:: 1) produce the folder build the installer packages
python build.py --onedir

:: 2) compile the installer (needs Inno Setup 6 — https://jrsoftware.org/isdl.php)
iscc /DMyAppVersion=2.1.0-beta.1 installer\cyber-controller.iss
```
Output: `installer\Output\cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe`.

CI does the same on every release (see `.github/workflows/build-release.yml`).

## Check it
```bat
python scripts\check_installer.py installer\Output\cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe ^
    --expect-version 2.1.0-beta.1 --dir %TEMP%\cc-installer-check
```
This installs silently into the folder you name, starts the installed app without a window and asks it
for its pages, installs again over it, checks that nothing of the first install is left in `_internal`,
checks that the installer refuses while the app runs, and uninstalls.

Run it against the real installer only on a machine that has no Cyber Controller you care about: it
installs and uninstalls the same app. To try an installer on your own machine, build one with an
identity of its own, and pass the same id to the check:
```bat
iscc /DMyAppVersion=2.1.0-beta.1 "/DMyAppId={{11111111-2222-3333-4444-555555555555}" ^
     "/DMyAppName=Cyber Controller Test" /DMyAppDirName=CyberControllerTest installer\cyber-controller.iss
python scripts\check_installer.py <the installer> --expect-version 2.1.0-beta.1 --dir <a folder> ^
    --app-id "{11111111-2222-3333-4444-555555555555}"
```

## Not done here (cert-gated)
The installer is **not code-signed**. An unsigned installer still triggers SmartScreen until an **OV/EV
code-signing certificate** is applied (`signtool sign /fd sha256 ...` on `Output\*.exe`). That's the real
fix for the "Windows protected your PC" prompt — see [`../docs/WINDOWS-SECURITY.md`](../docs/WINDOWS-SECURITY.md).
