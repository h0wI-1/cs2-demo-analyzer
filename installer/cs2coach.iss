; CS2 Coach — Inno Setup 6 script
; Сборка:  iscc /DAppVersion=1.0.0 installer\cs2coach.iss   (после pyinstaller: dist\CS2Coach\)

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#define AppName      "CS2 Coach"
#define AppPublisher "CS2 Coach"
#define AppExeName   "CS2Coach.exe"
#define AppURL       "https://github.com/"

[Setup]
; Фиксированный GUID — НЕ менять (по нему работают обновление и удаление)
AppId={{B7C4E1A2-5D3F-4F7B-9A61-2E8C0D4F9A17}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
DefaultDirName={autopf}\CS2 Coach
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=no
DisableReadyPage=no
; admin по умолчанию, пользователь может выбрать установку только для себя
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=Output
OutputBaseFilename=CS2Coach-Setup-{#AppVersion}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
WizardStyle=modern
WizardImageFile=assets\wizard.bmp
WizardSmallImageFile=assets\wizard_small.bmp
LicenseFile=license.txt
InfoBeforeFile=info.txt
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
UsedUserAreasWarning=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.CompMain=Основное приложение
russian.CompDesktop=Ярлык на рабочем столе
russian.CompAutostart=Автозапуск наблюдения за папкой демок при входе в Windows
russian.AskDeleteData=Удалить также данные (отчёты, кэш, скачанные модели) в %1?
russian.LaunchApp=Запустить CS2 Coach
russian.TypeFull=Полная установка
russian.TypeCompact=Минимальная установка
russian.TypeCustom=Выборочная установка
english.CompMain=Main application
english.CompDesktop=Desktop shortcut
english.CompAutostart=Start demo-folder watching automatically at Windows logon
english.AskDeleteData=Also delete data (reports, cache, downloaded models) in %1?
english.LaunchApp=Launch CS2 Coach
english.TypeFull=Full installation
english.TypeCompact=Compact installation
english.TypeCustom=Custom installation

[Components]
Name: "main"; Description: "{cm:CompMain}"; Types: full compact custom; Flags: fixed
Name: "desktopicon"; Description: "{cm:CompDesktop}"; Types: full
Name: "autostart"; Description: "{cm:CompAutostart}"; Types: custom

[Types]
Name: "full"; Description: "{cm:TypeFull}"
Name: "compact"; Description: "{cm:TypeCompact}"
Name: "custom"; Description: "{cm:TypeCustom}"; Flags: iscustom

[Files]
Source: "..\dist\CS2Coach\*"; DestDir: "{app}"; Components: main; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Components: main
Name: "{autoprograms}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"; Components: main
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Components: desktopicon

[Registry]
; Автозапуск (HKA: HKLM при установке для всех, HKCU при установке для пользователя); удаляется при деинсталляции
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "CS2Coach"; ValueData: """{app}\{#AppExeName}"" --watch"; Flags: uninsdeletevalue; Components: autostart

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent

[Code]
procedure KillApp;
var
  ResultCode: Integer;
begin
  { приложение и дочерний llama-server }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM {#AppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM llama-server.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM csgove.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  KillApp;
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  KillApp;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\CS2Coach');
    if DirExists(DataDir) and (not UninstallSilent) then
    begin
      { по умолчанию — «Нет» }
      if MsgBox(FmtMessage(CustomMessage('AskDeleteData'), [DataDir]),
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
