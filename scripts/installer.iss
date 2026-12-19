; ==============================================================================
; Inno Setup Script for 荔园畅课资料拉取助手 (Changke_Fetch) Windows Installer
; ==============================================================================

#define MyAppName "荔园畅课助手"
#ifndef Stage
  #error Pass /DStage=<the package-win-... directory created by scripts/build_windows.bat>
#endif
#include Stage + "\version.iss"
#define MyAppPublisher "Changke_Fetch contributors"
#define MyAppExeName "ChangkeFetch.exe"

[Setup]
AppId={{5E7A8A3B-B2B4-4D6C-8D1F-18E478C8B920}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppVerName={#MyAppName} {#MyAppVersion}（非官方公开测试版）
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\ChangkeFetch
DisableProgramGroupPage=yes
OutputDir={#Stage}
OutputBaseFilename=ChangkeFetch_Setup_v{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
#if FileExists(CompilerPath + "Languages\ChineseSimplified.isl")
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#Stage}\dist\ChangkeFetch\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
