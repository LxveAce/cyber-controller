; Inno Setup registers the PyInstaller --onedir build in Installed apps.
; Build it (after `python build.py --onedir` has produced dist\CyberController\):
;   iscc /DMyAppVersion=2.1.0-beta.1 installer\cyber-controller.iss
; Output: installer\Output\cyber-controller-vX.Y.Z-windows-x64-setup.exe
;
; A test build takes an identity of its own, so that installing it beside a real Cyber Controller
; replaces nothing and its uninstaller removes nothing of the real one:
;   iscc /DMyAppVersion=2.1.0-beta.1 "/DMyAppId={{<a new GUID>}" "/DMyAppName=Cyber Controller Test"
;        /DMyAppDirName=CyberControllerTest installer\cyber-controller.iss
; scripts/check_installer.py installs, upgrades and uninstalls a built installer and checks each.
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

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Clear _internal on upgrade so the app cannot load files left over from an older version.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
; The entire --onedir tree (CyberController.exe + _internal\). 'recursesubdirs' pulls in _internal\.
Source: "..\dist\CyberController\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
