; Inno Setup 6 script -> installer/Setup_ANPR.exe
; Build:  iscc /DAppVersion=1.0.0 packaging\installer.iss   (run after PyInstaller)
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6F4C2D9A-3B1E-4C57-9A6E-5B0E7A2C1D84}
AppName=SRM TRP ANPR
AppVersion={#AppVersion}
AppPublisher=SRM TRP Engineering College
AppPublisherURL=https://github.com/SRM-TRP-TASNPORT-AI-PROJECT/ANPR
DefaultDirName={autopf}\SRM-ANPR
DefaultGroupName=SRM TRP ANPR
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\installer
OutputBaseFilename=Setup_ANPR
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=anpr.ico
UninstallDisplayIcon={app}\SRM-ANPR.exe
LicenseFile=..\LICENSE-AGPL-3.0.txt
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "autostart"; Description: "Start automatically when I sign in to Windows"; Flags: unchecked

[Files]
Source: "..\dist\SRM-ANPR\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\LICENSE-AGPL-3.0.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\SRM TRP ANPR"; Filename: "{app}\SRM-ANPR.exe"
Name: "{group}\Uninstall SRM TRP ANPR"; Filename: "{uninstallexe}"
Name: "{autodesktop}\SRM TRP ANPR"; Filename: "{app}\SRM-ANPR.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SRM-ANPR"; ValueData: """{app}\SRM-ANPR.exe"" --minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\SRM-ANPR.exe"; Description: "Open SRM TRP ANPR now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; User data (records, config, models) in %APPDATA%\SRM-ANPR is deliberately kept on uninstall.
Type: filesandordirs; Name: "{app}"
