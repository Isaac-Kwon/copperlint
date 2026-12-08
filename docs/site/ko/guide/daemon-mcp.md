---
translates: 5e1348041021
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

## MCP

`copperlint mcp-stdio`는 stdio로 MCP로 통신하고 데몬으로 프록시합니다(`--no-start`를 지정하지 않으면 데몬을 시작합니다).
클라이언트용 설정은 다음으로 출력합니다.

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Claude Code에서는 `claude mcp add copperlint -- copperlint mcp-stdio`를 실행합니다.

서버는 25개의 도구를 제공합니다.

| 그룹 | 도구 |
| --- | --- |
| 세션 | `list_sessions`, `open_session`, `get_board_summary` |
| 읽기 | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| 변경 | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| 흐름과 작업 | `get_flow`, `run_placer`, `run_drc`, `get_job`, `request_human_checkpoint` |
| 계획 | `get_planner_context`, `propose_intent` |

에이전트는 리포트가 측정하는 것만 최적화합니다. `preview_actions`는 적용 전후 점수를 보여주는 드라이런입니다.
`apply_actions`는 한 단계(KiCad에서는 실행 취소(undo) 항목 하나)를 적용하며, 별도 지시가 없으면 HARD 개수를 늘리는 집합은
거부합니다. `commit`은 HARD 개수가 늘었으면 트랜잭션 전체를 롤백합니다. 잠겼거나 보류(hold)된 풋프린트는 절대 이동하지
않으며, 오프라인 세션은 `export_copy`를 통해 새 폴더에만 저장합니다.

계획 도구는 [플래너 에이전트](planner.md)가 사용합니다. `get_planner_context`는 부품, 데이터시트, 아직 답이 없는 질문을
반환하고, `propose_intent`는 인용이 붙은 항목을 `status: proposed`로 기록합니다. 사람이 승인하기 전까지는 어떤 린트 결과도
바꾸지 않습니다.

## 프롬프트와 스킬

`get_flow`는 보드가 회로도에서 배치 완료까지 중 어느 단계에 있는지, 다음 단계를 어떻게 진행할지 알려 줍니다.
`run_placer`는 열린 보드에서 플레이서를 돌리고, 그 결과를 한 번에 되돌릴 수 있는 변경 하나로 적용합니다. [회로도에서 배치까지](flow.md)를 참고하세요.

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
