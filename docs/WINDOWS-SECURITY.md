# Check a Windows download

If SmartScreen says "Windows protected your PC", leave the file unopened while you check it. Do the same if your browser flags an uncommon download or your antivirus quarantines it. Check the installer and the portable executable separately.

The portable Windows build uses PyInstaller to extract files at startup. The [installer](../installer/cyber-controller.iss) uses a folder build and offers separate Bluetooth LE, USB radio and Wi-Fi tool components. The program accesses serial ports and the network and can write to removable drives. Packaging and an unknown publisher may contribute to warnings. None of these facts establishes why a scanner flagged a particular file.

## Compare the checksum

Find the entry for your exact filename in the release's `SHA256SUMS.txt`. In PowerShell, replace the example filename with the one you downloaded.

```powershell
Get-FileHash .\cyber-controller-vX.Y.Z-windows-x64.exe -Algorithm SHA256
```

If the hashes differ, do not run the file. A match means the bytes agree with the published checksum. It does not verify the publisher's identity or rule out malicious code.

## Read the scan report

Look for a report on that exact file in the release notes. If there isn't one, [search VirusTotal by SHA-256](https://www.virustotal.com/gui/home/search) to avoid uploading the file. Check which engines flagged it and what they reported. Generic labels can be false positives, but a low count alone doesn't tell you whether a file is safe.

### Historical results for v1.4.0

These counts apply only to the files listed.

| File | Detections | Flagged by |
|------|-----------|------------|
| `cyber-controller-v1.4.0-windows-x64.exe` | 4 / 74 | APEX, Bkav, Gridinsoft, Zillya |
| `cyber-controller-v1.4.0-linux-x64` | 0 / 74 | None reported |
| `cyber-controller-v1.4.0-linux-arm64` | 0 / 74 | None reported |
| `cyber-controller-v1.4.0-macos-arm64` | 0 / 74 | None reported |

A later scan may give different results. If you cannot resolve a warning, do not run the file. Report a suspected security problem privately as described in [SECURITY.md](../SECURITY.md).

## Build from the checkout

Review the source and the matching revision's [Windows build requirements](../requirements-build-windows.txt). From the project root in a clean Python 3.12 environment, run the following commands.

```powershell
python -m pip install --no-deps -r requirements-build-windows.txt
python -m pip check
python build.py
```

The default Windows output is `dist/CyberController.exe`. Use `python build.py --onedir` for the folder layout used by the installer. A local build need not have the same hash as a release download.

> Use Cyber Controller only for lawful, owner-authorized work on hardware and networks you own or have explicit permission to test.
