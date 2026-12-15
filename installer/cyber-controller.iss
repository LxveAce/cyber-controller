; Inno Setup registers the PyInstaller --onedir build in Installed apps.
; Use scripts/build_installer.py to check the optional components before compilation and
; write the receipt. See installer/README.md for production and test identities.
;
; This build is unsigned. SmartScreen may warn users. Signing installer\Output\*.exe
; with signtool and an OV/EV certificate is a separate step.
; See docs/WINDOWS-SECURITY.md.

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif

; A build with an identity of its own must not default to the real app's folder: installing there
; would empty the real app's _internal folder (see [InstallDelete]).
#ifdef MyAppId
  #ifndef MyAppDirName
    #error A build with its own MyAppId needs its own MyAppDirName
  #endif
  #ifndef MyAppName
    #error A build with its own MyAppId needs its own MyAppName
  #endif
#endif
#ifndef MyAppId
  #define MyAppId "{{8F3C2A14-7B6E-4D59-9C2A-CC0DEADBEEF1}"
#endif
#ifndef MyAppName
  #define MyAppName "Cyber Controller"
#endif
#ifndef MyAppDirName
  #define MyAppDirName "CyberController"
#endif
; The app unpacks a tool only when the user enables it.
; scripts/build_installer.py supplies names and versions from the bundled manifests.
; A direct compile has no manifest data, so it uses the generic component name.
#ifdef MyToolPacks
  #define MyToolsPart "Wi-Fi audit tools (" + MyToolPacks + ")"
#else
  #define MyToolsPart "Wi-Fi audit tools"
#endif
#define MyAppPublisher "LxveAce"
#define MyAppURL "https://cybercontroller.org"
#define MyAppExeName "CyberController.exe"

[Setup]
; Keep this GUID across releases so Setup recognizes upgrades.
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL=https://github.com/LxveAce/cyber-controller/releases
; The default per-user install needs no elevation. The dialog also offers an all-users install.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#MyAppDirName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UsePreviousSetupType=no
; /NOICONS on the command line installs without Start-menu shortcuts. No page offers it.
AllowNoIcons=yes
; The app holds this mutex while it runs (src/app.py). Setup and the uninstaller stop and ask for
; the app to be closed while it exists: a file in use can be neither replaced nor removed.
AppMutex=CyberController_SingleInstance
OutputDir=Output
OutputBaseFilename=cyber-controller-v{#MyAppVersion}-windows-x64-setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
SelectComponentsLabel2=We recommend the full set: these versions are tested together and work offline, with nothing to download later. Clear a part to leave it out. Run Setup again to add it.

[Types]
Name: "full"; Description: "Full installation (recommended)"
Name: "custom"; Description: "Custom installation"; Flags: iscustom

[Components]
Name: "core"; Description: "{#MyAppName}"; Types: full custom; Flags: fixed
Name: "bluetooth"; Description: "Bluetooth LE (Bleak and Windows Runtime)"; Types: full
Name: "usb"; Description: "USB radio support (PyUSB)"; Types: full
Name: "tools"; Description: "{#MyToolsPart}"; Types: full

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Clear _internal on upgrade so the app cannot load files left over from an older version.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\CyberController\*"; DestDir: "{app}"; Excludes: "\_internal\bleak,\_internal\winrt,\_internal\usb,\_internal\src\config\tools"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\CyberController\_internal\bleak\*"; DestDir: "{app}\_internal\bleak"; Excludes: "__pycache__"; Components: bluetooth; Flags: ignoreversion recursesubdirs
Source: "..\dist\CyberController\_internal\winrt\*"; DestDir: "{app}\_internal\winrt"; Excludes: "__pycache__"; Components: bluetooth; Flags: ignoreversion recursesubdirs
Source: "..\dist\CyberController\_internal\usb\*"; DestDir: "{app}\_internal\usb"; Excludes: "__pycache__"; Components: usb; Flags: ignoreversion recursesubdirs
Source: "..\dist\CyberController\_internal\src\config\tools\*"; DestDir: "{app}\_internal\src\config\tools"; Components: tools; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
