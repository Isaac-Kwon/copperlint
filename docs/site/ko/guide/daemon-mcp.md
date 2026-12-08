---
translates: 31d5d0b97b11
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

서버는 21개의 도구를 제공합니다.

| 그룹 | 도구 |
| --- | --- |
| 세션 | `list_sessions`, `open_session`, `get_board_summary` |
| 읽기 | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| 변경 | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| 작업 | `run_drc`, `get_job`, `request_human_checkpoint` |

에이전트는 리포트가 측정하는 것만 최적화합니다. `preview_actions`는 적용 전후 점수를 보여주는 드라이런입니다.
`apply_actions`는 한 단계(KiCad에서는 실행 취소(undo) 항목 하나)를 적용하며, 별도 지시가 없으면 HARD 개수를 늘리는 집합은
거부합니다. `commit`은 HARD 개수가 늘었으면 트랜잭션 전체를 롤백합니다. 잠겼거나 보류(hold)된 풋프린트는 절대 이동하지
않으며, 오프라인 세션은 `export_copy`를 통해 새 폴더에만 저장합니다.
