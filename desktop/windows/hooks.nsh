; copperlint installer hooks. The exit code of the stop command is ignored on purpose:
; a busy, missing or older background program never blocks the installer.

!macro COPPERLINT_STOP_OWN_DAEMON
  ${If} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
    nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" stop --if-host app'
    Pop $0
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro COPPERLINT_STOP_OWN_DAEMON
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro COPPERLINT_STOP_OWN_DAEMON
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; Only the app's registration. Settings, logs and the host choice stay.
  Delete "$LOCALAPPDATA\copperlint\desktop.json"
!macroend
