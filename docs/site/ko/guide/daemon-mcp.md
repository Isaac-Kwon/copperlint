---
translates: 11c0d743fe8a
---

# 데몬과 코딩 에이전트용 MCP

데몬은 사용자당 프로세스 하나입니다. 보드 세션(라이브, 오프라인, 리포트 전용)을 보관하고, 파일을 감시하고, 작업(DRC,
사람 체크포인트)을 실행하며, 대시보드와 MCP 서버를 함께 제공합니다.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN] [--launch-url-on-console]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## 보안

데몬은 루프백 인터페이스에만 바인딩됩니다. 요청에는 세션별 bearer 토큰(또는 copperlint 창의 로그인 쿠키)이 필요하고,
Host와 Origin 헤더를 검증합니다. 보드 데이터는 어디로도 전송되지 않습니다. 허용되는 외부 통신은 사용자가 직접 설정한
LLM 엔드포인트로 가는 것뿐입니다.

사람이 하는 작업(의도 승인, 어셈블리 단계 답변, 채팅의 실행 버튼, 홀드 해제)은 창 로그인으로만 허용되고 bearer
토큰으로는 허용되지 않습니다. 이것으로 MCP 클라이언트와 채팅 모델을 막습니다.

### 창이 로그인하는 방법

데몬이 브라우저나 [데스크톱 앱](desktop-app.md)에 창을 직접 엽니다. 이때 쓰는 일회용 링크는 한 번만 사용할 수 있고 약 20초 동안 유효합니다.
`copperlint app`, `copperlint view`, KiCad 버튼은 데몬에 창 열기를 요청할 뿐이며, 응답에는 창이 열렸는지 여부만 담기고
링크는 담기지 않습니다. 따라서 bearer 토큰을 가진 프로그램(코딩 에이전트, 스크립트)은 창을 띄울 수는 있어도 로그인할
수는 없습니다. 데몬은 창을 2초에 1번, 1분에 6번까지만 엽니다.

다른 브라우저에서 로그인하면 열려 있는 모든 창에 *Sign out* 버튼이 있는 알림(*New window login 3fa2c1d0, 14:02*)이
표시됩니다. 창 헤더의 **Logins**(단축키 `a`)는 활성 로그인 목록을 보여줍니다. 각 로그인이 어떤 경로로
생성되었는지(copperlint가 연 창, 다른 브라우저용 링크, 데몬 콘솔의 링크), 언제 시작되었는지, 마지막으로 언제
활동했는지, 사람 명의로 몇 번 작업했는지가 표시됩니다. *Sign out*을 누르면 해당 로그인은 즉시 종료됩니다. 이후 요청은
거부되고 이벤트 스트림도 닫힙니다. 같은 링크를 두 번째로 열면 *This link was already used*가 표시됩니다. 첫 로그인은
그대로 유지되므로 로그인 목록을 확인하세요.

다른 브라우저에서 로그인하는 방법은 두 가지이며, 둘 다 에이전트가 아니라 사용자가 직접 쓰기 위한 것입니다.

- **Logins**의 *Link for another browser*는 2분 동안 유효한 일회용 링크를 만들어 현재 창에 표시합니다.
- `copperlint serve --launch-url-on-console`은 데몬을 터미널에서 포그라운드로 실행하고, 브라우저를 여는 대신 각 창의
  링크를 해당 터미널에 출력합니다. `copperlint status`와 창의 안내 배너에 이 모드가 표시됩니다. 백그라운드 데몬
  (`--detach`로 실행했거나 `copperlint app`이 시작한 데몬)에서는 이 옵션을 사용할 수 없습니다.

`copperlint app --print-url`과 `--no-browser`는 제거되었습니다. 출력된 링크가 있으면 그 명령을 실행한 쪽이 로그인할 수
있기 때문입니다.

이 방식으로도 막을 수 없는 한계가 있습니다. 같은 컴퓨터에서 같은 사용자 계정으로 실행되는 프로그램은 여전히 로그인
과정에 개입할 수 있습니다. 브라우저가 시작되는 동안 명령줄에서 링크를 읽거나, 브라우저 쿠키를 빼내거나, 변조된 데몬을
실행할 수 있습니다. 이러한 로그인도 **Logins**에 표시되고 데몬 로그에 기록됩니다. 데몬 로그는 창을 연 기록과 모든
로그인을 짧은 로그인 ID와 함께 남기며, 코드, 토큰, 쿠키, CSRF 값은 기록하지 않습니다. 계획의 단계 이력은 사람 명의로
제출된 모든 어셈블리 답변에 해당 ID를 기록합니다.

## MCP

