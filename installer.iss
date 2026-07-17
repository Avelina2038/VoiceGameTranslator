#define MyAppName "Voice Game Translator"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Voice Game Translator"
#define MyAppExeName "VoiceGameTranslator.exe"

[Setup]
AppId={{8DDA283C-CC51-4B1E-A2AB-A7B8EBF63F76}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\Voice Game Translator
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=release
OutputBaseFilename=VoiceGameTranslator-Setup-{#MyAppVersion}
SetupIconFile=assets\icons\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern dark polar includetitlebar
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[CustomMessages]
english.ThemePageTitle=Installer appearance
english.ThemePageDescription=Choose the appearance of the installation wizard
english.ThemePageHint=You can choose a dark or light installer. Dark is selected by default.
english.ThemeDark=Dark (recommended)
english.ThemeLight=Light
english.ThemeRelaunchError=The installer could not restart with the selected theme. Please try again.
russian.ThemePageTitle=Оформление установщика
russian.ThemePageDescription=Выберите оформление мастера установки
russian.ThemePageHint=Можно выбрать тёмный или светлый установщик. По умолчанию выбрана тёмная тема.
russian.ThemeDark=Тёмная (рекомендуется)
russian.ThemeLight=Светлая
russian.ThemeRelaunchError=Не удалось перезапустить установщик с выбранной темой. Попробуйте ещё раз.
polish.ThemePageTitle=Wygląd instalatora
polish.ThemePageDescription=Wybierz wygląd kreatora instalacji
polish.ThemePageHint=Możesz wybrać ciemny lub jasny instalator. Domyślnie wybrany jest ciemny motyw.
polish.ThemeDark=Ciemny (zalecany)
polish.ThemeLight=Jasny
polish.ThemeRelaunchError=Nie udało się ponownie uruchomić instalatora z wybranym motywem. Spróbuj ponownie.
ukrainian.ThemePageTitle=Оформлення інсталятора
ukrainian.ThemePageDescription=Виберіть оформлення майстра інсталяції
ukrainian.ThemePageHint=Можна вибрати темний або світлий інсталятор. Типово вибрано темну тему.
ukrainian.ThemeDark=Темна (рекомендовано)
ukrainian.ThemeLight=Світла
ukrainian.ThemeRelaunchError=Не вдалося перезапустити інсталятор із вибраною темою. Спробуйте ще раз.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "release\VoiceGameTranslator\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
var
  ThemePage: TInputOptionWizardPage;
  RelaunchingForTheme: Boolean;
  LightThemeInstance: Boolean;
  ThemeAlreadySelected: Boolean;

function HasCommandLineParam(const Value: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), Value) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

procedure InitializeWizard;
begin
  LightThemeInstance := HasCommandLineParam('/VGT-LIGHT');
  ThemeAlreadySelected := HasCommandLineParam('/VGT-THEME-SELECTED');

  ThemePage := CreateInputOptionPage(
    wpWelcome,
    CustomMessage('ThemePageTitle'),
    CustomMessage('ThemePageDescription'),
    CustomMessage('ThemePageHint'),
    True,
    False
  );
  ThemePage.Add(CustomMessage('ThemeDark'));
  ThemePage.Add(CustomMessage('ThemeLight'));

  if LightThemeInstance then
    ThemePage.SelectedValueIndex := 1
  else
    ThemePage.SelectedValueIndex := 0;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := ThemeAlreadySelected and (PageID = ThemePage.ID);
end;

function RelaunchWithLightTheme: Boolean;
var
  ResultCode: Integer;
  Parameters: String;
begin
  Parameters := '/NOSTYLE /VGT-LIGHT /VGT-THEME-SELECTED /LANG=' + ActiveLanguage;
  Result := Exec(
    ExpandConstant('{srcexe}'),
    Parameters,
    ExtractFileDir(ExpandConstant('{srcexe}')),
    SW_SHOW,
    ewNoWait,
    ResultCode
  );
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;

  if (CurPageID = ThemePage.ID) and
     (ThemePage.SelectedValueIndex = 1) and
     (not LightThemeInstance) then
  begin
    if RelaunchWithLightTheme then
    begin
      RelaunchingForTheme := True;
      WizardForm.Close;
    end
    else
      MsgBox(CustomMessage('ThemeRelaunchError'), mbError, MB_OK);

    Result := False;
  end;
end;

procedure CancelButtonClick(CurPageID: Integer; var Cancel, Confirm: Boolean);
begin
  if RelaunchingForTheme then
  begin
    Cancel := True;
    Confirm := False;
  end;
end;
