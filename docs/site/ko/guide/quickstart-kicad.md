---
translates: 1da386e0fe6e
---

# 빠른 시작: KiCad 안에서 copperlint 쓰기

이 문서는 새로 설치한 상태에서 출발해, KiCad에서 부품을 끌어 놓으면 copperlint 점수가 바뀌는 것을 보고, 이어서 코딩 에이전트가
같은 보드 위에서 부품을 옮기게 하면서 모든 단계를 실행 취소할 수 있는 상태까지 한 줄기로 안내합니다.
다른 문서가 명령을 하나씩 설명한다면, 이 문서는 그 명령을 순서대로 정리한 것입니다. 회로도 작업까지 마친 새 보드라면
[회로도에서 배치까지](flow.md)에 단계가 정리되어 있고, copperlint 창의 Flow 탭에서 다음 단계를 확인할 수 있습니다.

## 실시간으로 반영되는 것과 버튼을 눌러야 하는 것

| 대상 | 동작 방식 |
| --- | --- |
| KiCad에서 부품 이동·회전·뒤집기 | **자동.** KiCad에는 변경 이벤트가 없으므로 copperlint가 주기적으로 조회(polling)하고, 변경이 안정되면 다시 린트합니다. 작은 보드에서는 1~2초 정도, 큰 보드에서는 더 걸립니다. 부품을 드래그하는 동안에는 KiCad가 요청을 거부하므로 놓을 때까지 갱신되지 않습니다. |
| 부품 추가·삭제, 부품 잠금 | **자동**이지만, 최대 10초에 한 번 하는 느린 전체 재읽기로만 감지됩니다. |
| 트랙, 비아, 존, 보드 외곽선, 네트 | **자동**이지만 부품 이동보다는 조금 느립니다. 작은 보드에서는 편집을 멈춘 뒤 3~5초 정도(2초마다 확인하고 편집이 안정되기를 기다립니다), 큰 보드에서는 더 걸립니다. copperlint가 보드 모델을 다시 읽고 재린트하며, 끝날 때까지 점수는 *provisional*(잠정)로 표시됩니다. copperlint 창이 보이거나 에이전트가 작업 중일 때만 확인하고, KiCad가 바쁠 때(드래그, 대화상자)는 확인하지 않으며, 확인 한 번의 비용에 비례해 간격을 늘립니다(아주 큰 보드에서는 최대 30초). |
| 패드 변경, 풋프린트 안의 네트 이름 변경 | 따로 감시하지 않습니다. *Lint now*를 누르세요(키 `l`). 창이 보이거나 에이전트가 작업 중이면 보드 모델을 약 30초마다 백그라운드에서 다시 읽기도 합니다. |
| KiCad의 오버레이 마커 | **요청할 때 그립니다.** 오버레이가 켜져 있었다면 에이전트 단계 뒤에는 자동으로 갱신됩니다. *내가* 편집한 뒤에는 다시 그려지지 않으며, 창에 *stale*(오래됨)로 표시되다가 *Refresh overlays*를 누르면 갱신됩니다. Controls 탭의 *Redraw overlays after my edits* 옵션을 켜면 대신 다시 그려 줍니다(기본값은 꺼짐, 7단계 참고). |
| 선택 | **양방향.** 창에서 KiCad로는 즉시 반영되고, KiCad에서 창으로는 copperlint 창이 보이는 동안 초당 약 4번 조회합니다. |
| 설계 의도(intent) 파일 | 저장하고 약 2초 안에 반영됩니다. |
| 에이전트의 변경 | **즉시** 반영되며 실행 취소할 수 있습니다. 한 단계가 KiCad 커밋 하나입니다. |

copperlint는 디스크의 파일이 아니라 KiCad에서 열려 있는 보드를 읽으므로, 지적 사항을 보려고 저장할 필요가 없습니다.

## KiCad의 플러그인 및 콘텐츠 관리자로 설치

