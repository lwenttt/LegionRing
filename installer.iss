; ============================================================
;  LegionRing 安装包脚本（Inno Setup 6）
;  编译：build_installer.bat   或   ISCC.exe installer.iss
;  前置：先跑 build.bat 生成 dist\LegionRing\LegionRing.exe
; ============================================================

#define MyAppName "LegionRing"
; 二进制版本资源只接受纯数字，大写 V 前缀只用于文件名与显示名
; 2026-11-28 版本重置：历史版本号清零，从 V1.0.0 重新起算（前缀改为大写 V）
#define MyAppVersion "1.0.0"
#define MyAppDisplayVersion "V1.0.0"
#define MyAppExeName "LegionRing.exe"
#define MyAppPublisher "LegionRing"
#define BuildDir "dist\LegionRing"
#define OutDir "D:\Tools\LegionRing\installer"

[Setup]
; AppId 决定"同一产品"的升级/卸载识别，一经发布不要再改
AppId={{6F1A3C2E-9B47-4D21-8E5A-2C7F19B0D3A4}
AppName={#MyAppName} 性能指示环
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppDisplayVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}.0
; 版本资源走 ANSI 编码，这里保持纯英文，避免中文在文件属性页被截断成乱码
VersionInfoCompany=LegionRing
VersionInfoDescription=LegionRing Setup
; 默认装到 Program Files\LegionRing，安装向导里可以改
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
; 显示"选择目标位置"页（这就是让用户改安装路径的开关）
DisableDirPage=no
; 覆盖安装时沿用上次选的目录
UsePreviousAppDir=yes
DisableProgramGroupPage=yes
AllowNoIcons=yes
OutputDir={#OutDir}
OutputBaseFilename=LegionRing-Setup-{#MyAppDisplayVersion}
SetupIconFile=build\LegionRing.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} 性能指示环
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 需要管理员：写 Program Files、建计划任务都要提权，装一次 UAC 即可
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; 升级时尝试用 Restart Manager 关闭旧进程（PyInstaller 程序不一定被识别，
; 所以下面 CurStepChanged 里还有一次 taskkill 兜底）
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "build\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce
Name: "autostart"; Description: "开机自动启动（登录时静默运行，不弹 UAC）"; GroupDescription: "附加任务："

[Files]
; 整个 onedir 包：LegionRing.exe + _internal\（Qt 插件、Python 运行时、pywin32 DLL）
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "性能指示环"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "性能指示环"; Tasks: desktopicon

[Registry]
; 主 exe 的 manifest 已经是 requireAdministrator，但部分机器的 UAC 被调成
; 「不提示直接提升」（ConsentPromptBehaviorAdmin=0），双击时看不到确认框，
; 用户会误以为"没有管理员权限"，再去属性→兼容性里手动勾。
; 这里在安装时直接写好 RUNASADMIN，任何机器都不用再手动设置；卸载时随包清理。
Root: HKCU; Subkey: "Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"; ValueType: string; ValueName: "{app}\{#MyAppExeName}"; ValueData: "~ RUNASADMIN"; Flags: uninsdeletevalue
Root: HKLM; Subkey: "Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"; ValueType: string; ValueName: "{app}\{#MyAppExeName}"; ValueData: "~ RUNASADMIN"; Flags: uninsdeletevalue

[Run]
; 勾选"开机自动启动"才执行；用程序自己的 --enable-autostart 建计划任务
; 必须加 shellexec：主 exe 的 manifest 是 requireAdministrator，而 Inno 的 [Run]
; 默认用 CreateProcess 启动，调用方若未提权会直接失败并弹「错误代码 740：请求的操作需要提升」。
; ShellExecuteEx 会走系统的提权流程，不会再出现这个弹窗。
Filename: "{app}\{#MyAppExeName}"; Parameters: "--enable-autostart"; Flags: runhidden waituntilterminated shellexec; Tasks: autostart; StatusMsg: "正在注册开机自启..."
Filename: "{app}\{#MyAppExeName}"; Description: "立即运行 {#MyAppName}（会请求管理员权限）"; Flags: nowait postinstall skipifsilent shellexec

[UninstallRun]
; 卸载前先摘掉计划任务与注册表自启项，避免留一个指向已删除文件的启动项
Filename: "{app}\{#MyAppExeName}"; Parameters: "--disable-autostart"; Flags: runhidden waituntilterminated; RunOnceId: "DisableAutostart"

[UninstallDelete]
; 用户配置与日志（%LOCALAPPDATA%\LegionRing）一并清理，卸载不留垃圾
Type: filesandordirs; Name: "{localappdata}\LegionRing"

[Code]
// 读 BIOS 信息里的厂商/机型，用于判断是不是联想机器
function GetBiosString(ValueName: string): string;
var
  Value: string;
begin
  Value := '';
  RegQueryStringValue(HKEY_LOCAL_MACHINE, 'HARDWARE\DESCRIPTION\System\BIOS', ValueName, Value);
  Result := Value;
end;

// 安装前提示：非联想机型装了也只能显示灰环
function InitializeSetup(): Boolean;
var
  Manufacturer: string;
  ProductName: string;
begin
  Result := True;
  Manufacturer := Uppercase(GetBiosString('SystemManufacturer'));
  ProductName := Uppercase(GetBiosString('SystemProductName'));
  if (Pos('LENOVO', Manufacturer) = 0) and (Pos('LENOVO', ProductName) = 0) then
  begin
    if MsgBox('未检测到联想（LENOVO）机型。' + #13#10 + #13#10 +
      'LegionRing 依赖联想 GameZone 的 WMI 接口读取性能模式，' + #13#10 +
      '在非联想电脑上只会显示灰色圆环，无法切换。' + #13#10 + #13#10 +
      '仍要继续安装吗？', mbConfirmation, MB_YESNO) = IDNO then
      Result := False;
  end;
end;

// 覆盖安装前强杀旧进程：旧 exe 被占用会导致文件写入失败
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  ConsentValue: Cardinal;
begin
  if CurStep = ssInstall then
  begin
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM LegionRing.exe /F', '',
      SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
  if CurStep = ssPostInstall then
  begin
    // UAC 被设为「不提示直接提升」时，启动 exe 不会有确认框。
    // 这不是安装包的问题，但不说明清楚用户会以为权限没给到。
    if RegQueryDWordValue(HKEY_LOCAL_MACHINE,
      'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System',
      'ConsentPromptBehaviorAdmin', ConsentValue) and (ConsentValue = 0) then
      MsgBox('当前系统的 UAC 设置为「不提示直接提升」，' + #13#10 +
        '所以启动 LegionRing 时不会出现管理员确认框，程序会直接以管理员权限运行。' + #13#10 + #13#10 +
        '这是系统设置，不是安装问题。安装包已经替你写入「以管理员身份运行」的兼容性设置，' + #13#10 +
        '不需要再手动到属性里勾选。', mbInformation, MB_OK);
  end;
end;
