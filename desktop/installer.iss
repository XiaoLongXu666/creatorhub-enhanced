; Compile after desktop/build_windows.py. The data directory is NEVER installed
; into, overwritten, or deleted by the installer/uninstaller.
#ifndef AppVersion
  #define AppVersion "0.2.5"
#endif
#ifndef AppFilesManifest
  #define AppFilesManifest "..\build\windows\installer-files.iss"
#endif
[Setup]
AppId={{93FD4B37-6436-4CE0-8249-BC487CC5A062}
AppName=CreatorHub
AppVersion={#AppVersion}
AppVerName=CreatorHub v{#AppVersion}
AppPublisher=CreatorHub
AppPublisherURL=https://github.com/3441293738/creatorhub
DefaultDirName={localappdata}\Programs\CreatorHub
DefaultGroupName=CreatorHub
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist\installer
OutputBaseFilename=CreatorHub-Setup-{#AppVersion}-windows-x64
Compression=lzma2/ultra64
; Keep similar browser code within one dictionary without altering any binary.
LZMADictionarySize=786432
LZMANumFastBytes=273
LZMAUseSeparateProcess=yes
MergeDuplicateFiles=yes
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\CreatorHub.exe
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
ShowLanguageDialog=no
UsePreviousLanguage=no

[Languages]
; Vendor the translation so local and CI builds never depend on compiler languages.
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"

[LangOptions]
DialogFontName=Microsoft YaHei UI
WelcomeFontName=Microsoft YaHei UI

[CustomMessages]
LaunchCreatorHub=启动 CreatorHub
WebView2PermissionsFailed=无法配置离线界面运行环境的读取权限，请查看安装日志后重试。原有 CreatorHub 数据保持不变。
UninstallKeepData=卸载将保留账号资料、配置、下载内容和备份。%n%n用户数据目录：%1%n%n卸载前请先退出 CreatorHub。如不再需要这些数据，可在卸载完成后自行备份并清理该目录。

[Files]
#include AppFilesManifest

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: checkedonce

[Icons]
Name: "{group}\CreatorHub"; Filename: "{app}\CreatorHub.exe"
Name: "{autodesktop}\CreatorHub"; Filename: "{app}\CreatorHub.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\CreatorHub.exe"; Description: "{cm:LaunchCreatorHub}"; Flags: nowait postinstall skipifsilent

; Delta updates can add application-owned files not in the original install log.
; User data lives outside {app}; never delete the parent/user-data directories.
[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\CreatorHub.exe"

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if CurStep <> ssPostInstall then Exit;
  { Microsoft's Fixed Version requirements for Windows 10 AppContainer.
    Grant only read/execute on shipped runtime files; never user data. }
  if not Exec(ExpandConstant('{sys}\icacls.exe'),
    '"' + ExpandConstant('{app}\_internal\webview2') +
    '" /grant *S-1-15-2-2:(OI)(CI)(RX) *S-1-15-2-1:(OI)(CI)(RX) /T',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    RaiseException(CustomMessage('WebView2PermissionsFailed'));
  if ResultCode <> 0 then
    RaiseException(CustomMessage('WebView2PermissionsFailed'));
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  if not UninstallSilent then
    MsgBox(FmtMessage(CustomMessage('UninstallKeepData'), [ExpandConstant('{localappdata}\CreatorHub\user-data')]), mbInformation, MB_OK);
end;
