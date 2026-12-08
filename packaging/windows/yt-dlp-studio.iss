; Inno Setup script for the Windows installer (https://jrsoftware.org/isinfo.php).
; Built by scripts/build_windows.ps1, which passes AppVersion, Repo and SourceDir.

#define AppName "yt-dlp Studio"
#define AppExe "yt-dlp Studio.exe"
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Repo
  #define Repo "LTBLabs/yt-dlp-studio"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\pyinstaller\yt-dlp Studio"
#endif

[Setup]
; Never change AppId: Windows uses it to recognise upgrades of the same app.
AppId={{D7CBAFAD-91FD-43D7-AFC9-4932FCEADE8C}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=yt-dlp Studio contributors
AppPublisherURL=https://github.com/{#Repo}
AppSupportURL=https://github.com/{#Repo}/issues
AppUpdatesURL=https://github.com/{#Repo}/releases
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; Installs for the current user without an admin prompt; "Install for all users" is offered too.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=yt-dlp-Studio-Setup-{#AppVersion}
SetupIconFile=..\..\ytdlp_studio\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
LicenseFile=..\..\LICENSE
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} installer

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; The AppUserModelID matches osutil.WIN_APP_USER_MODEL_ID so notifications and the taskbar show the app.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "YtDlpStudio.App"; Comment: "Download video and audio from YouTube and thousands of other sites"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Helper programs the app downloaded (yt-dlp, Deno, ffmpeg). Settings and downloads are kept.
Type: filesandordirs; Name: "{localappdata}\{#AppName}\bin"
