Unicode true
RequestExecutionLevel user
Name "Transcriber 2.0.0"
InstallDir "$LOCALAPPDATA\Programs\Transcriber"
OutFile "Transcriber-2.0.0-Setup-x64.exe"
SetCompressor /FINAL zlib
Page license
LicenseData "app\LICENSE"
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Section
  SetOutPath "$INSTDIR"
  File /r "app\*"
  FileOpen $0 "$INSTDIR\installed.flag" w
  FileClose $0
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\Transcriber.lnk" "$INSTDIR\Transcriber.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber" "DisplayName" "Transcriber"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\Transcriber" "DisplayVersion" "2.0.0"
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
