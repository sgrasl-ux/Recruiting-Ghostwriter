; Inno Setup Script for neXt work AG - neXt Ghostwriter v2.0.0

#define MyAppName "neXt Ghostwriter"
#define MyAppVersion "2.0.0"
#define MyAppPublisher "neXt work AG"
#define MyAppExeName "neXtGhostwriter.exe"

[Setup]
AppId={{8D6B9E12-4F5A-4B2E-9D6C-1A7E2B8F3C02}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\neXt work\neXtGhostwriter
DefaultGroupName=neXt work AG
OutputDir=dist_installer
OutputBaseFilename=neXt-Ghostwriter-Setup-{#MyAppVersion}
SetupIconFile=assets\app_icon.ico
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
WizardStyle=modern

[Languages]
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "Desktop-Verknüpfung erstellen"; GroupDescription: "Zusätzliche Aufgaben:"

[Files]
Source: "dist\neXtGhostwriter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\app_icon.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\assets\app_icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} jetzt starten"; Flags: nowait postinstall skipifsilent
