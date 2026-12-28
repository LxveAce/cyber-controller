# Windows installer (Inno Setup)

Setup adds Cyber Controller to Settings > Apps > Installed apps, where you can uninstall it.
The app's `.exe` and its dependencies share one installation folder.

## What Setup installs

- The PyInstaller `--onedir` build skips self-extraction at startup. If extraction takes
  15 seconds on your computer, the folder build saves that time on each launch.
- By default, Setup installs for the current user in `%LOCALAPPDATA%\Programs\CyberController`
  without requesting administrator rights.
- Setup adds Start menu shortcuts and offers a desktop shortcut.
- Inno Setup registers `DisplayName`, `DisplayVersion`, `Publisher`, `DisplayIcon`,
  `UninstallString`, `InstallLocation` and `EstimatedSize` for the Installed apps entry.
- Setup clears `_internal` on upgrade so the app cannot load obsolete files.
- Setup and the uninstaller ask you to close Cyber Controller before they can continue.
- Uninstalling leaves your settings and data in `%USERPROFILE%\.cyber-controller` alone.

## Choose what to install

Setup defaults to Full installation on every run, including upgrades and silent installs.
Keep all components for offline use. To skip a component, clear its box on Select Components.
To add it later, close Cyber Controller and run Setup again.

- Bluetooth LE includes Bleak and its Windows Runtime bindings.
- USB radio support installs PyUSB. On Windows the app lists a USB LoRa radio through the
  libusb 1.0 library and opens it through the WinUSB driver. Setup installs neither. The LoRa
  page says when the library is missing. A driver problem shows only when you start listening.
- The Wi-Fi audit tools component installs the tool packs and their manifests under
  `_internal\src\config\tools`. Setup lists each tool and version from its manifest.
  The app unpacks a tool only when you enable it.

The Bluetooth LE scanner and LoRa radio status tell you which component to select if
you left one out. On the Crack card, Get tools shows this next to the affected tool.

Setup replaces everything under `_internal` on each upgrade. Clear the same boxes again
if you want to keep a smaller installation.

## Build the installer

Use a clean Python 3.12 environment. Install the versions in `requirements-build-windows.txt`
and run `python -m pip check`. On Windows, `build.py --onedir` calls
`scripts.build_installer.radio_options()` to keep the optional packages in separate
directories and avoid importing USB support at startup.

```bat
:: 1) produce the folder build the installer packages
python build.py --onedir

:: 2) compile the installer and write its receipt (needs Inno Setup 6)
python scripts\build_installer.py --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" --version 2.1.0-beta.3
```

The build writes `installer\Output\cyber-controller-v2.1.0-beta.3-windows-x64-setup.exe`.
The adjacent `.exe.receipt.json` records the setup file's SHA-256, AppId, app name, folder name
and version. The build refuses to reuse an existing setup file or receipt.

If the wrapper reports missing or embedded radio modules, or missing tool pack files, check the
folder build. The wrapper reads the tool names for the components page from the manifests there.
Compiling the Inno script directly skips this check and the receipt.

## Check the installer

The check installs and uninstalls Cyber Controller. Run it against the real installer only
on a computer with no installation you need to keep. Close Cyber Controller first.
Use an empty or absent folder and an app identity that is not already installed.

```bat
python scripts\check_installer.py installer\Output\cyber-controller-v2.1.0-beta.3-windows-x64-setup.exe ^
    --expect-version 2.1.0-beta.3 --dir %TEMP%\cc-installer-check
```

The check first verifies the receipt and setup hash. It refuses a missing or mismatched receipt before
it can run setup or cleanup. The receipt ties the check to this build. It does not sign the installer.

The check installs silently and looks for both radio libraries and the tool packs.
It requests pages from the installed app and checks that the desktop window opens.
During the upgrade test, it puts a file in `_internal` and checks that reinstalling removes it.
It also checks that both Setup and the uninstaller refuse to run while the app is open.
Finally, it uninstalls the app.
An inconclusive desktop-window check fails the overall installer check and blocks release upload.

## Use a separate test identity

To try an installer on your own machine, build one with an identity of its own.
Pass the same id to the check. Replace the placeholders with the setup path and an empty
or absent folder before running the command.

```bat
python scripts\build_installer.py --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" ^
    --version 2.1.0-beta.3 --app-id "{11111111-2222-3333-4444-555555555555}" ^
    --app-name "Cyber Controller Test" --dir-name CyberControllerTest
python scripts\check_installer.py <the installer> --expect-version 2.1.0-beta.3 --dir <a folder> ^
    --app-id "{11111111-2222-3333-4444-555555555555}"
```

`--app-id` only asserts the receipt's identity. It cannot select another identity for the check.
A test identity cannot verify the production installer's first launch, upgrade or uninstall.
Use a separate clean Windows computer for those checks.

On the clean computer, also try a custom upgrade with every optional part cleared. Check that the
app starts and that `_internal\bleak`, `_internal\winrt`, `_internal\usb` and
`_internal\src\config\tools` are absent. Repeat with each part alone, then run the full
installer to restore them all.

## Code signing

The installer is unsigned. Windows SmartScreen can show "Windows protected your PC".
Signing with an OV/EV code-signing certificate (`signtool sign /fd sha256 ...` on
`Output\*.exe`) identifies the publisher. A signature alone does not guarantee that
SmartScreen will skip the warning. See [`../docs/WINDOWS-SECURITY.md`](../docs/WINDOWS-SECURITY.md).
