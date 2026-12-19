Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!ifndef STAGE
  !error "请使用 scripts/build_windows.bat 构建。"
!endif
!ifndef VERSION
  !error "请使用 scripts/build_windows.bat 提供版本号。"
!endif
!define APP "荔园畅课助手"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ChangkeFetch"
Name "${APP}"
OutFile "${STAGE}\ChangkeFetch_Setup_v${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\ChangkeFetch"
InstallDirRegKey HKCU "Software\ChangkeFetch" "Install_Dir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
!define MUI_ICON "..\assets\icon.ico"
!define MUI_UNICON "..\assets\icon.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "本程序是社区维护的非官方公开测试版。需要 Microsoft Edge WebView2 运行时，校园登录需要 Chrome 或 Edge。使用 Codex CLI 或 Gemini CLI 时，请另行安装对应的命令行工具。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\ChangkeFetch.exe"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "ProductName" "${APP}"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "LegalCopyright" "Copyright (C) 2026 Changke_Fetch contributors"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "CompanyName" "Changke_Fetch contributors"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "FileDescription" "${APP}安装程序"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "FileVersion" "${VERSION}.0"

Section "Main"
  SetOutPath "$INSTDIR"
  File /r "${STAGE}\dist\ChangkeFetch\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\${APP}"
  CreateShortCut "$SMPROGRAMS\${APP}\${APP}.lnk" "$INSTDIR\ChangkeFetch.exe"
  CreateShortCut "$SMPROGRAMS\${APP}\卸载.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\${APP}.lnk" "$INSTDIR\ChangkeFetch.exe"
  WriteRegStr HKCU "Software\ChangkeFetch" "Install_Dir" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNKEY}" "Publisher" "Changke_Fetch contributors"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\ChangkeFetch.exe"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$DESKTOP\${APP}.lnk"
  Delete "$SMPROGRAMS\${APP}\${APP}.lnk"
  Delete "$SMPROGRAMS\${APP}\卸载.lnk"
  RMDir "$SMPROGRAMS\${APP}"
  !include "${STAGE}\uninstall.nsh"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNKEY}"
  DeleteRegKey HKCU "Software\ChangkeFetch"
SectionEnd
