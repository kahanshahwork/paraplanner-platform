; paraplanner.iss â€” wraps the tested bundle into ParaIQSetup.exe
;
; Compile AFTER build.py has run and the folder has been tested by hand:
;     ISCC.exe paraplanner.iss
;
; This script deliberately does very little. Everything that could fail has
; already failed or passed in build.py, on a folder that was run and clicked
; through. Inno's job is shortcuts, a firewall rule, a writable data folder and
; a clean uninstall â€” nothing that needs debugging on a firm's machine.

; WHICH ParaIQ THIS INSTALLER IS (live or demo) comes from backend\channel.json.
; build.py turns that file into build\channel.iss, which defines AppName,
; DefaultDir, DataDir, FirewallRule, AppPort and InstallerPrefix. They
; are never typed here, so the live and demo installers cannot drift apart from
; the app they wrap and the two can be installed on one PC. For the live channel
; every value is exactly what this script used to hard-code. Compile with
; build.py first: without it that file does not exist.
#include "build\channel.iss"
#define AppVersion     "0.7.13"
; CHANGE THIS. It appears in Add/Remove Programs and on the SmartScreen
; warning the first person to run this will see, so a leftover demo name is the
; one place a wrong word looks careless. iss_test.py fails until it is changed.
#define AppPublisher   "<BridgePoint TechLabs-0.7.12>"
#define AppExeName     "python\pythonw.exe"
; THE DATA FOLDER KEEPS ITS OLD NAME. Existing installations already hold a
; firm's clients, cases and documents at ...\Paraplanner\data. Renaming it
; with the product would leave every one of those behind, in a folder
; nothing looks in, and the app would come up empty on the next update.
; A cosmetic rename is not worth a firm losing sight of their records.
; (DataDir comes from channel.iss.)

[Setup]
; AppId is a generated line (it needs Inno's doubled opening brace), kept as a line.
#include "build\channel_appid.iss"
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={#DefaultDir}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=build
OutputBaseFilename={#InstallerPrefix}-{#AppVersion}
SetupIconFile=..\assets\paraplanner.ico
UninstallDisplayIcon={app}\assets\paraplanner.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Admin, because the firewall rule and ProgramData permissions both need it.
; Asking once at install time is better than an app that mysteriously cannot be
; reached from the next desk.
PrivilegesRequired=admin
; 64-bit and ARM64 only. The bundled interpreter is built for the architecture
; that build.py ran on, so a 32-bit machine would install and then fail to
; start â€” better to refuse clearly here.
ArchitecturesAllowed=x64compatible arm64
ArchitecturesInstallIn64BitMode=x64compatible arm64

; UPGRADING OVER A RUNNING APP. Without this, installing a new version while
; ParaIQ is running fails on locked files â€” pythonw.exe lives inside {app} and
; holds the interpreter, the DLLs and the bundled backend open. The symptom is
; an installer that reports success having replaced only some of the files,
; which is far worse than one that refuses: the app starts, and some of it is
; the old version.
;
; CloseApplications uses the Restart Manager to find whatever is holding files
; in {app} and shut it down first. RestartApplications is off deliberately â€”
; the [Run] step already offers to start ParaIQ at the end, and having both
; means two copies racing for port 8000.
CloseApplications=yes
CloseApplicationsFilter=*.*
RestartApplications=no

; The data folder is NEVER touched by an upgrade. It is not listed in [Files]
; and it lives outside {app} â€” this line is a reminder, not a setting.
; C:\ProgramData\Paraplanner\data holds settings.json (the licence, the model
; key) and every firm's cases. An upgrade replaces the app folder wholesale and
; that folder is not in it.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "firewall"; Description: "Allow colleagues on this office network to reach {#AppName}"; GroupDescription: "Network:"

[Files]
; The whole tested bundle, exactly as build.py produced it. No filtering here
; on purpose â€” filtering belongs in build.py, where it is checked and where a
; mistake fails the build instead of quietly shipping.
Source: "build\Paraplanner\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
; The firm's data. OUTSIDE the application folder, so upgrading or uninstalling
; the app cannot touch a single client file. users-modify because whoever runs
; ParaIQ needs to write here, and they will not be an administrator.
Name: "{#DataDir}"; Permissions: users-modify

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\paraplanner.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\paraplanner.ico"; Tasks: desktopicon
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"

[Run]
; PRIVATE PROFILE ONLY. A rule on the public profile would expose the app on
; hotel and cafe wifi, which is a genuinely bad outcome for a machine holding a
; firm's client files.
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""{#FirewallRule}"" dir=in action=allow protocol=TCP localport={#AppPort} profile=private"; Flags: runhidden; Tasks: firewall; StatusMsg: "Allowing access from the office network..."
Filename: "{app}\{#AppExeName}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; Description: "Start {#AppName} now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""{#FirewallRule}"""; Flags: runhidden; RunOnceId: "RemoveFirewallRule"

[UninstallDelete]
; __pycache__ is written next to the code at runtime, so it does not exist at
; install time and Inno would otherwise leave the folder behind.
Type: filesandordirs; Name: "{app}\backend\app\__pycache__"
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\__pycache__"

[Code]
// Refuse to install over a running copy. Overwriting a live pythonw.exe fails
// halfway and leaves a broken installation, which is worse than not starting.
function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  Result := True;
  if Exec('tasklist', '/FI "IMAGENAME eq pythonw.exe" /NH', '', SW_HIDE,
          ewWaitUntilTerminated, ResultCode) then
  begin
    // Advisory only: pythonw.exe may belong to something else entirely, so
    // this asks rather than blocks.
    // NO LINE MAY BEGIN WITH '#'. Inno's preprocessor reads a leading hash as
    // a directive, so a wrapped line starting with #13#10 fails the compile
    // with "Unknown preprocessor directive" â€” pointing at the character code
    // rather than at the wrapping, which is what makes it puzzling.
    if MsgBox('If ParaIQ is currently running, please stop it first â€”'
              + #13#10 + 'click its icon in the system tray and choose Stop ParaIQ.'
              + #13#10 + #13#10 + 'Continue with the installation?',
              mbConfirmation, MB_YESNO) = IDNO then
      Result := False;
  end;
end;

// The data folder is never removed. A firm's clients, cases and documents live
// there, and an uninstaller that deletes them because somebody was tidying up
// is unrecoverable. Left behind deliberately, and said out loud.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    MsgBox('{#AppName} has been removed.'
           + #13#10 + #13#10 + 'Your client data has been kept at:'
           + #13#10 + ExpandConstant('{#DataDir}')
           + #13#10 + #13#10
           + 'Delete that folder yourself if you are certain it is no longer needed.',
           mbInformation, MB_OK);
end;
