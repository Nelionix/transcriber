Unicode true
RequestExecutionLevel user
SilentInstall silent
Name "Transcriber"
OutFile "Transcriber.exe"
Section
  SetOutPath "$EXEDIR"
  ExecWait '"$EXEDIR\runtime\pythonw.exe" "$EXEDIR\runtime\desktop.py"'
SectionEnd