`copperlint mcp-stdio`는 stdio로 MCP로 통신하고 데몬으로 프록시합니다(`--no-start`를 지정하지 않으면 데몬을 시작합니다).
클라이언트용 설정은 다음으로 출력합니다.

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Claude Code에서는 `claude mcp add copperlint -- copperlint mcp-stdio`를 실행합니다. `copperlint`가 `PATH`에 없으면
그 대신 `copperlint mcp-config`가 출력하는 명령으로 서버를 등록하세요. 이 명령은 copperlint 환경에서 실행해야(예:
`uv run copperlint mcp-config`) 그 환경의 Python 경로가 나옵니다.

### `claude` 명령을 찾을 수 없을 때

Claude Code의 `/mcp`는 이미 등록된 서버를 다시 연결하거나 켜고 끌 뿐, 새 서버를 추가하지는 못합니다. 터미널에서
`claude` 명령을 찾을 수 없으면(예: VS Code 확장만 쓰는 경우) 다음 두 방법 중 하나를 쓰세요.

- **VS Code 확장에 포함된 CLI.** 확장 폴더의 `resources/native-binary/` 아래에 `claude` 실행 파일이 있습니다.
  Windows에서 최신 버전 확장 폴더를 사용하는 예는 다음과 같습니다.

  ```powershell
  & "$env:USERPROFILE\.vscode\extensions\anthropic.claude-code-<version>-win32-x64\resources\native-binary\claude.exe" mcp add copperlint -- <command printed by copperlint mcp-config>
  ```

  이렇게 하면 서버가 이 프로젝트 폴더와 현재 사용자 계정에만 등록됩니다. Claude Code의 기본 범위인 `local`입니다.

- **`.mcp.json` 파일.** 프로젝트 폴더에 `copperlint mcp-config`가 출력하는 범용 JSON을 담은 `.mcp.json`을 만듭니다.
  새 세션을 시작할 때 Claude Code가 이 서버를 허용할지 한 번 묻습니다. 이 파일에는 현재 컴퓨터에서만 유효한 경로가
  포함되어 있으므로 커밋하지 마세요.

그다음 Claude Code 세션을 새로 열거나, `/mcp`에서 copperlint를 선택해 다시 연결합니다. `/mcp`에서 등록된 서버와 연결
상태를 확인할 수 있습니다.

서버는 28개의 도구를 제공합니다.

| 그룹 | 도구 |
| --- | --- |
| 세션 | `list_sessions`, `open_session`, `get_board_summary` |
| 읽기 | `get_lint_report` (`violation`: 위반 하나 자세히 보기), `get_components`, `get_pins`, `get_placement_map`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| 변경 | `apply_actions` (`dry_run`: 미리보기만), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| 흐름과 작업 | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| 계획 | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

인자 하나만 다르던 도구들은 그 인자를 받는 도구 하나로 합쳤습니다. 예전 이름
(`get_violation`, `preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`)은 목록에 나오지 않지만,
예전 인자로 그대로 호출할 수 있으므로 저장해 둔 프롬프트와 스크립트는 계속 동작합니다.

<a id="stage-tool-sets"></a>

### 단계별 도구 묶음

모델은 목록이 짧을수록 더 잘 고릅니다. copperlint는 MCP 클라이언트에게 한 단계의 도구만 줄 수 있습니다. 공통
도구(`list_sessions`, `open_session`, `get_board_summary`, `get_flow`, `get_job`, `cancel_job`,
`request_human_checkpoint`, `select_in_kicad`)에 프로필의 도구를 더한 것입니다.

| 프로필 | 공통 도구에 더하는 도구 | `tools/list` |
| --- | --- | --- |
| `planner` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph`, `get_planner_context`, `propose_intent`, `get_assembly`, `propose_assembly` | 도구 19개, 19.7 kB |
| `placer` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_placement_map`, `get_assembly`, `apply_actions`, `apply_fix`, `transaction`, `overlays`, `run_placer`, `run_drc`, `export_copy` | 도구 21개, 18.3 kB |
| `assembly` | `get_lint_report`, `get_components`, `get_assembly`, `assembly_step`, `propose_assembly`, `overlays`, `export_copy` | 도구 15개, 15.7 kB |
| `all` (기본값) | 모든 도구 | 도구 28개, 29.3 kB |

`copperlint-planner` 스킬에는 `planner`, `copperlint-placer`에는 `placer`, `assemble_board` 프롬프트에는
`assembly`가 필요하고, `copperlint-flow`에는 `all`(또는 아래의 `dynamic`)이 필요합니다.

단계별 도구 묶음은 직접 켜기 전까지 꺼져 있습니다. copperlint 창의 *Settings*에서 *Stage tool sets for coding
agents*를 바꾸거나, `config.toml`의 `[mcp]` 섹션에 `stage_profiles`를 적습니다.

