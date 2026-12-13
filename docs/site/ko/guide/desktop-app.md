---
translates: 0bdd392c87b9
---

# 데스크톱 앱(Windows)

copperlint desktop은 copperlint 창을 브라우저 탭이 아닌 별도의 앱 창으로 보여 주는 Windows 앱입니다. 백그라운드
프로그램(데몬)을 포함한 copperlint 사본이 함께 들어 있으므로 Python이 필요 없습니다. 앱과 KiCad의 대화 상자와 버튼은
영어로 표시되므로, 이 문서에서는 화면의 문구를 그대로 적습니다.

!!! warning "아직 배포되지 않았습니다"
    첫 데스크톱 릴리스는 아직 게시되지 않았습니다. 앱은
    [GitHub Releases 페이지](https://github.com/Isaac-Kwon/copperlint/releases)에 올라갈 예정입니다. 그곳의 릴리스에
    설치 파일이 생기기 전까지는 [KiCad 플러그인](quickstart-kicad.md)이나 체크아웃을 사용하세요. 앱과 연동하는 KiCad
    쪽 기능(작업 넘기기와 상태 버튼)도 0.1.1 플러그인 패키지에는 없으며 다음 릴리스에 포함됩니다.

## 설치

1. [Releases 페이지](https://github.com/Isaac-Kwon/copperlint/releases)에서
   `copperlint_<version>_x64-setup.exe`를 내려받습니다.
2. 실행합니다. 설치 파일에는 코드 서명이 없어서 Windows SmartScreen이 *Windows의 PC 보호*를 표시합니다.
   **추가 정보**(More info)를 누른 다음 **실행**(Run anyway)을 누르세요. 위 페이지에서 직접 받은 파일에만 그렇게 하세요.
3. 앱은 현재 계정에만 설치되며 관리자 권한이 필요 없습니다. 시작 메뉴에 **copperlint desktop**으로 나타납니다.

앱은 Microsoft WebView2 런타임을 사용하며 Windows 11에는 이미 들어 있습니다. 없으면 설치 파일이 내려받습니다.

앱이 KiCad에 버튼을 추가하지는 않습니다. 버튼이 필요하면 [플러그인](quickstart-kicad.md)도 설치하세요.

## 백그라운드 프로그램을 누가 실행하는가

데몬 하나가 copperlint 창, KiCad 버튼, 코딩 에이전트(MCP)를 모두 담당합니다. 어느 copperlint 사본이 데몬을 시작할지는
사용자가 고릅니다.

| 선택 | 데몬이 시작되는 곳 | 앱의 역할 |
| --- | --- | --- |
| **데스크톱 앱**(권장) | 앱과 함께 설치된 사본 | 데몬을 시작하고 창을 보여 줌 |
| **KiCad 플러그인** | KiCad 안의 플러그인 Python 환경 | 창만 보여 줌 |

한 번만 묻습니다. 앱을 처음 실행할 때, 또는 앱이 설치되어 있으면 KiCad에서 copperlint 버튼을 처음 누를 때입니다.
선택은 언제든 바꿀 수 있습니다.

- copperlint 창: **Settings**의 *copperlint daemon* 항목. 실행 중인 데몬이 새 선택과 맞지 않으면 **Stop now**를 누릅니다.
- KiCad: **copperlint: status** 버튼(아래 참고).

보드 작업 중인 데몬은 전환을 위해 중지하지 않습니다. copperlint가 사용 중이라고 알려 주면 작업이 끝난 뒤 다시 시도하세요.

**데스크톱 앱**을 고르면 **copperlint: status**를 뺀 KiCad 버튼이 작업을 앱에 넘기고 앱이 창을 엽니다. 브라우저 탭이나 진행 페이지는 뜨지 않습니다.
**KiCad 플러그인**을 고르거나 앱이 없으면 버튼은 [빠른 시작](quickstart-kicad.md)에 적힌 대로 동작합니다.

### 코딩 에이전트(MCP)

MCP 클라이언트는 계속 `copperlint mcp-stdio`에 연결합니다. 실행 중인 데몬이 있으면 그것을 쓰고, 없으면 사용자가 고른
쪽의 데몬을 시작하므로, 전에 설정한 클라이언트는 전환한 뒤에도 바꿀 것이 없습니다(예외 하나는 아래에 있습니다). (데스크톱 앱보다 오래된 copperlint는
이 선택을 모르며, 실행 중인 데몬이 없으면 자기 데몬을 시작합니다.)

Python이 설치되어 있지 않다면 앱에 들어 있는 프로그램을 등록하세요. 앱의 데몬이 실행 중일 때는 창의 코딩 에이전트
설정이 이 작업을 해 줍니다. Claude Code에 직접 등록하려면 다음과 같이 합니다.

```powershell
claude mcp add copperlint -- "$env:LOCALAPPDATA\copperlint desktop\copperlint\copperlint.exe" mcp-stdio
```

**KiCad 플러그인**을 고른 상태에서는 이 내장 프로그램이 데몬을 시작하지 않습니다. 먼저 KiCad에서 copperlint를
시작하세요. 도구 목록과 다른 클라이언트는 [데몬과 MCP](daemon-mcp.md)를 참고하세요.

## KiCad의 상태 창

PCB 편집기 도구 모음의 **copperlint: status** 버튼을 누르면 브라우저에 작은 페이지가 열립니다. 데몬이 실행 중인지, 누가
시작했는지, 프로그램 경로, 포트와 버전, 플러그인과 앱의 버전, 이 KiCad의 연결 여부, 보드 세션, MCP 클라이언트, 창 로그인
수, 그리고 현재 선택을 보여 줍니다. 버튼으로 copperlint 창을 열고, 데몬을 실행할 쪽을 고르거나 바꾸고, 유휴 상태의 데몬을
중지하고, 페이지를 닫을 수 있습니다. 약 10분 동안 보지 않으면 페이지는 스스로 닫힙니다.

버튼을 누른 동작에 먼저 답이 필요할 때도 같은 페이지가 저절로 열립니다. 아직 선택하지 않았거나, 실행 중인 데몬이 선택과
다르거나, 데스크톱 앱을 골랐는데 앱이 설치되어 있지 않은 경우입니다.

## 버전이나 선택이 맞지 않을 때

앱은 선택과 맞지 않는 데몬을 말없이 사용하지 않고 다음과 같이 묻습니다.

| 상황 | 버튼 |
| --- | --- |
| 데스크톱 앱을 골랐는데 다른 곳에서 시작했거나 버전이 다른 데몬이 실행 중 | **Switch: stop it and start the app's**, **Open it in the browser**, **Quit** |
| KiCad 플러그인을 골랐고 그 데몬의 버전이 앱과 다름 | **Open in this app anyway**, **Open in the browser**, **Quit** |
| KiCad 플러그인을 골랐는데 앱의 데몬이 실행 중 | **Open it anyway**, **Stop it**, **Quit** |
| KiCad 플러그인을 골랐고 실행 중인 데몬이 없음 | **Switch to the desktop app**, **Quit**(종료한 뒤 KiCad에서 copperlint를 시작해도 됩니다) |

사용 중인 데몬은 중지하지 않습니다. 이 기능보다 오래된 데몬은 사용 중인지 알려 줄 수 없으므로, 앱은 중지하기 전에
확인을 받습니다. 선택이나 버전이 맞지 않는 데몬을 보여 주는 창은 제목 표시줄에 그 버전과 출처를 표시합니다.

앱의 마지막 창을 닫으면 앱이 종료됩니다. 데몬은 평소의 유휴 시간이 지날 때까지 계속 실행됩니다. 앱의 **copperlint**
메뉴에는 *Open in the browser*가 있습니다.

## 업데이트

- 앱은 시작할 때 GitHub에 새 릴리스가 있는지 확인합니다. **copperlint** 메뉴의 *Check for updates on start*로 끌 수 있고,
  같은 메뉴의 *Check for updates...*로 원할 때 확인할 수 있습니다.
- 묻지 않고 설치하는 일은 없습니다. **Install now** 또는 **Later**를 고릅니다. copperlint가 사용 중이면
  **Update on next start**를 고를 수 있습니다.
  다음 시작 때 앱은 데몬을 시작하기 전에 업데이트를 설치합니다. 데몬이 이미 실행 중이면 먼저 묻습니다(**Install now** 또는
  **Later**). 작업 중인 데몬은 중지하지 않습니다.
- 업데이트는 서명되어 있으며, 서명이 맞지 않는 파일은 앱이 거부합니다. 업데이트 키 없이 빌드한 앱은 업데이트 기능이 꺼져
  있습니다.
- 업데이트 확인과 다운로드는 사용자가 설정한 LLM 엔드포인트를 빼면 앱이 외부로 보내는 유일한 요청입니다. 보드 데이터는
  담기지 않습니다.
- copperlint에 AI 코딩 도구(MCP)가 연결되어 있으면 앱이 무엇을 닫아야 하는지 알려 주고 먼저 묻습니다. **예**를 누르면
  그 연결을 닫으며 나중에 도구를 다시 연결해야 하고, **아니요**를 누르면 아무것도 바뀌지 않습니다. 설치 프로그램의 자동(무음)
  실행은 아무것도 닫지 않고 중단합니다.

앱은 자신만 업데이트합니다. KiCad 플러그인은 KiCad의 Plugin and Content Manager에서 업데이트합니다.

## 저장 위치와 제거

| 폴더 | 내용 |
| --- | --- |
| `%LOCALAPPDATA%\copperlint desktop` | 설치된 앱과 앱의 copperlint 사본 |
| `%LOCALAPPDATA%\copperlint` | 사용자 데이터: 설정, 데몬을 누가 실행할지에 대한 선택, 로그(앱 로그는 `run\desktop.log`) |
| `%LOCALAPPDATA%\dev.isaack.copperlint.desktop` | 앱 창의 브라우저 데이터 |

Windows *설정*의 *앱*에서 **copperlint desktop**을 제거합니다. 앱과 앱 등록 정보만 지워지며 copperlint 데이터 폴더와
보드는 그대로 남습니다. 앱의 데몬이 사용 중이면 제거 프로그램이 다시 시도할지 취소할지 묻습니다.
copperlint에 AI 코딩 도구(MCP)가 연결되어 있으면 제거 프로그램은(이전 버전 위에 설치할 때도 마찬가지로) 그 연결을
닫기 전에 먼저 묻습니다.

**데스크톱 앱**을 고른 상태였다면, 제거한 뒤 KiCad 버튼을 누르면 상태 창이 열립니다. **Use the KiCad plugin**을 누르세요.
코딩 에이전트가 앱 폴더 안의 프로그램을 가리키고 있었다면 다시 등록하세요.

## 알아 둘 한계

창을 열 때 데몬은 일회용 로그인 링크를 명령줄에 담아 앱(또는 브라우저)을 시작합니다. 이 링크는 약 20초 동안 유효하며,
같은 사용자 권한으로 실행되는 다른 프로그램이 그곳에서 읽을 수 있습니다. 그렇게 생긴 로그인은 창의 **Logins**에
표시됩니다. [창이 로그인하는 방법](daemon-mcp.md)을 참고하세요.
