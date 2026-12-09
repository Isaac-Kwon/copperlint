---
translates: abcc98014912
---

# 데몬과 코딩 에이전트용 MCP

데몬은 사용자당 프로세스 하나입니다. 보드 세션(라이브, 오프라인, 리포트 전용)을 보관하고, 파일을 감시하고, 작업(DRC,
사람 체크포인트)을 실행하며, 대시보드와 MCP 서버를 함께 제공합니다.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## 보안

데몬은 루프백 인터페이스에만 바인딩됩니다. 요청에는 세션별 bearer 토큰(또는 일회용 시작 코드로 받은 로그인 쿠키)이
필요하고, Host와 Origin 헤더를 검증합니다. 보드 데이터는 어디로도 전송되지 않습니다. 허용되는 외부 통신은 사용자가
직접 설정한 LLM 엔드포인트로 가는 것뿐입니다.

사람이 하는 작업(의도 승인, 어셈블리 단계 답변, 채팅의 실행 버튼)은 창 로그인으로만 허용되고 bearer 토큰으로는
허용되지 않습니다. 이것으로 MCP 클라이언트와 채팅 모델은 막을 수 있지만, 같은 사용자 계정으로 실행되는 프로그램까지
막을 수는 없습니다. 데몬 실행 폴더의 토큰 파일은 같은 사용자의 모든 프로그램이 읽을 수 있고 토큰으로 시작 코드를 요청할
수 있으므로, 해당 프로그램은 자체 창 로그인을 만들 수 있습니다. 데몬 로그는 발급된 시작 코드와 창 로그인을 모두 짧은
로그인 ID와 함께 기록하며(코드, 토큰, 쿠키, CSRF 값은 기록하지 않음), 계획의 단계 이력은 사람 명의로 제출된 모든 답변에
그 로그인 ID를 남깁니다. 따라서 직접 시작하지 않은 로그인이 있었다면 기록에 드러납니다.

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

서버는 27개의 도구를 제공합니다.

| 그룹 | 도구 |
| --- | --- |
| 세션 | `list_sessions`, `open_session`, `get_board_summary` |
| 읽기 | `get_lint_report` (`violation`: 위반 하나 자세히 보기), `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| 변경 | `apply_actions` (`dry_run`: 미리보기만), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| 흐름과 작업 | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| 계획 | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

인자 하나만 다르던 도구들은 그 인자를 받는 도구 하나로 합쳤습니다. 예전 이름
(`get_violation`, `preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`)은 목록에 나오지 않지만,
예전 인자로 그대로 호출할 수 있으므로 저장해 둔 프롬프트와 스크립트는 계속 동작합니다.

에이전트는 리포트가 측정하는 것만 최적화합니다. `apply_actions`에 `dry_run: true`를 주면 아무것도 바꾸지 않고 적용
전후 점수만 보여 주는 드라이런이 됩니다. 이 인자가 없으면 `apply_actions`는 한 단계(KiCad에서는 실행 취소(undo) 항목 하나)를 적용하며, 별도
지시가 없으면 HARD 개수를 늘리는 집합은 거부합니다. `transaction`의 `commit`은 HARD 개수가 늘었으면 트랜잭션 전체를
롤백합니다. 잠겼거나 보류(hold)된 풋프린트는 절대 이동하지
않으며, 오프라인 세션은 `export_copy`를 통해 새 폴더에만 저장합니다.

계획 도구는 [플래너 에이전트](planner.md)가 사용합니다. `get_planner_context`는 부품, 데이터시트, 아직 답이 없는 질문을
반환하고, `propose_intent`는 인용이 붙은 항목을 `status: proposed`로 기록합니다. 사람이 승인하기 전까지는 어떤 린트 결과도
바꾸지 않습니다.

## 프롬프트와 스킬

`get_flow`는 보드가 회로도에서 배치 완료까지 중 어느 단계에 있는지, 다음 단계를 어떻게 진행할지 알려 줍니다.
`run_placer`는 열린 보드에서 플레이서를 돌리고, 그 결과를 한 번에 되돌릴 수 있는 변경 하나로 적용합니다. [회로도에서 배치까지](flow.md)를 참고하세요.

작업은 백그라운드에서 실행됩니다. `get_job`은 `wait_s`(0~60)를 받습니다. 작업의 상태나 단계가 바뀌거나 시간이 다 될 때까지 호출이 대기하며, 실행 중인 플레이서 작업은 `progress`(단계, 사용한 후보 수, 경과 초)를 담고 있어 에이전트가 반복 조회하지 않고 기다릴 수 있습니다. `cancel_job`은 실행 중인 플레이서 작업을 다음 예산 확인 때 멈추며, 아무것도 적용되지 않고 상태는 `cancelled`입니다. `run_placer`는 `time_cap_s`(1~600, 기본 120)를 받습니다. 한도에 이르면 그때까지의 최선 배치를 적용하고 결과에 `time_capped`가 표시됩니다. `mode`를 생략하면 이동 가능한 부품의 절반 넘게 보드 외곽선 밖에 있을 때 scratch, 아니면 improve로 실행하고, 결과에 어느 모드를 왜 골랐는지 적습니다. `get_lint_report`에 `view: "summary"`를 주면 1 kB 미만으로 답합니다(티어와 규칙별 개수, 외곽선 밖 부품, 지적이 가장 많은 부품 열 개). `cursor`는 다른 인자를 받지 않으므로 필터를 바꾸려면 커서 없이 다시 시작하세요.

서버는 세 개의 MCP 프롬프트도 제공합니다. 프롬프트는 에이전트가 어떤 도구를 어떤 순서로 호출할지 알려 주는 텍스트 템플릿일
뿐, 스스로 아무것도 실행하지 않습니다. Claude Code에서는 서버의 슬래시 명령으로 나타납니다.

| 프롬프트 | 하는 일 |
| --- | --- |
| `zero_to_placing` | 오케스트레이터: 보드의 현재 단계부터 시작해 이후 단계를 차례로 진행하고, 사람의 결정이 필요한 지점에서 멈춥니다. [회로도에서 배치까지](flow.md) 참고. |
| `plan_board` | 플래너: 부품과 데이터시트를 읽고, 인용이 붙은 설계 의도를 제안해 사람이 승인하게 합니다. [플래너 에이전트](planner.md) 참고. |
| `place_board` | 플레이서: 린트 리포트를 작고 되돌릴 수 있는 단계로 고쳐 나갑니다. 승인된 설계 의도가 필요합니다. [플레이서 에이전트](placer-agent.md) 참고. |

세 프롬프트 모두 `session_id`, `board_path`, `focus` 인수를 받으며, 이 인수는 모두 선택 사항입니다. `zero_to_placing`은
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
