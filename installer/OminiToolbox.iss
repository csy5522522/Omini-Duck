; Build with Inno Setup 6.7.3+ (ISCC.exe). Paths are relative to this script.
#ifndef AppVersion
  #error Build with scripts/build_installer.ps1 to supply the application version.
#endif
#ifndef ReleaseDir
  #define ReleaseDir "..\artifacts\releases\" + AppVersion + "\Omini工具箱"
#endif
#define InstalledIcon "{app}\_internal\assets\omini_icon.ico"

[Setup]
AppId={code:GetApplicationId}
AppName=Omini Duck Pro
AppVersion={#AppVersion}
AppVerName=Omini Duck Pro {#AppVersion}
AppPublisher=Omini
DefaultDirName={localappdata}\Programs\Omini Duck Pro
DefaultGroupName=Omini Duck Pro
DisableDirPage=no
DisableProgramGroupPage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\artifacts\installers\{#AppVersion}
OutputBaseFilename=Omini-Duck-Pro-{#AppVersion}-Setup
SetupIconFile=..\assets\omini_icon.ico
UninstallDisplayIcon={#InstalledIcon}
UninstallDisplayName=Omini Duck Pro
WizardStyle=modern
ShowLanguageDialog=no
UsePreviousLanguage=no
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=1
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#AppVersion}.0
VersionInfoDescription=Omini Duck Pro安装程序
VersionInfoProductName=Omini Duck Pro

[Languages]
Name: "chinesesimp"; MessagesFile: "languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
Source: "{#ReleaseDir}\*"; DestDir: "{app}"; Excludes: "README.md,安装版使用说明.txt,文件夹同步使用说明.txt"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "安装版使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion

; Remove obsolete application runtimes on upgrade. User data is under APPDATA.
[InstallDelete]
; The verified dashboard hashes every file. Retire only v2.2.2's obsolete chunks.
Type: files; Name: "{app}\tools\antigravity\dist\assets\index-Bsyeg1pV.js"
Type: files; Name: "{app}\tools\antigravity\dist\assets\index-BVe-hTLH.css"
Type: files; Name: "{app}\tools\antigravity\dist\assets\index-CDX-rSf2.js"
Type: files; Name: "{app}\tools\antigravity\dist\assets\path-Bb7_yTlb.js"
Type: filesandordirs; Name: "{app}\_internal\web"
Type: files; Name: "{app}\tools\syncthing*"
Type: files; Name: "{app}\tools\rustdesk.exe"
Type: files; Name: "{app}\_internal\device-services.json"
Type: files; Name: "{app}\_internal\pairing-ca.pem"
Type: files; Name: "{app}\_internal\_elementtree.pyd"
Type: files; Name: "{app}\_internal\psutil\_psutil_windows.pyd"
Type: dirifempty; Name: "{app}\_internal\psutil"
Type: files; Name: "{app}\文件夹同步使用说明.txt"
Type: filesandordirs; Name: "{app}\_internal\omini_api"
Type: files; Name: "{app}\_internal\omini_api*.py*"
Type: files; Name: "{app}\_internal\brightdata*.py*"
Type: files; Name: "{app}\tools\ffmpeg*"
Type: files; Name: "{app}\tools\ffprobe.exe"
Type: files; Name: "{app}\tools\ffplay.exe"
Type: files; Name: "{app}\tools\aria2c.exe"
Type: files; Name: "{app}\tools\gallery-dl.exe"
Type: files; Name: "{app}\tools\spotdl.exe"
Type: files; Name: "{app}\tools\yt-dlp.exe"
Type: filesandordirs; Name: "{app}\tools\yt-dlp-plugins"
Type: files; Name: "{app}\_internal\PySide6\Qt6Web*.dll"
Type: files; Name: "{app}\_internal\PySide6\QtWeb*.pyd"
Type: files; Name: "{app}\_internal\PySide6\QtWebEngineProcess.exe"
Type: files; Name: "{app}\_internal\PySide6\Qt6Quick*.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Qml*.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Pdf.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6OpenGL.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6VirtualKeyboard.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Positioning.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6PrintSupport.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6SerialPort.dll"
Type: files; Name: "{app}\_internal\PySide6\QtPositioning.pyd"
Type: files; Name: "{app}\_internal\PySide6\QtPrintSupport.pyd"
Type: files; Name: "{app}\_internal\PySide6\QtQuickWidgets.pyd"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qpdf.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\platforminputcontexts\qtvirtualkeyboardplugin.dll"
Type: filesandordirs; Name: "{app}\_internal\PySide6\plugins\position"
Type: filesandordirs; Name: "{app}\_internal\PySide6\resources"
Type: filesandordirs; Name: "{app}\_internal\PySide6\translations\qtwebengine_locales"
Type: filesandordirs; Name: "{app}\_internal\PySide6\qml"
Type: filesandordirs; Name: "{app}\_internal\PySide6\plugins\qmltooling"

[Icons]
Name: "{group}\Omini Duck Pro"; Filename: "{app}\OminiUpdate.exe"; Parameters: "--open"; WorkingDir: "{app}"; IconFilename: "{#InstalledIcon}"
Name: "{group}\使用说明"; Filename: "{app}\安装版使用说明.txt"
Name: "{group}\卸载 Omini Duck Pro"; Filename: "{uninstallexe}"; IconFilename: "{#InstalledIcon}"
Name: "{autodesktop}\Omini Duck Pro"; Filename: "{app}\OminiUpdate.exe"; Parameters: "--open"; WorkingDir: "{app}"; IconFilename: "{#InstalledIcon}"; Tasks: desktopicon

[Run]
Filename: "{app}\Omini工具箱.exe"; Description: "运行 Omini Duck Pro"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\OminiUpdate.exe"; Parameters: "--uninstall-delta"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "UninstallDeltaFiles"

[Code]
const
  NormalAppId = '{A139F4E7-AE78-43E0-BB8B-77C93C50FA80}';
  VerificationAppId = '{BCEB2684-857A-482B-BB31-BB7F8D19D566}';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\';
  StartupKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  StartupValue = 'OminiDuckPro';

function GetApplicationId(Param: String): String;
begin
  { Keep installer verification separate from an existing user installation. }
  if ExpandConstant('{param:OMINIVERIFY|0}') = '1' then
    Result := VerificationAppId
  else
    Result := NormalAppId;
end;

function IncrementalUpdatePending: Boolean;
var
  Directory: String;
  Owner: AnsiString;
begin
  Directory := ExpandConstant('{app}\.omini-update\');
  Result := FileExists(Directory + 'transaction.json') and
            LoadStringFromFile(Directory + '.owner', Owner) and
            (Owner = 'Omini Duck update state v1');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if IncrementalUpdatePending then
    Result := '工具箱还有一次更新正在处理。请从开始菜单打开工具箱，完成更新或恢复后再试。'
  else
    Result := '';
end;

function InitializeUninstall: Boolean;
begin
  Result := not IncrementalUpdatePending;
  if not Result then
    SuppressibleMsgBox('请先从开始菜单打开工具箱，完成正在进行的更新或恢复后再卸载。',
                       mbInformation, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDirectory, RegisteredDirectory, Command, Executable: String;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  AppDirectory := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  if RegQueryStringValue(HKCU, UninstallKey + VerificationAppId + '_is1', 'InstallLocation', RegisteredDirectory) then
    if CompareText(RemoveBackslashUnlessRoot(RegisteredDirectory), AppDirectory) = 0 then
      Exit;
  if not RegQueryStringValue(HKCU, UninstallKey + NormalAppId + '_is1', 'InstallLocation', RegisteredDirectory) then
    Exit;
  if CompareText(RemoveBackslashUnlessRoot(RegisteredDirectory), AppDirectory) <> 0 then
    Exit;
  if not RegQueryStringValue(HKCU, StartupKey, StartupValue, Command) then
    Exit;

  { Keep registration owned by a portable build, source launcher, or different installation. }
  Executable := ExpandConstant('{app}\Omini工具箱.exe');
  if (CompareText(Command, '"' + Executable + '" --startup') = 0) or
     ((Pos(' ', Executable) = 0) and (CompareText(Command, Executable + ' --startup') = 0)) then
    RegDeleteValue(HKCU, StartupKey, StartupValue);
end;

procedure InitializeWizard;
begin
  WizardForm.WelcomeLabel2.Caption := '此向导将把 Omini Duck Pro安装到您的电脑。' + #13#10#13#10 +
    '您可以选择安装位置和桌面快捷方式。安装后可从开始菜单打开程序。' + #13#10#13#10 +
    '桌面端启动后显示首页，左侧菜单可打开助手与运行日志。' + #13#10#13#10 +
    '点击窗口左上角的版本号可检查更新。' + #13#10#13#10 +
    '卸载会保留个人设置、备忘录和账号数据。';
end;
