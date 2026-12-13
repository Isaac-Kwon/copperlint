; copperlint installer hooks. Before the app's files are replaced or removed, the app is closed, its
; own background program is stopped (only while it is idle) and the bundled program must be free.
; Exit code 2 of the stop command means that it is busy, or too old to say; then the user retries or
; cancels. Silent and passive runs cancel.

; The same program also runs for as long as an AI coding tool keeps its MCP connection. Replacing or
; removing its files then fails file by file and leaves a mix of two versions, so nothing is touched
; until it is closed. The installer closes connections only after its own question, interactive and
; passive (the updater) alike, and never in a silent run. One answer covers the connections it named,
; once: whatever connects later is asked about again.
!include "WordFunc.nsh"

; Process ids named in the question just answered with Yes, comma separated; empty otherwise.
Var CopperlintPids

; Changes nothing. `copperlint mcp-connections` answers 10 with `pids|description`, or 11 when the
; daemon the connections use is busy; an older program answers 2 and the steps below refuse.
!macro COPPERLINT_ASK_MCP
  StrCpy $CopperlintPids ""
  ${IfNot} ${Silent}
  ${AndIf} ${FileExists} "$INSTDIR\copperlint\copperlint.exe"
  ${AndIf} ${FileExists} "$INSTDIR\copperlint\_internal\base_library.zip"
    ${Do}
      nsExec::ExecToStack /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" mcp-connections'
      Pop $1
      Pop $2
      ${If} $1 S== "10"
        ${WordFind} "$2" "|" "+1" $3
        ${WordFind} "$2" "|" "+2" $4
        ${If} ${Cmd} `MessageBox MB_YESNO|MB_ICONQUESTION "copperlint has to close this first:$\r$\n$\r$\n$4$\r$\nThe AI tool stays open, but it loses its connection to copperlint: reconnect it (or restart it) afterwards.$\r$\n$\r$\nClose it now? No leaves it running and stops here." /SD IDNO IDNO`
          Abort "Nothing was closed: an AI tool is connected to copperlint (MCP)."
        ${EndIf}
        StrCpy $CopperlintPids $3
        ${ExitDo}
      ${ElseIf} $1 S== "11"
        ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "copperlint is busy with a board, or a running older copperlint cannot tell. Wait for it to finish (or stop it) and retry, or cancel." /SD IDCANCEL IDCANCEL`
          Abort "Nothing was closed: copperlint is busy with a board."
        ${EndIf}
      ${Else}
        ${ExitDo}
      ${EndIf}
    ${Loop}
  ${EndIf}
!macroend

; An MCP client can start a connection or the daemon again at any moment, so every retry checks all.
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
      ; Only after the daemon stopped, and only what the person was just asked about.
      ${If} $1 S== "0"
      ${AndIf} $CopperlintPids S!= ""
        nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" mcp-connections --close $CopperlintPids'
        Pop $3
        ; A connection may have started the daemon again before it was closed.
        nsExec::Exec /TIMEOUT=30000 '"$INSTDIR\copperlint\copperlint.exe" stop --if-idle --if-host app'
        Pop $1
      ${EndIf}
      ${If} $1 S== "0"
        ; A running program cannot be opened for writing. Opening to append changes nothing.
        ClearErrors
        FileOpen $0 "$INSTDIR\copperlint\copperlint.exe" a
        ${IfNot} ${Errors}
          FileClose $0
          ${ExitDo}
        ${EndIf}
        StrCpy $5 "copperlint is still running, for example in an AI coding tool that is connected to it (MCP). Close that program and retry, or cancel."
      ${Else}
        StrCpy $5 "copperlint's background program could not be stopped. It may be busy. Wait for it to finish and retry, or cancel."
      ${EndIf}
      ${If} $PassiveMode = 1
        ; Passive runs have no retry: go on only if something connected since and the person says yes.
        ${If} $1 S!= "0"
          Abort "$5"
        ${EndIf}
        !insertmacro COPPERLINT_ASK_MCP
        ${If} $CopperlintPids S== ""
          Abort "$5"
        ${EndIf}
      ${Else}
        ${If} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$5" /SD IDCANCEL IDCANCEL`
          Abort "$5"
        ${EndIf}
        !insertmacro COPPERLINT_ASK_MCP
      ${EndIf}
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
