; Windows installer. Built by installer/build.py, which passes AppVersion.
; Installs for the current user only, so it never asks for an administrator.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "All-In-One Snapchat Downloader"
#define AppExe "AllInOneSnapchatDownloader.exe"

[Setup]
; Never change AppId: Windows uses it to recognise upgrades.
AppId={{7D0B6C3E-5C0C-4E0B-9B8E-3F1B7C4E2A61}
AppName={#AppName}
AppVersion={#AppVersion}
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\AllInOneSnapchatDownloader
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\images\icon.ico
OutputDir=..\dist
OutputBaseFilename=AllInOneSnapchatDownloader-Setup
CloseApplications=yes
; Held by the running app: setup and uninstall ask the user to close it first.
AppMutex=AllInOneSnapchatDownloaderRunning

[Tasks]
Name: "desktopicon"; Description: "Add a shortcut to the desktop"

[InstallDelete]
; Clear the previous version's files so none are left behind by an upgrade.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\AllInOneSnapchatDownloader\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; The app's own log and settings. Saved photos and videos are never touched.
Type: filesandordirs; Name: "{localappdata}\SnapchatMemoriesDownloader"