- `off`(기본값): 모든 클라이언트가 모든 도구를 봅니다. 프로필을 요청한 클라이언트도 모든 도구를 받습니다. 서버의
  안내문(instructions)에 그렇게 적히고, 데몬 로그에도 한 번 남습니다.
- `connect`: 클라이언트가 연결할 때 프로필을 요청합니다. 요청하지 않으면 `all`을 받습니다.
- `dynamic`: `connect`와 같고, 프로필을 요청하지 않은 클라이언트는 보드의 흐름 단계를 따라갑니다. approve 단계까지는
  `planner`, assemble 단계에서는 `planner`와 `assembly`, place 단계부터와 끝난 보드에서는 `placer`입니다. 단계가
  바뀌면 그 클라이언트에게 보내는 서버의 다음 응답이 `notifications/tools/list_changed`로 시작합니다. 이 알림은
  응답 앞에 짧은 이벤트 스트림으로 붙고, 열린 채로 남는 스트림은 없습니다. JSON만 받는 클라이언트는 다음
  `tools/list`에서 새 목록을 봅니다. 이런 클라이언트만 서버 기능(capabilities)에서 `tools.listChanged: true`를
  받습니다.

클라이언트는 이렇게 프로필을 요청합니다.

```bash
claude mcp add copperlint-planner -- copperlint mcp-stdio --profile planner
copperlint mcp-config --profile placer          # 다른 클라이언트용으로 같은 내용
```

HTTP에서는 `/mcp?profile=planner` 쿼리나 `Copperlint-Profile: planner` 헤더를 씁니다. 모르는 프로필은 연결할 때
거부됩니다. 목록에 없는 도구를 호출하면 `not_in_profile` 오류로 거부됩니다. 이 오류는 클라이언트가 가진 도구 묶음,
그 도구가 들어 있는 묶음, 그 도구를 쓰려면 어떻게 연결하는지(`--profile placer`, 모든 도구는 `all`)를 알려 줍니다.
예전 도구 이름은 바뀐 도구를 따릅니다. `begin`은 `transaction` 호출이므로 `placer`에 속합니다. 바꾼 설정은 그 뒤에
연결하는 클라이언트부터 적용됩니다.

창은 *Settings*를 데몬 데이터 폴더의 `settings.json`에 저장합니다. 여기에 저장된 값은 `config.toml`의 같은 키보다
우선합니다.

```toml
[mcp]
stage_profiles = "connect"   # off | connect | dynamic

[chat]
stage_tools = true           # AI 채팅의 단계별 도구 묶음, AI 채팅 참고
```

`GET /api/v1/settings`는 설정 목록을 보여 주고, `POST /api/v1/settings`에 `{"values": {"mcp.stage_profiles":
"dynamic"}}`를 보내면 설정이 바뀝니다. 둘 다 창의 로그인만 받습니다.

에이전트는 리포트가 측정하는 것만 최적화합니다. `apply_actions`에 `dry_run: true`를 주면 아무것도 바꾸지 않고 적용
전후 점수만 보여 주는 드라이런이 됩니다. 이 인자가 없으면 `apply_actions`는 한 단계(KiCad에서는 실행 취소(undo) 항목 하나)를 적용하며, 별도
지시가 없으면 HARD 개수를 늘리는 집합은 거부합니다. `transaction`의 `commit`은 HARD 개수가 늘었으면 트랜잭션 전체를
롤백합니다. 잠겼거나 보류(hold)된 풋프린트는 절대 이동하지
않으며, 오프라인 세션은 `export_copy`를 통해 새 폴더에만 저장합니다.

계획 도구는 [플래너 에이전트](planner.md)가 사용합니다. `get_planner_context`는 부품, 데이터시트, 아직 답이 없는 질문을
반환하고, `propose_intent`는 인용이 붙은 항목을 `status: proposed`로 기록합니다. 사람이 승인하기 전까지는 어떤 린트 결과도
바꾸지 않습니다. `get_project_docs`, `get_netgraph`, `propose_assembly`는 큰 보드의 조립 계획을 만들 때 사용합니다. 자세한
내용은 [큰 보드 계획하기](planning.md)를 참고하세요.

## 배치 후보와 색상 지도

`run_placer`에 `variants`(2~8)를 주면 보드 전체, 또는 `cluster` 범위의 그룹 하나에 대해 그만큼의 배치 후보를 만듭니다. 아무것도 적용되지
않습니다. `get_assembly`의 `kind: variants`로 읽습니다. 먼저 순위 표가 나오고, 이어서 후보별 이동이 페이지로 나옵니다. 비교하고 고르는 것은 창에서
사람입니다([배치 후보](variants.md) 참고). 에이전트는 고르지 않으며, 후보의 이동을 `apply_actions`로 보내지도 않습니다. 후보를 실행하고, 목록을 보고, 보여 주고,
사람을 창으로 안내할 수 있습니다. 고르는 것은 창에서 사람뿐입니다. 배선 미리 보기는 복사본에서 돌고 적용되지 않습니다.

