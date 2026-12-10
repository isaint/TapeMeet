; AIMeetings for Windows — installer
;
; Per-user install by design: everything the product touches (recordings, config,
; the app-managed transcription engine) is per-user, and requiring elevation for a tool that
; needs none would be the wrong trade. It also means the installer works on managed
; devices where the user is not a local administrator.

#define AppName "AIMeetings"
#ifndef AppVersion
  #error AppVersion must be supplied from the repository VERSION file
#endif
#define AppPublisher "AIMeetings"
#define AppExeName "AIMeetings.App.exe"

[Setup]
AppId={{8F3C1D64-2B7A-4E19-9C55-A1D6E0B37F42}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=AIMeetings-Setup-{#AppVersion}-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\app\{#AppExeName}
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "startupicon"; Description: "Start {#AppName} automatically when I sign in"; GroupDescription: "Startup"
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts"; Flags: unchecked

[Files]
Source: "..\build\app\*";    DestDir: "{app}\app";    Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build\runtime\*"; DestDir: "{app}\runtime";  Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}";              Filename: "{app}\app\{#AppExeName}"
Name: "{group}\Uninstall {#AppName}";    Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}";        Filename: "{app}\app\{#AppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}";        Filename: "{app}\app\{#AppExeName}"; Tasks: startupicon

[Run]
Filename: "{app}\app\{#AppExeName}"; Description: "Start {#AppName} now"; \
  Flags: nowait postinstall skipifsilent

[UninstallRun]
; Compatibility cleanup for pre-supervisor Task Scheduler/Run-key installs.
Filename: "{app}\python\python.exe"; \
  Parameters: """{app}\runtime\scripts\uninstall_windows_autostart.py"""; \
  WorkingDir: "{app}\runtime"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveQueueAutostart"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\__pycache__"
Type: filesandordirs; Name: "{app}\runtime"
