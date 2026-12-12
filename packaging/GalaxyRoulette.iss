; Inno Setup 6 script for Galaxy Roulette
; Built by packaging\build.ps1 -> dist\GalaxyRoulette-Setup-<version>.exe

#ifndef AppVersion
  #define AppVersion "2.3.0"
#endif

#define AppName "Galaxy Roulette"
#define AppExeName "GalaxyRoulette.exe"
#define AppPublisher "Mathias-D06"
#define AppURL "https://github.com/Mathias-D06/GalaxyRoulette"
#define AppMutexName "GalaxyRoulette.SingleInstance"

[Setup]
AppId={{7D4B6E19-8F3A-4C6B-A2E7-51B8C90D3E42}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
DefaultDirName={localappdata}\Programs\GalaxyRoulette
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=GalaxyRoulette-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Installer

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Start {#AppName} with Windows"; GroupDescription: "Startup:"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\GalaxyRoulette\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Registry]
; Configure Start with Windows according to the installer task and mark first-run default applied
; so unticking the task is respected when Galaxy Roulette launches.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; ValueData: """{app}\{#AppExeName}"""; Tasks: autostart; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "{#AppName}"; Tasks: not autostart; Flags: deletevalue dontcreatekey
Root: HKCU; Subkey: "Software\GalaxyRoulette\GalaxyRoulette"; ValueType: string; ValueName: "startup_default_applied"; ValueData: "true"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function RegisterWindowMessageW(lpString: string): Cardinal;
  external 'RegisterWindowMessageW@user32.dll stdcall';

function PostMessageW(hWnd: HWND; Msg: Cardinal; wParam, lParam: Longint): Boolean;
  external 'PostMessageW@user32.dll stdcall';

function WaitForExit(TimeoutMs: Integer): Boolean;
var
  Waited: Integer;
begin
  Waited := 0;
  while CheckForMutexes('{#AppMutexName}') and (Waited < TimeoutMs) do
  begin
    Sleep(100);
    Waited := Waited + 100;
  end;
  Result := not CheckForMutexes('{#AppMutexName}');
end;

procedure StopRunningInstance;
var
  Wnd: HWND;
  QuitMsg: Cardinal;
  ResultCode: Integer;
begin
  if not CheckForMutexes('{#AppMutexName}') then
    Exit;

  // Ask running instance (active or dormant) to quit cleanly via its hidden IPC window.
  Wnd := FindWindowByWindowName('GalaxyRoulette.IPC');
  if Wnd <> 0 then
  begin
    QuitMsg := RegisterWindowMessageW('GalaxyRoulette.Quit');
    if QuitMsg <> 0 then
      PostMessageW(Wnd, QuitMsg, 0, 0);
    if WaitForExit(3000) then
      Exit;
  end;

  // Fallback for upgrading from pre-2.3.0 versions that did not support GalaxyRoulette.Quit.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM {#AppExeName} /F', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  WaitForExit(2000);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningInstance;
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningInstance;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
  begin
    DataDir := ExpandConstant('{localappdata}\GalaxyRoulette');
    if DirExists(DataDir) or RegKeyExists(HKCU, 'Software\GalaxyRoulette') then
    begin
      if MsgBox('Do you also want to remove your Galaxy Roulette settings, logs, and cached covers?',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(DataDir, True, True, True);
        RegDeleteKeyIncludingSubkeys(HKCU, 'Software\GalaxyRoulette');
      end;
    end;
  end;
end;