가장 짧은 방법입니다. 터미널도, `uv`도, 체크아웃도 필요 없습니다. KiCad **10.0**이 필요하고, 처음 설치할 때는 인터넷에 연결되어 있어야 합니다.

1. KiCad 프로젝트 관리자에서 **Plugin and Content Manager**(상단 도구 모음의 패키지 아이콘)를 열고, 오른쪽 위의 **Manage...**를 눌러
   저장소 목록을 편집합니다.
2. **+**를 눌러 저장소를 추가하고 아래 주소를 붙여 넣은 다음 **Save**를 누릅니다. 그런 다음 관리자 맨 위의 저장소 드롭다운에서
   **copperlint**를 고릅니다.

    ```text
    https://isaac-kwon.github.io/copperlint/pcm/repository.json
    ```

3. **Plugins** 탭에서 **copperlint**를 선택하고 **Install**을 누른 뒤 **Apply Pending Changes**를 누릅니다.
4. KiCad가 *"This plugin requires the KiCad API, which is currently disabled ... Would you like to enable it?"*라고 물으면
   **Yes**를 고릅니다. (No를 골랐다면 아래 2단계처럼 *Preferences > Plugins > Enable KiCad API*를 직접 체크하세요.)
5. 이제 KiCad가 플러그인 전용 Python 환경을 만듭니다. 몇 초 정도 걸리며 화면에는 아무것도 표시되지 않습니다. 완료되면 PCB 편집기
   상단 도구 모음에 **copperlint: start session** 버튼이 나타납니다. 아직 없으면 잠시 기다린 뒤 PCB 편집기를 다시 여세요.
6. PCB 편집기에서 보드를 열고 버튼을 누릅니다. 브라우저에 copperlint 페이지가 바로 열리고, 각 단계가 진행되는 대로 하나씩 체크 표시됩니다.
   처음 한 번은 copperlint와 `kicad-python`을 플러그인 환경에 내려받아 설치하며(Python 패키지 약 100 MB, 1~2분), pip의 진행
   상황을 보여 줍니다. 이어서 copperlint 백그라운드 프로그램을 시작하고 지금 쓰고 있는 KiCad에 연결하면, 같은 페이지가 copperlint 창으로
   바뀝니다. 다음부터는 내려받기를 건너뜁니다.

관리자의 *Install from File...*로 `.zip` 파일을 설치했다면 3단계부터는 같습니다. 업데이트하려면 관리자를 열어 새 버전이 보일 때
**Update**를 누르세요. 업데이트 뒤 버튼이 나타나지 않거나 눌러도 반응이 없으면 *Preferences > PCB Editor > Plugins*에서 copperlint
액션을 오른쪽 클릭하고 **Recreate Plugin Environment**를 고르세요. Linux에서는 KiCad가 `PATH`의 첫 `python3`로 그 환경을 만들므로
(`venv` 모듈이 필요합니다), Windows와 macOS에서는 KiCad에 포함된 Python을 씁니다.

버전 0.1.0을 설치했다면 먼저 관리자에서 제거한 뒤 새 버전을 설치하세요. 패키지 식별자가 바뀌어 KiCad가 다른 패키지로
보기 때문에 그 자리에서 업데이트되지 않습니다. 0.1.0은 KiCad에서 한 번도 로드되지 않았으므로 잃는 것은 없습니다.

이 설치와 아래의 개발자 설치 중 하나만 쓰세요. 둘 다 `copperlint`라는 이름의 플러그인을 등록합니다.

## 개발자용: 체크아웃에서 설치

아래 1~3단계는 저장소 체크아웃에서 `uv`로 설치하는 방법입니다. 플러그인 및 콘텐츠 관리자로 설치했다면 4단계로 건너뛰세요.

## 1. copperlint 설치

Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다. 저장소를 체크아웃한 디렉터리에서 다음을 실행합니다.

```bash
uv sync
uv run copperlint --help
```

