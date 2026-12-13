; copperlint installer hooks. Before the app's files are replaced or removed, the app is closed, its
; own background program is stopped (only while it is idle) and the bundled program must be free.
; Exit code 2 of the stop command means that it is busy, or too old to say; then the user retries or
; cancels. Silent and passive runs cancel.

; The same program also runs for as long as an AI coding tool keeps its MCP connection. Replacing or
; removing its files then fails file by file and leaves a mix of two versions, so nothing is touched
; until it has been closed. An MCP client can start the daemon again at any moment, so every retry
; does both checks.
!macro COPPERLINT_RELEASE_PROGRAM
  ${If} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
    ${Do}
      StrCpy $1 "0"
      ; A half removed program cannot start and so cannot stop anything: it must not block a reinstall.
      ${If} ${FileExists} "$INSTDIR\copperlint\_internal\base_library.zip"
        nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" stop --if-idle --if-host app'
        Pop $1
      ${EndIf}
      ; Compared as text: nsExec also answers "error" or "timeout".
      ${If} $1 S== "0"
        ; A running program cannot be opened for writing. Opening to append changes nothing.
        ClearErrors
        FileOpen $0 "$INSTDIR\copperlint\copperlint.exe" a
        ${IfNot} ${Errors}
          FileClose $0
          ${ExitDo}
        ${EndIf}
        StrCpy $2 "copperlint is still running, for example in an AI coding tool that is connected to it (MCP). Close that program and retry, or cancel."
      ${Else}
        StrCpy $2 "copperlint's background program could not be stopped. It may be busy. Wait for it to finish and retry, or cancel."
      ${EndIf}
      ${If} $PassiveMode = 1
        Abort "$2"
      ${EndIf}
      ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$2" /SD IDCANCEL IDCANCEL`
        Abort "$2"
      ${EndIf}
    ${Loop}
  ${EndIf}
!macroend

; The app is closed first: while it runs it can start the daemon again. The template checks for it
; only after these hooks.
!macro NSIS_HOOK_PREINSTALL
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro COPPERLINT_RELEASE_PROGRAM
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro COPPERLINT_RELEASE_PROGRAM
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; Only the app's registration, in the data folder. Settings, logs and the host choice stay.
  Delete "$LOCALAPPDATA\copperlint\desktop.json"
!macroend
