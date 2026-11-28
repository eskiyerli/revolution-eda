; SPDX-License-Identifier: MPL-2.0
;
; Revolution EDA
; Copyright (c) 2024-2026 Revolution Semiconductor
;
; Inno Setup script for Revolution EDA
; Metadata mirrors nuitka-project directives in reveda.py.
;
; Build steps (example):
; 1) Run build_windows.ps1 to generate Nuitka standalone output.
; 2) Compile this script with ISCC.
;
; Optional command-line override example:
; iscc /DSourceRoot="C:\Users\eskiye50\dist\revolution-eda\windows-amd64-py3.13\reveda" reveda_installer.iss
; iscc /DMyAppVersion="1.2.3" reveda_installer.iss

; Default source folder matches build_windows.ps1 output convention.
; Override with /DSourceRoot="..." when invoking ISCC if needed.
#ifndef SourceRoot
  #define SourceRoot "C:\Users\eskiye50\dist\revolution-eda\windows-amd64-py3.14\reveda"
#endif

#define MyAppName "Revolution EDA"
#define MyAppPublisher "Revolution EDA"
#define MyAppExeName "reveda.exe"
#define MyAppDescription "Electronic Design Automation Software for Professional Custom IC Design Engineers from schematics to GDSII"

; Version is derived from the built exe (Nuitka --product-version in
; reveda.py) so the installer can never drift from the binary it ships.
; Override with /DMyAppVersion="x.y.z" if needed.
#ifndef MyAppVersion
  #define VerMS
  #define VerLS
  #if GetVersionNumbers(AddBackslash(SourceRoot) + MyAppExeName, VerMS, VerLS)
    #define MyAppVersion Str(VerMS >> 16) + "." + Str(VerMS & 0xFFFF) + "." + Str(VerLS >> 16)
  #else
    #error "reveda.exe not found or lacks version info at SourceRoot; run build_windows.ps1 first"
  #endif
#endif

[Setup]
AppId={{A1E66BA1-C9D0-4B57-BD23-08F78E6A4F8A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppComments={#MyAppDescription}
AppCopyright=Revolution Semiconductor (C) 2026
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
LicenseFile=LICENSE.txt
OutputDir=dist\installer
OutputBaseFilename=revolution-eda-{#MyAppVersion}-windows-x64-setup
SetupIconFile=revedaCoreLogo.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
MinVersion=10.0
SetupLogging=yes
CloseApplications=yes
; Session-local mutex created by reveda.exe at startup (see
; _create_installer_mutex in reveda.py). Per-user install runs in the same
; session, so no Global\ prefix is needed. Name comparison is case-sensitive.
AppMutex=RevolutionEDAMutex

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop icon"; GroupDescription: "Additional icons:"; Flags: unchecked

[Dirs]
; Default working directory for shortcuts; doubles as the default project
; directory (reveda uses CWD when writable). Kept outside {app} so installs,
; upgrades, and uninstalls never touch user data.
Name: "{userdocs}\Revolution EDA"

[Code]
// Wipe {app} before file install so renamed/removed Nuitka artifacts from an
// older version cannot linger and shadow the new build. A user-edited .env
// (copied from .env.example on first run) is preserved across upgrades.
// Installs made by the old shortcut layout kept project data inside {app};
// if a library.json is found there, warn and let the user bail out.
procedure CurStepChanged(CurStep: TSetupStep);
var
  AppDir, EnvPath, KeepPath: String;
  KeepEnv: Boolean;
begin
  if CurStep = ssInstall then
  begin
    AppDir := ExpandConstant('{app}');
    if not FileExists(AppDir + '\reveda.exe') then
      Exit; // fresh install or custom dir: nothing of ours to wipe
    if FileExists(AppDir + '\library.json') then
      if SuppressibleMsgBox(
           'Existing project data was found in the install folder and will be removed:'
           + #13#10#13#10 + AppDir + #13#10#13#10
           + 'Move it to a project folder outside the install directory and reinstall, or continue to delete it.',
           mbConfirmation, MB_YESNO, IDNO) = IDNO then
        Abort;
    EnvPath := AppDir + '\.env';
    KeepPath := ExpandConstant('{tmp}\reveda.env.keep');
    KeepEnv := FileExists(EnvPath) and RenameFile(EnvPath, KeepPath);
    DelTree(AppDir + '\*', True, True, True);
    if KeepEnv then
      RenameFile(KeepPath, EnvPath);
  end;
end;

[Files]
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{userdocs}\Revolution EDA"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{userdocs}\Revolution EDA"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent; WorkingDir: "{userdocs}\Revolution EDA"
