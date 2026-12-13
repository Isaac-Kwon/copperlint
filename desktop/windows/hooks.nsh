; copperlint installer hooks. Before the app's files are replaced or removed, the app is closed, its
; own background program is stopped (only while it is idle) and the bundled program must be free.
; Exit code 2 of the stop command means that it is busy, or too old to say; then the user retries or
; cancels. Silent and passive runs cancel.

; The same program also runs for as long as an AI coding tool keeps its MCP connection. Replacing or
; removing its files then fails file by file and leaves a mix of two versions, so nothing is touched
; until it is closed. The installer closes those connections itself only after the person agreed:
; here, or in the app for an update (passive, COPPERLINT_CLOSE_MCP=1). Never in a silent run.
Var CopperlintCloseMcp

; Changes nothing. `copperlint mcp-connections` answers 10 with a line that names the connections, or
; 11 when the daemon is working on a board; an older program answers 2 and the steps below refuse.
!macro COPPERLINT_ASK_MCP
  ${IfNot} ${Silent}
  ${AndIf} $CopperlintCloseMcp S!= "1"
  ${AndIf} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
  ${AndIf} ${FileExists} "$INSTDIR\copperlint\_internal\base_library.zip"
    ${If} $PassiveMode = 1
      ReadEnvStr $0 "COPPERLINT_CLOSE_MCP"
      ${If} $0 S== "1"
        StrCpy $CopperlintCloseMcp "1"
        ; The app that the installer starts again must not inherit the approval.
        System::Call 'kernel32::SetEnvironmentVariable(t "COPPERLINT_CLOSE_MCP", p 0)'
      ${EndIf}
    ${Else}
      ${Do}
        nsExec::ExecToStack /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" mcp-connections'
        Pop $1
        Pop $2
        ${If} $1 S== "10"
          ${If} ${Cmd} `MessageBox MB_YESNO|MB_ICONQUESTION "copperlint has to close this first:$\r$\n$\r$\n$2$\r$\nThe AI tool stays open, but it loses its connection to copperlint: reconnect it (or restart it) afterwards.$\r$\n$\r$\nClose it now? No leaves everything running." /SD IDNO IDNO`
            Abort "Nothing was changed: an AI tool is connected to copperlint (MCP)."
          ${EndIf}
          StrCpy $CopperlintCloseMcp "1"
          ${ExitDo}
        ${ElseIf} $1 S== "11"
          ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "copperlint is busy with a board. Wait for it to finish and retry, or cancel." /SD IDCANCEL IDCANCEL`
            Abort "Nothing was changed: copperlint is busy with a board."
          ${EndIf}
        ${Else}
          ${ExitDo}
        ${EndIf}
      ${Loop}
    ${EndIf}
  ${EndIf}
!macroend

; An MCP client can start a connection or the daemon again at any moment, so every retry does all of it.
!macro COPPERLINT_RELEASE_PROGRAM
  ${If} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
    ${Do}
      StrCpy $1 "0"
      ; A half removed program cannot start and so cannot stop anything: it must not block a reinstall.
      ${If} ${FileExists} "$INSTDIR\copperlint\_internal\base_library.zip"
        ; Connections first, so that none starts the daemon again. It closes nothing while busy.
        ${If} $CopperlintCloseMcp S== "1"
          nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" mcp-connections --close'
          Pop $1
        ${EndIf}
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
      ; A tool may have connected since the question above.
      !insertmacro COPPERLINT_ASK_MCP
    ${Loop}
  ${EndIf}
!macroend

; The question comes first, so that "No" leaves the app open too. Then the app is closed: while it runs
; it can start the daemon again. The template checks for it only after these hooks.
!macro NSIS_HOOK_PREINSTALL
  !insertmacro COPPERLINT_ASK_MCP
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro COPPERLINT_RELEASE_PROGRAM
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro COPPERLINT_ASK_MCP
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro COPPERLINT_RELEASE_PROGRAM
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; Only the app's registration, in the data folder. Settings, logs and the host choice stay.
  Delete "$LOCALAPPDATA\copperlint\desktop.json"
!macroend
