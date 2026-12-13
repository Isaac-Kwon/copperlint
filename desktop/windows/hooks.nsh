; copperlint installer hooks. The app's own background program is stopped before its files are
; replaced or removed, and only while it is idle. Exit code 2 of the stop command means that it is
; busy, or too old to say; then the user retries or cancels. Silent and passive runs cancel.

!macro COPPERLINT_STOP_OWN_DAEMON
  ; A half removed program cannot start and so cannot stop anything: it must not block a reinstall.
  ${If} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
  ${AndIf} ${FileExists} "$INSTDIR\copperlint\_internal\base_library.zip"
    ${Do}
      nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" stop --if-idle --if-host app'
      Pop $0
      ; Compared as text: nsExec also answers "error" or "timeout".
      ${If} $0 S== "0"
        ${ExitDo}
      ${EndIf}
      ${If} $PassiveMode = 1
        Abort "copperlint's background program could not be stopped."
      ${EndIf}
      ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "copperlint's background program could not be stopped. It may be busy. Wait for it to finish and retry, or cancel." /SD IDCANCEL IDCANCEL`
        Abort "copperlint's background program could not be stopped."
      ${EndIf}
    ${Loop}
  ${EndIf}
!macroend

; The same program also runs for as long as an AI coding tool keeps its MCP connection. Replacing or
; removing its files then fails file by file and leaves a mix of two versions, so nothing is touched
; until it has been closed. Silent runs cancel; passive runs (updates) ask, because a person is there.
!macro COPPERLINT_REQUIRE_PROGRAM_CLOSED
  ${If} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
    ${Do}
      ; A running program cannot be opened for writing. Opening to append changes nothing.
      ClearErrors
      FileOpen $0 "$INSTDIR\copperlint\copperlint.exe" a
      ${IfNot} ${Errors}
        FileClose $0
        ${ExitDo}
      ${EndIf}
      ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "copperlint is still running, for example in an AI coding tool that is connected to it (MCP). Close that program and retry, or cancel." /SD IDCANCEL IDCANCEL`
        Abort "copperlint is still running."
      ${EndIf}
    ${Loop}
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro COPPERLINT_STOP_OWN_DAEMON
  !insertmacro COPPERLINT_REQUIRE_PROGRAM_CLOSED
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro COPPERLINT_STOP_OWN_DAEMON
  !insertmacro COPPERLINT_REQUIRE_PROGRAM_CLOSED
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; Only the app's registration, in the data folder. Settings, logs and the host choice stay.
  Delete "$LOCALAPPDATA\copperlint\desktop.json"
!macroend
