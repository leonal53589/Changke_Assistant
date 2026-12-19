; Legacy embedded-Python launcher only. Current builds use scripts/build_windows.bat.
!ifndef LEGACY_DIR
  !error "Pass /DLEGACY_DIR=... only for a legacy embedded-Python directory."
!endif
SilentInstall silent
AutoCloseWindow true
ShowInstDetails nevershow
RequestExecutionLevel user
Icon "../assets/icon.ico"
OutFile "${LEGACY_DIR}\ChangkeFetch.exe"

Section
  SetOutPath "$EXEDIR"
  Exec '"$EXEDIR\python\pythonw.exe" "$EXEDIR\app\gui_app.py"'
SectionEnd
