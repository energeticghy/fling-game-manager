; 风灵月影游戏管理器 v2.1 安装包脚本（Inno Setup 6）
;
; 打包：build_installer.bat  或  ISCC.exe /Qp installer\FlingGameManager.iss
; 注意：安装包文件名必须是纯 ASCII（中文文件名会让 Setup 初始化直接失败）；
;       AppId 沿用 v1.6.1 的 GUID，老用户双击即“原地升级”，配置/已下载修改器都保留。

#define MyAppName "风灵月影游戏管理器"
#define MyAppVersion "2.1.0"
#define MyAppPublisher "fling-game-manager"
#define MyAppExeName "FlingGameManager.exe"
#define MyAppId "{{8E1B4F52-3C7A-4D1E-9A62-5B7C0D3E9F41}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName=C:\FLYYGLQ
UsePreviousAppDir=yes
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
OutputDir=..\dist\installer
OutputBaseFilename=FlingGameManager-Setup-v2.1.0
SetupIconFile=..\data\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
ShowLanguageDialog=no
UninstallDisplayName={#MyAppName}
VersionInfoVersion=2.1.0.0
VersionInfoDescription=风灵月影游戏管理器 安装程序
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion=2.1.0

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\FlingGameManager\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\FlingGameManager\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; 这三个目录要可写（普通用户升级/下载修改器）
Name: "{app}\trainers"; Permissions: users-modify
Name: "{app}\logs"; Permissions: users-modify
Name: "{app}\cache"; Permissions: users-modify

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
; 公共桌面快捷方式：图标直接取 exe 内的图标（旧版快捷方式指向已删除的 data\app.ico，会变成白板图标）
Name: "{commondesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
; 刷新一下资源管理器的图标缓存（换了新图标后桌面快捷方式能立刻显示新图标）
Filename: "{sys}\ie4uinit.exe"; Parameters: "-show"; Flags: runhidden skipifdoesntexist; StatusMsg: "正在刷新桌面图标…"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
// 升级时清理旧版装在用户桌面的快捷方式（v1.6 装的是公共桌面，v2.0 曾装过用户桌面）
procedure CleanupOldShortcuts();
var
  OldLink: String;
begin
  OldLink := ExpandConstant('{userdesktop}\{#MyAppName}.lnk');
  if FileExists(OldLink) then
    DeleteFile(OldLink);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    CleanupOldShortcuts();
end;

// 卸载时询问是否删除已下载的修改器与配置（默认保留）
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{app}');
    if MsgBox('是否同时删除已下载的修改器、缓存与配置文件？' + #13#10 +
              '（选择“否”会保留 trainers、cache、config.json 等，方便以后重装继续用）',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      DelTree(DataDir + '\trainers', True, True, True);
      DelTree(DataDir + '\cache', True, True, True);
      DelTree(DataDir + '\logs', True, True, True);
      DeleteFile(DataDir + '\config.json');
      DeleteFile(DataDir + '\library.json');
      DeleteFile(DataDir + '\installed_trainers.json');
      DeleteFile(DataDir + '\aliases.json');
      DeleteFile(DataDir + '\translations_zh.json');
    end;
  end;
end;
