Unicode true
RequestExecutionLevel user
Name "Transcriber ${VERSION}"
InstallDir "$LOCALAPPDATA\Programs\Transcriber"
OutFile "Transcriber-${VERSION}-Setup-x64.exe"
SetCompressor /FINAL zlib
!ifdef CERT
  !uninstfinalize 'signtool sign /sha1 ${CERT} /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 "%1"' = 0
!endif
Page license
LicenseData "app\LICENSE"
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Section
  SetOutPath "$INSTDIR"
  ; Stage the complete runtime on the same volume. Never merge package trees.
  IfFileExists "$INSTDIR\runtime\*.*" 0 stage
  IfFileExists "$INSTDIR\installed.flag" stage
  MessageBox MB_ICONSTOP "Existing runtime is not managed by this installer."
  Abort
stage:
  GetTempFileName $1 "$INSTDIR"
  IfErrors failed
  Delete "$1"
  SetOutPath "$1\new"
  File /r "app\runtime\*"
  SetOutPath "$INSTDIR"
  File "app\LICENSE"
  File "app\Transcriber.exe"
  IfFileExists "$INSTDIR\runtime\*.*" 0 activate
  ClearErrors
  Rename "$INSTDIR\runtime" "$1\previous"
  IfErrors failed
activate:
  ClearErrors
  Rename "$1\new" "$INSTDIR\runtime"
  IfErrors 0 installed
  Rename "$1\previous" "$INSTDIR\runtime"
failed:
  MessageBox MB_ICONSTOP "Close Transcriber and retry. Check available disk space."
  Abort
installed:
  RMDir /r "$1\previous"
  RMDir "$1"
  FileOpen $0 "$INSTDIR\installed.flag" w
  FileClose $0
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\Transcriber.lnk" "$INSTDIR\Transcriber.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber" "DisplayName" "Transcriber"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber" "UninstallString" '"$INSTDIR\Uninstall.exe"'
SectionEnd
Section "Uninstall"
  Delete "$SMPROGRAMS\Transcriber.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\installed.flag"
  Delete "$INSTDIR\Transcriber.exe"
  Delete "$INSTDIR\LICENSE"
  RMDir /r "$INSTDIR\runtime"
  RMDir "$INSTDIR"
SectionEnd