색상 지도 **어디에 놓을 수 있나요?**는 창의 기능으로, 부품 하나에 대해 데몬에 묻는 읽기 전용 질문입니다. 아무것도 움직이지 않습니다. 에이전트는 같은 질문을 `get_placement_map`(배치기 프로필)으로 물을 수
있습니다. [그룹을 손으로 배치하기](hand.md#where-can-it-go)를 보세요.

## 프롬프트와 스킬

`get_flow`는 보드가 회로도에서 배치 완료까지 중 어느 단계에 있는지, 다음 단계를 어떻게 진행할지 알려 줍니다.
`run_placer`는 열린 보드에서 플레이서를 돌리고, 그 결과를 한 번에 되돌릴 수 있는 변경 하나로 적용합니다. [회로도에서 배치까지](flow.md)를 참고하세요.

작업은 백그라운드에서 실행됩니다. `get_job`은 `wait_s`(0~60)를 받습니다. 작업의 상태나 단계가 바뀌거나 시간이 다 될 때까지 호출이 대기하며, 실행 중인 플레이서 작업은 `progress`(단계, 사용한 후보 수, 경과 초)를 담고 있어 에이전트가 반복 조회하지 않고 기다릴 수 있습니다. `cancel_job`은 실행 중인 플레이서 작업을 다음 예산 확인 때 멈추며, 아무것도 적용되지 않고 상태는 `cancelled`입니다. `run_placer`는 `time_cap_s`(1~600, 기본 120)를 받습니다. 한도에 이르면 그때까지의 최선 배치를 적용하고 결과에 `time_capped`가 표시됩니다. `mode`를 생략하면 이동 가능한 부품의 절반 넘게 보드 외곽선 밖에 있을 때 scratch, 아니면 improve로 실행하고, 결과에 어느 모드를 왜 골랐는지 적습니다. `get_lint_report`에 `view: "summary"`를 주면 1 kB 미만으로 답합니다(티어와 규칙별 개수, 외곽선 밖 부품, 지적이 가장 많은 부품 열 개). `cursor`는 다른 인자를 받지 않으므로 필터를 바꾸려면 커서 없이 다시 시작하세요.

서버는 네 개의 MCP 프롬프트도 제공합니다. 프롬프트는 에이전트가 어떤 도구를 어떤 순서로 호출할지 알려 주는 텍스트 템플릿일
뿐, 스스로 아무것도 실행하지 않습니다. Claude Code에서는 서버의 슬래시 명령으로 나타납니다.

| 프롬프트 | 하는 일 |
| --- | --- |
| `zero_to_placing` | 오케스트레이터: 보드의 현재 단계부터 시작해 이후 단계를 차례로 진행하고, 사람의 결정이 필요한 지점에서 멈춥니다. [회로도에서 배치까지](flow.md) 참고. |
| `plan_board` | 플래너: 부품과 데이터시트를 읽고, 인용이 붙은 설계 의도를 제안해 사람이 승인하게 합니다. [플래너 에이전트](planner.md) 참고. |
| `assemble_board` | 실행자: 큰 보드의 조립 계획을 클러스터 하나씩 진행하며, 계획은 분할, 병합, 건너뛰기로만 바꿉니다. [단계별 조립](assembly.md) 참고. |
| `place_board` | 플레이서: 린트 리포트를 작고 되돌릴 수 있는 단계로 고쳐 나갑니다. 승인된 설계 의도가 필요합니다. [플레이서 에이전트](placer-agent.md) 참고. |

네 프롬프트 모두 `session_id`, `board_path`, `focus` 인수를 받으며, 이 인수는 모두 선택 사항입니다. `zero_to_placing`은
다른 곳에서 만든 계획을 제안 항목으로 병합하는 데 쓰는 `plan_path`도 받습니다.

같은 작업 방식을 Claude Code에 스킬로 알려 주려면, 저장소의 스킬을 스킬 폴더로 복사하세요.

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```

스킬은 패키지와 함께 설치되지 않습니다. `copperlint install-skills`를 한 번 실행하고(copperlint 환경에서는
`uv run copperlint install-skills`), 패키지를 업데이트한 뒤에는 `--force`를 붙여 다시 실행해 새 버전으로 갱신하세요. Claude Code는
세션을 시작할 때 스킬 폴더를 읽으므로, 설치한 뒤에는 새 세션을 여세요. 그러면 `copperlint-flow`, `copperlint-planner`,
`copperlint-placer`가 스킬 목록에 나타납니다. 스킬은 MCP 서버를 호출하므로 서버도 함께 등록해야 합니다(위 참고).
