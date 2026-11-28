#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef Payload
  #error Payload is required
#endif

[Setup]
AppId={{5A78FBE8-8C10-48B8-883B-244C7BE8E0F9}
AppName=Down Play
AppVersion={#AppVersion}
AppPublisher=wonderhate
AppPublisherURL=https://github.com/wonderhate/down-play
AppUpdatesURL=https://github.com/wonderhate/down-play/releases
DefaultDirName={localappdata}\Programs\Down Play
DefaultGroupName=Down Play
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\DownPlay.exe
SetupIconFile=..\app\assets\logo.ico
OutputBaseFilename=DownPlay-{#AppVersion}-win-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Down Play
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs; Excludes: "\DownPlay\*"

[Icons]
Name: "{autoprograms}\Down Play"; Filename: "{app}\DownPlay.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Down Play"; Filename: "{app}\DownPlay.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\DownPlay.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Down Play}"; Flags: nowait postinstall skipifsilent
