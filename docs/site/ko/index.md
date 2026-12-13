---
translates: dda3d5719095
---

# copperlint

copperlint는 PCB 엔지니어가 머릿속에 갖고 있던 배치 규칙을 기계가 실행할 수 있는 검사로 바꿉니다.
KiCad 보드를 린트하고, 모든 지적 사항을 측정값과 그 한계값(limit)과 함께 리포트하며, 그 주변 도구도 제공합니다.
결정론적(deterministic) 플레이서, 라이브 오버레이가 있는 KiCad 브리지, 그리고 코딩 에이전트가 같은 룰 아래에서
리포트를 읽고 변경을 제안할 수 있게 하는 MCP 서버입니다.

## KiCad와의 연동 구조

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

- **린트**는 `.kicad_pcb` 파일을 읽기만 하고 절대 수정하지 않습니다. 리포트는 결정론적입니다. 같은 입력이면 리포트 본문이
  바이트 단위로 동일합니다.
- **룰**은 HARD(반드시 고쳐야 하는 결함) 또는 SOFT(줄여야 하는 비용)이고, 여기에 사람의 판단이 필요한 MANUAL 항목이
  더해집니다. MANUAL 항목은 모든 리포트에 확인됨(attested) 또는 미확인(unattested)으로 표시됩니다.
  [룰 레퍼런스](rules/index.md)를 참고하세요.
- **설계 의도(Design intent)**는 엔지니어(또는 제안을 하는 에이전트)가 보드의 목적을 기록하는 YAML 파일입니다.
  그룹, 앵커, 한계값, 제약 조건 등을 담습니다. 사람이 승인한 항목만 사용됩니다.
  [설계 의도](guide/intent.md)를 참고하세요.
- 열려 있는 보드에 대한 **라이브 변경**은 KiCad IPC API의 커밋으로 이뤄지므로 한 단계가 실행 취소(undo) 항목 하나가 됩니다.
  오프라인 출력은 항상 별도의 사본 파일로 저장됩니다. KiCad에서 또는 설계 의도(intent)로 잠긴 풋프린트는 절대 이동하지 않습니다.
- **모든 처리는 내 컴퓨터 안에서만 이뤄집니다.** 데몬과 대시보드는 루프백 인터페이스에만 바인딩되고 세션별 토큰이 필요합니다.

## 설치

copperlint에는 Python 3.11 이상이 필요하고 [uv](https://docs.astral.sh/uv/)로 관리합니다. 체크아웃한 저장소 디렉터리에서
다음을 실행합니다.

```bash
uv sync
uv run copperlint --help
```

`lint` 명령은 보드 파일만 있으면 됩니다. `lint --drc`는 추가로 `PATH`에 `kicad-cli`가 있어야 합니다.
라이브 브리지를 쓰려면 IPC API를 활성화한 KiCad가 실행 중이어야 합니다(`live` 의존성 그룹, 기본으로 설치됨).

Windows용으로는 설치 파일이 있는 [데스크톱 앱](guide/desktop-app.md)도 제공할 예정이며, 첫 릴리스는 아직 게시되지 않았습니다.

## 빠른 시작

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

점수, 룰별 지적 건수, 상위 지적 사항을 출력합니다. HARD 위반이 없으면 종료 코드 `0`, 있으면 `1`, 사용법 또는 입력
오류면 `2`입니다. `--summary` 없이 실행하면 전체 JSON 리포트가 출력되며, `-o report.json`으로 파일에 저장해
[리포트 뷰어](demo/index.md)에서 열 수 있습니다.

KiCad 안에서 쓰는 방법(실시간 지적 사항, 오버레이, 열어 둔 보드에서 일하는 코딩 에이전트)은 [빠른 시작: KiCad 안에서 copperlint 쓰기](guide/quickstart-kicad.md)를 참고하세요.

다음 단계: [린트와 리포트](guide/lint.md), 그다음 [설계 의도](guide/intent.md).