`uv sync`는 KiCad IPC API 클라이언트인 `kicad-python`도 함께 설치합니다. 3단계에서 KiCad가 나중에 copperlint를 시작할 수 있도록
이 Python 환경의 경로를 기록해 두므로, 체크아웃 디렉터리를 옮기지 마세요.

## 2. KiCad에서 API 켜기

KiCad **10.0**이 필요합니다. copperlint는 10.0.4(Windows)와 10.0.8(Linux 컨테이너)에서 테스트했으며 KiCad 9는 지원하지 않습니다.

1. KiCad에서 *Preferences > Preferences...*를 열고 **Plugins** 페이지를 선택합니다.
2. **Enable KiCad API**를 체크합니다.
3. 같은 페이지에서 **Python interpreter**가 선택되어 있는지 확인합니다(*Detect Automatically*로 찾을 수 있습니다). 선택되어 있지 않으면
   KiCad가 "external Python plugins will not be available"이라고 알리고 copperlint 툴바 버튼도 나타나지 않습니다.
4. KiCad를 다시 시작합니다. 재시작 없이도 API 서버가 켜지는지는 확인하지 못했으므로, 안전하게 재시작하세요.

이 설정은 `kicad_common.json`에 `api.enable_server`로 저장됩니다(Windows에서는 `%APPDATA%\kicad\10.0\`).

## 3. 플러그인 설치

```bash
uv run copperlint install-plugin
```

이 명령은 플러그인을 KiCad의 사용자별 플러그인 폴더에 복사합니다(이름이 `copperlint`이고 copperlint 것인 폴더만 건드립니다).
copperlint를 시작하는 방법을 기록한 `launcher.json`을 쓰고, 그 폴더 경로를 출력합니다. 설치하지 않고 폴더만 보려면
`uv run copperlint install-plugin --print-dir`을 실행합니다.

| 운영체제 | 플러그인 폴더 |
| --- | --- |
| Windows | `Documents\KiCad\10.0\plugins`(문서 폴더를 옮겼어도 따라갑니다) |
| macOS | `~/Documents/KiCad/10.0/plugins` |
| Linux | `$XDG_DATA_HOME/kicad/10.0/plugins`, 없으면 `~/.local/share/kicad/10.0/plugins` |

다른 폴더(Flatpak 설치, 포터블 KiCad)에는 `--dest 폴더`를, 다른 KiCad 버전에는 `--kicad-version`을 씁니다.

KiCad는 시작할 때 이 폴더를 읽습니다. KiCad가 이미 실행 중이었다면 다시 시작하거나 *Tools > External Plugins > Refresh Plugins*를
사용하세요. 그러면 **PCB 편집기**(프로젝트 관리자가 아님)의 위쪽 툴바에 **copperlint: start session** 버튼이 나타납니다.
플러그인은 *lint now*, *show window*, *clear overlays*도 등록하지만 툴바 버튼은 만들지 않습니다. 같은 기능은 copperlint 창에 있습니다.

## 4. 보드 열기

프로젝트를 열고 PCB 편집기(`.kicad_pcb`)를 엽니다. 저장도 내보내기도 필요 없습니다. 이 문서를 따라가는 동안 보드를 열어 두세요.

## 5. 세션 시작

**copperlint: start session**을 클릭합니다. 버튼을 누르면 내부에서는 다음이 일어납니다.

1. KiCad가 자신의 API 소켓 주소를 환경 변수에 담아 작은 스크립트를 실행합니다.
2. 스크립트는 copperlint 데몬이 실행 중이 아니면 백그라운드로 시작하고(루프백 전용, 임의의 포트, 내 컴퓨터 밖으로 나가지 않는 토큰),
   그 KiCad에 대한 라이브 세션을 요청합니다.
3. 데몬이 연결하여 보드를 읽고, 전체 린트를 실행한 뒤, 일회성 링크로 브라우저에서 copperlint 창을 엽니다.

첫 린트에는 몇 초가 걸립니다(부품이 수백 개인 보드는 더 오래 걸립니다). 창 위쪽에는 연결 상태(*Connected*), 점수(HARD 건수,
HARD 크기 합계, SOFT 비용), 추세가 표시됩니다.

!!! note "버튼이 없거나 터미널을 선호하는 경우"
    `uv run copperlint app`을 실행하고 창에서 **Open...**을 누르세요. 실행 중인 KiCad 창이 보드 이름과 함께 나열되며,
    **Attach**를 누르면 됩니다. 플러그인이 없어도 됩니다.

## 6. 지적 사항과 오버레이 읽기

창의 왼쪽에는 지적 사항 목록(티어, 룰, 우선순위, 레퍼런스 필터), 가운데에는 보드 그림, 오른쪽에는 Detail, Action log, History,
Controls, Agents 탭이 있습니다.

- 지적 사항에서 `Enter` 또는 `s`를 누르거나, *Select in KiCad*를 누르거나, 보드 그림에서 부품을 클릭하면 해당 부품이 **KiCad에서 선택되고
  화면이 그 부품으로 확대**됩니다. *Follow row in KiCad* 체크박스를 켜면 목록을 넘길 때마다 확대 없이 선택만 따라갑니다.
- 반대 방향으로, KiCad에서 부품을 선택하면 목록에서 그 부품이 관련된 지적 사항이 표시되고, *Only parts selected in KiCad*를 켜면 목록이
  그 부품이 관련된 지적 사항만 보이도록 필터링됩니다.

보드 위에서 직접 마커를 보려면 다음과 같이 합니다.

1. KiCad에서 사용자 레이어를 켭니다. *File > Board Setup > Board Editor Layers*에서 예를 들어 `User.1`을 체크합니다. copperlint는 레이어의
   활성화·비활성화나 이름 변경을 하지 않으며, 꺼진 레이어에는 별도 오류 없이 아무것도 나타나지 않습니다.
2. 창의 **Controls** 탭에서 *Overlays > Layer*에 레이어를 입력하고(목록에 켜진 레이어가 나옵니다. `User.N`, `Dwgs.User`, `Cmts.User`,
   `Eco1.User`, `Eco2.User`를 쓸 수 있습니다) *Set layer*를 누릅니다.
   이 단계를 건너뛰면 copperlint가 켜져 있는 첫 `User.N`(없으면 `Eco1.User`)을 그 입력란에 제안하고, **Overlays**를 누를 때 그 레이어를 씁니다.
   어느 레이어를 썼는지는 표시되는 메시지에 나옵니다. 둘 다 켜져 있지 않으면 KiCad에서 하나를 켜라고 알려 줍니다.
   에이전트에게는 이 기본값이 적용되지 않으며, 사람에게 물어보라는 안내를 받습니다.
3. 보드 그림 위쪽의 **Overlays**(또는 *Refresh overlays*)를 누릅니다.

이제 KiCad의 그 레이어에 지적 사항마다 원이 하나씩 그려집니다. HARD는 반지름 1.0 mm, SOFT는 0.6 mm이고 선 두께는 0.1 mm이며 처음 최대 50건까지입니다.
이 원은 일반 그래픽 항목이고 실행 취소할 수 있는 KiCad 커밋 하나로 만들어지며, **보드를 저장하면 함께 저장됩니다**.
마커가 있는 동안에는 창의 보드 그림 위에 빨간 안내가 나오고, 플러그인의 *start session*과 *show window* 액션도 경고 상자를 띄웁니다.
공유할 보드를 저장하기 전에는 *Clear overlays*(Controls 탭의 버튼이며, 마커가 켜져 있으면 보드 막대의 **Overlays** 버튼도 같은 역할)로 지우세요.

## 7. 고치고 갱신되는 것 보기

KiCad에서 지적 사항이 있는 부품을 더 나은 자리로 끌어다 놓습니다. 잠시 뒤 위쪽의 점수가 먼저 잠정값(*provisional* 태그, 옮긴 부품만으로 계산)으로,
이어서 정확한 값으로 바뀌고, 추세 화살표 방향이 달라지며, 지적 사항 목록과 이력 탭이 갱신됩니다. 오버레이가 켜져 있었다면 stale로 표시되므로
*Refresh overlays*를 누르세요.

트랙, 비아, 존, 외곽선, 네트를 편집했을 때도 멈춘 뒤 몇 초 안에 같은 방식으로 반영됩니다(창의 로그에 "you edited copper or the outline"이 나옵니다).
*Lint now*는 필요 없습니다.

Controls 탭의 **Redraw overlays after my edits**(기본값 꺼짐)를 켜면, 약 3초간 편집이 없을 때 보이는 오버레이를 다시 그립니다(최대 10초에 한 번).
기본값이 꺼짐인 이유는 다시 그릴 때마다 KiCad의 실행 취소 목록에 항목이 하나씩 쌓이기 때문입니다. 켜 두면 편집 직후의 `Ctrl+Z`가 내 편집이 아니라
다시 그리기를 먼저 취소하고, 다시 그리기가 KiCad의 다시 실행(redo) 목록도 지웁니다. 이를 감수할 때만 켜세요.

알아 둘 점은 다음과 같습니다.

- 직접 옮긴 부품은 세션이 끝날 때까지 **보류(hold)**됩니다. copperlint도 에이전트도 그 부품을 이후에 옮기지 않습니다.
  *Release holds*로 풀 수 있습니다.
- KiCad에서 모달 대화상자(예: 풋프린트 속성)가 열려 있으면 KiCad가 읽기와 쓰기를 거부합니다. copperlint는 *busy*로 표시하고 기다리며, 요청한 작업을 대기열에 넣습니다.
- 풋프린트 안의 패드나 네트 이름 변경은 감시하지 않으므로, 그런 변경 뒤에는 *Lint now*를 누르세요.

## 8. 설계 의도와 제조사 프로파일 연결

설계 의도와 제조사(fab) 프로파일은 **세션을 만들 때** 파일 위치로 연결되며, 툴바로 지정하지 않습니다.

- **설계 의도(intent):** copperlint는 `<보드 폴더>/copperlint/design_intent.yaml`을 읽습니다. 2초마다 변경을 확인하므로 파일을 저장하면 다시 린트되며,
  세션을 시작한 뒤에 만든 파일도 반영됩니다. 결과를 바꾸는 것은 `status: approved` 항목뿐입니다. 에이전트는 `proposed` 항목만 쓰고,
  승인은 사람이 합니다. 창에서는 **Flow** 탭을 열고 *Review and approve the plan*을 누른 뒤, 동의하는 항목을 체크하고 *Approve
  selected*를 누릅니다([창에서 검토하고 승인하기](flow.md#review-and-approve-in-the-window) 참고). 터미널에서는 다음과 같습니다.

  ```bash
  uv run copperlint intent check   --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb
  uv run copperlint intent approve --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb --by "Your Name" --all-proposed
  ```

- **제조사 프로파일:** **Flow** 탭에서 *Choose a fab profile*을 누르고 보드 제조사의 공정을 고르면, copperlint가 intent 파일의
  `project.fab_profile`에 적어 줍니다. 직접 하려면 그 파일에 `fab_profiles/` 폴더의 프로파일 이름(예: `jlcpcb_4l_standard`)을 적습니다.
  에이전트가 아직 열려 있지 않은 라이브 세션을 `open_session`으로 열 때 `fab`을 넘길 수도 있습니다.

파일 자체는 [설계 의도](intent.md)를 참고하세요.

## 9. Claude Code가 열려 있는 보드에서 작업하게 하기

MCP 서버를 한 번만 등록하면 됩니다. 터미널 없이 하려면 copperlint 창의 **Agents** 탭에서 *Connect a coding agent*를 누르세요.
*Add copperlint to Claude Code*는 Claude Code의 `claude mcp add`를 대신 실행하고(모든 프로젝트에 적용되며, copperlint를 실행하는
Python의 전체 경로를 사용합니다), *Install the skills*는 copperlint 스킬을 `~/.claude/skills`에 복사합니다. 그다음 새 Claude Code 세션을
시작하세요. Claude Code 자체는 설치되어 있어야 하며, 다른 MCP 클라이언트라면 복사해 쓸 수 있는 설정이 창에 표시됩니다.

터미널에서 하려면 1단계의 환경을 찾도록 `uv`로 실행합니다(경로는 본인 것으로 바꾸세요).

```bash
claude mcp add copperlint -- uv run --directory /path/to/copperlint copperlint mcp-stdio
```

`copperlint mcp-config`가 이 명령을 대신 출력해 줍니다. `copperlint`가 `PATH`에 있으면 짧은 `copperlint mcp-stdio`를, 없으면 실행 중인 Python의
전체 경로를 쓰는 형태(`<python> -m copperlint mcp-stdio`)를 Claude Code용과 일반 JSON 두 가지로 출력합니다. 1단계의 환경 안에서
(`uv run copperlint mcp-config`) 실행해야 그 환경의 Python 경로가 나옵니다.
stdio 명령은 툴바 버튼이 시작한 것과 같은 데몬에 연결하며, 데몬이 없으면 시작합니다.
터미널에서 `claude` 명령을 찾을 수 없거나 Claude Code에 copperlint 스킬도 설치하려면 [데몬과 MCP](daemon-mcp.md)의
*`claude` 명령을 찾을 수 없을 때*와 *프롬프트와 스킬* 절을 참고하세요.

먼저 KiCad에서 세션을 시작한 뒤(5단계) Claude Code에 예를 들어 이렇게 요청하세요.

> copperlint를 써 주세요. `list_sessions`를 호출하고, 목록에 있는 라이브 세션에서 작업하세요(새 세션을 열지 마세요). 린트 리포트를 받아서
> `apply_actions`로 HARD 지적 사항부터 고치되, 적용 전에 드라이런으로 먼저 확인하고, 무엇을 바꿨는지 알려 주세요.

화면에서 보게 되는 것은 다음과 같습니다.

- `apply_actions` 한 번이 **`copperlint: ...`라는 이름의 KiCad 커밋 하나**입니다. 부품이 화면에서 움직이고, Edit > Undo에는 단계마다 항목이 하나씩 쌓입니다.
  창의 작업 로그와 이력 탭에 각 단계와 그 뒤의 점수가 나열됩니다.
- HARD 건수를 늘리는 단계는 **아무것도 움직이기 전에 거부**됩니다. 에이전트가 `transaction`(begin 후 commit)으로 단계를 묶었는데 끝에서 HARD 건수가 늘어나 있으면,
  copperlint가 보상 커밋을 하나 더 추가해 묶음 전체를 롤백합니다(따라서 그 롤백도 실행 취소 항목 하나입니다).
- 잠긴 풋프린트(KiCad에서 또는 intent로 잠근 것)와 직접 옮긴 부품은 절대 이동하지 않습니다.
- 한도는 트랜잭션당 50단계, 에이전트 세션당 1000단계입니다. 개선되지 않는 단계가 5번 또는 롤백이 3번 쌓이면 *Resume agents*를 누를 때까지 에이전트의 쓰기가 멈춥니다.
- **Controls** 탭에 *Pause agents*, *Commit agent work*, *Roll back agent work*가 있고, Agents 탭에서 에이전트의 호출을 볼 수 있습니다.

## 10. 실행 취소

KiCad에서 `Ctrl+Z`를 누르면 마지막 단계(에이전트의 단계일 수 있음)가 취소됩니다. copperlint는 보드가 이전 상태로 돌아간 것을 알아채고, 에이전트가 다음 쓰기
작업을 시도할 때 "revert detected"로 알려 줍니다. 그러면 에이전트는 보드를 다시 읽은 뒤에야 계속할 수 있습니다. Controls 탭의 *Revert to checkpoint*는
여러 단계를 한꺼번에 되돌립니다.

## 11. 종료

- *Clear overlays*(창에서, 또는 툴바에 추가했다면 툴바 액션)로 보드에서 마커를 지웁니다.
- 브라우저 탭을 닫아도 아무것도 멈추지 않습니다. Controls 탭의 *Close session*이 세션을 끝내며, 보드는 그대로 남습니다.
- Controls 탭에서 *Stop copperlint*를 두 번 누르거나 `uv run copperlint stop`으로 데몬을 멈춥니다. 직접 멈추지 않더라도 열린 창, 실행 중인 작업, 열린 트랜잭션이 없는 상태로 60분이 지나면 자동으로 종료됩니다.
  KiCad가 먼저 닫히면 KiCad가 다시 실행될 때 세션이 다시 연결됩니다(재시도 간격은 2~10초).
- `uv run copperlint status`로 데몬의 실행 여부와 세션 목록을 확인합니다.

## 문제 해결

| 문제 | 원인과 해결 |
| --- | --- |
| 플러그인 및 콘텐츠 관리자로 설치한 뒤 **copperlint** 버튼이 없음 | KiCad가 아직 플러그인의 Python 환경을 만드는 중이거나(몇 초 소요), API가 꺼져 있습니다. 기다린 뒤 PCB 편집기를 다시 여세요. 그래도 없으면 *Recreate Plugin Environment*(위 참조)를 쓰세요. Linux에서는 `venv` 모듈이 있는 `python3`가 `PATH`에 있어야 합니다. |
| copperlint 페이지가 설치 실패를 알림 | 네트워크 연결이 없거나, 프록시가 막고 있거나, GitHub에 연결할 수 없는 경우입니다. 페이지의 *Details*에 pip 출력이 나옵니다. 연결 문제를 해결한 뒤 버튼을 다시 누르면 설치를 다시 시도합니다. |
| PCB 편집기에 **copperlint** 버튼이 없음(개발자 설치) | 플러그인 폴더가 KiCad가 읽는 폴더가 아니거나(`install-plugin --print-dir`로 확인), KiCad를 다시 시작하거나 새로 고치지 않았거나(*Tools > External Plugins > Refresh Plugins*), *Preferences > Plugins*에 Python 인터프리터가 선택되지 않았거나, PCB 편집기가 아니라 프로젝트 관리자에 있는 경우입니다. |
| 버튼을 눌러도 아무 일도 일어나지 않음 | 정상이라면 브라우저에 copperlint 페이지가 바로 열립니다. 열리지 않으면 오류 창(Windows) 또는 KiCad의 stderr에 원인이 표시됩니다. 흔한 원인은 `install-plugin` 뒤에 체크아웃이나 `.venv`를 옮기거나 다시 만든 경우입니다. `install-plugin`을 다시 실행하세요. |
| "Cannot connect to KiCad" 또는 Open 대화상자의 *No running KiCad ... found* | API가 꺼져 있거나(2단계), 켠 뒤 KiCad를 재시작하지 않았습니다. 보드가 열려 있지 않거나 로딩 중인 KiCad는 아직 응답하지 않습니다. Flatpak KiCad는 플러그인 폴더와 소켓이 `~/.var/app/org.kicad.KiCad/` 아래에 있습니다(폴더는 `--dest` 사용). |
| KiCad 창이 여러 개 | 툴바 버튼은 항상 클릭한 그 KiCad를 씁니다. **Open...** 대화상자에는 접근할 수 있는 모든 인스턴스가 나옵니다. **Windows에서는 가장 먼저 시작한 KiCad만 API 엔드포인트를 갖습니다.** 나머지는 연결할 수 없습니다. Linux와 macOS에서는 인스턴스마다 자체 소켓이 있습니다. |
| 편집해도 지적 사항이 바뀌지 않음 | 부품 이동, 회전, 뒤집기, 트랙, 비아, 존, 외곽선, 네트 목록은 자동으로 추적됩니다(구리 쪽은 몇 초 뒤). 패드 변경은 추적하지 않으므로 *Lint now*를 누르세요. 구리 변경은 copperlint 창이 보일 때만 확인합니다. 배지가 *busy*이면 KiCad에서 대화상자가 열려 있거나 드래그 중인 것입니다. |
| 오버레이가 지워지지 않거나 오래됐거나 없음 | KiCad 보드 설정에서 오버레이 레이어가 켜져 있지 않거나, Controls에서 레이어를 지정하지 않았거나, 편집 뒤 마커가 오래된 상태입니다(*Refresh overlays*). *Clear overlays*는 copperlint가 만든 마커를 모두 지웁니다. 마커는 일반 원이므로 `Ctrl+Z`로도 지울 수 있습니다. |
| 창에 *Login expired* 또는 *Daemon stopped* | 데몬이 재시작되었거나 멈췄습니다. 툴바 버튼을 다시 클릭하거나 `uv run copperlint app`을 실행하세요. |
| 포트 사용 중, 또는 "another process holds the daemon lock" | 기본적으로 데몬은 비어 있는 아무 포트나 쓰므로, 충돌은 `--port`를 고정했을 때만 생깁니다. `uv run copperlint status`를 실행해 데몬이 보이면 `copperlint stop`을 실행하세요. 데몬이 없다고 나오는데 오류가 계속되면 작업 관리자에서 남아 있는 `copperlint` Python 프로세스를 종료하세요. |
| 에이전트가 같은 KiCad에 두 번째 세션을 엶 | 생기지 않아야 합니다. 소켓 없이 live로 `open_session`을 하면 플러그인이 연 세션(또는 라이브 세션이 정확히 하나일 때 그 세션)을 돌려줍니다. KiCad를 여러 개 쓴다면 에이전트가 `kicad_socket`을 넘겨야 합니다. |

## 운영체제별 차이

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| 플러그인 폴더 | `Documents\KiCad\10.0\plugins` | `~/Documents/KiCad/10.0/plugins` | `~/.local/share/kicad/10.0/plugins` |
| KiCad API 엔드포인트 | 명명된 파이프, 첫 번째 인스턴스만 | Unix 소켓 `/tmp/kicad/api.sock`, 이후 `api-<pid>.sock` | macOS와 같음(Flatpak: `~/.var/app/org.kicad.KiCad/` 아래) |
| 버튼의 오류 표시 | 메시지 상자 | stderr로만 출력 | stderr로만 출력 |
| 데몬 파일 | `%LOCALAPPDATA%\copperlint` | `~/.cache/copperlint/run`, `~/.local/share/copperlint` | `$XDG_RUNTIME_DIR/copperlint`, `~/.local/share/copperlint` |

## 검증된 범위

브리지(5~7단계와 9단계: 읽기, 이동, 단계당 실행 취소 항목 하나, 사용자 이동의 보류 처리, 실행 취소 감지)는 컨테이너 안의 KiCad 10.0.8에서 테스트했습니다.
플러그인 스크립트와 데몬의 툴바 액션 처리는 모의 KiCad를 사용하는 테스트로 검증했습니다. 툴바 버튼 자체와 플러그인 및 콘텐츠 관리자를 통한 설치는 실제 데스크톱 KiCad에서 아직 확인하지 못했고,
macOS에서는 아무것도 실행해 보지 않았습니다(경로는 KiCad의 관례를 따릅니다). 버튼이 나타나지 않으면 `copperlint app`과 **Attach**를 쓰고, 알려 주세요.
