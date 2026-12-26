; Installs the launcher for the current user, without administrator rights. See ../bundle.py

[Setup]
AppId={{E3E2B73A-5F59-4EFF-B0BB-957EA101513C}
AppName=ESPARGOS Launcher
AppVersion={#Version}
AppPublisher=ESPARGOS
AppPublisherURL=https://espargos.net
AppSupportURL=https://github.com/ESPARGOS/pyespargos
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\ESPARGOS Launcher
DisableProgramGroupPage=yes
DisableDirPage=auto
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=ESPARGOS-Launcher-Setup
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\ESPARGOS Launcher.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[InstallDelete]
; An update must not leave files of the old version behind
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\ESPARGOS Launcher"; Filename: "{app}\ESPARGOS Launcher.exe"
Name: "{autodesktop}\ESPARGOS Launcher"; Filename: "{app}\ESPARGOS Launcher.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ESPARGOS Launcher.exe"; Description: "{cm:LaunchProgram,ESPARGOS Launcher}"; Flags: nowait postinstall skipifsilent
