#define MyAppName "DS'Local Base"
#define MyAppExeName "DSLB.exe"
#ifndef MyAppVersion
  #define MyAppVersion "0.71.4"
#endif

[Setup]
AppId={{8D3A5F2C-4B7E-4E1A-9C6D-2F5B8A1E4C90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=DSLB 项目
AppComments=本地内容库 · 播放与阅读中心
DefaultDirName={localappdata}\Programs\DSLB
DefaultGroupName=DS'Local Base
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=DSLB-Setup-{#MyAppVersion}
SetupIconFile=dslb.ico
UninstallDisplayIcon={app}\DSLB.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern dynamic hidebevels
WizardBackColor=#F4F7FB
WizardBackColorDynamicDark=#0B0B0D
WizardImageFile=wizard-side.png
WizardImageBackColor=#EAF4FF
WizardImageStretch=yes
WizardSmallImageFile=wizard-small.png
WizardSmallImageBackColor=#F4F7FB
WizardSmallImageBackColorDynamicDark=#0B0B0D
DisableWelcomePage=yes
DisableReadyPage=yes
DisableDirPage=no
LicenseFile=用户声明.txt
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoDescription=DS'Local Base 本地内容库与订阅中心
VersionInfoCompany=DSLB 项目
VersionInfoCopyright=© 2026 DS'Local Base

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："

[Files]
Source: "..\dist\DSLB\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "TESTER_README.txt"; DestDir: "{app}"; DestName: "使用说明.txt"; Flags: ignoreversion
Source: "用户声明.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\DS'Local Base"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\DS'Local Base"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 DS'Local Base"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\vault_location.txt"
Type: dirifempty; Name: "{app}"

[Code]
var
  VaultPage: TInputDirWizardPage;
  VaultParam: string;
  VaultInitialized: Boolean;

function GetVaultParam(): string;
var
  i: Integer;
  p: string;
begin
  Result := '';
  for i := 1 to ParamCount do
  begin
    p := ParamStr(i);
    if Pos('/VAULTPATH=', p) = 1 then
    begin
      Result := RemoveQuotes(Copy(p, Length('/VAULTPATH=') + 1, Length(p)));
      Exit;
    end;
  end;
end;

procedure InitializeWizard;
begin
  VaultParam := GetVaultParam();
  VaultInitialized := False;
  VaultPage := CreateInputDirPage(
    wpSelectDir,
    '选择主库位置',
    'DSLB 把内容库放在哪里？',
    '导入的内容、封面、播放进度与下载数据都会保存在主库中；之后可在应用内“库转移”更换位置。',
    False,
    SetupMessage(msgNewFolderName)
  );
  VaultPage.Add('主库目录：');
  if VaultParam <> '' then
    VaultPage.Values[0] := VaultParam
  else
    VaultPage.Values[0] := ExpandConstant('{%USERPROFILE}\DSLB-Vault');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (VaultPage <> nil) and (CurPageID = VaultPage.ID) then
  begin
    if Trim(VaultPage.Values[0]) = '' then
    begin
      MsgBox('请选择一个主库目录。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if (VaultParam <> '') or VaultInitialized then
      SaveStringToFile(ExpandConstant('{app}\vault_location.txt'), VaultPage.Values[0], False);
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  ms: string;
  raw: AnsiString;
begin
  if (VaultPage <> nil) and (CurPageID = VaultPage.ID) and (not VaultInitialized) then
  begin
    VaultInitialized := True;
    if VaultParam <> '' then
      VaultPage.Values[0] := VaultParam
    else if (LoadStringFromFile(ExpandConstant('{app}\vault_location.txt'), raw)) and (Trim(raw) <> '') then
      VaultPage.Values[0] := Trim(raw);
  end;
  if (CurPageID = wpFinished) and (VaultPage <> nil) then
  begin
    ms := WizardForm.FinishedLabel.Caption;
    ms := ms + #13#10#13#10 + '主库位置：' + VaultPage.Values[0];
    WizardForm.FinishedLabel.Caption := ms;
  end;
end;
