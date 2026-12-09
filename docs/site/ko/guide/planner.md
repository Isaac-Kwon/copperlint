---
translates: 223fd30cf867
---

# 플래너 에이전트

copperlint는 레이아웃 작업을 *계획*과 *배치*로 나눕니다([copperlint를 만든 이유](../philosophy.md) 참고). 플래너는 보드에
무엇이 필요한지 결정하는 에이전트입니다. 회로도 정보와 데이터시트를 읽고, 사람이 승인할 [설계 의도](intent.md)를 작성합니다.
부품을 옮기는 플레이서는 그 뒤에 나오며, 사용자가 승인한 내용을 기준으로 일합니다.

## 플래너가 하는 일

1. 보드를 엽니다(오프라인이며, 사용자의 파일을 절대 수정하지 않습니다). 그리고 부품, 저장된 데이터시트, 제안기(proposer)가 만든
   초안, 판정하지 못한 룰을 읽습니다.
2. 핵심 부품을 고릅니다. 컨버터, 레퍼런스, 레귤레이터, 클록, 커넥터, 민감한 아날로그 부품입니다.
3. 각 부품의 데이터시트를 추가해 달라고 요청한 뒤, 레이아웃 관련 페이지를 읽습니다.
4. 가이드를 항목으로 옮깁니다. 그룹, 앵커, 부품별 한계와 제약, 그리고 혼합 신호 섹션(`data_converters`, `references`,
   `ground_domains`, `clocks`, `regulators` 등)입니다. 모든 한계에는 인용이 붙습니다. 문서, 페이지, 그리고 거기서 그대로
   복사한 문장입니다. copperlint는 그 문장이 해당 페이지에 있고 그 수치를 담고 있는지 확인하며, 그렇지 않으면 항목을 거부합니다.
5. 항목을 `status: proposed`로 기록하고, 무엇을 먼저 승인해야 하는지와 그 이유를 알려 줍니다.

플래너는 승인하지 않고, 승인된 항목을 고치지 않으며, 부품을 옮기지 않고, 문서를 내려받지도 않습니다. 데이터시트에 없는
값은 사용자에게 던지는 질문으로 남기거나, 구조적 선택일 뿐인 경우 `(heuristic)`으로 표시합니다. 그 전까지는 룰의 기본값이 그대로
적용됩니다.

이동 가능한 부품이 80개 이상인 큰 보드에서는 플래너가 조립 계획도 작성합니다. 어떤 부품을 함께 묶을지, 어떤 순서로 배치할지,
보드의 어느 위치에 배치할지를 정합니다. [큰 보드 계획하기](planning.md)를 참고하세요.

## 스킬 설치

저장소에는 Claude Code용 스킬이 들어 있습니다(다른 에이전트도 같은 파일을 읽을 수 있습니다). 가장 쉬운 방법은 copperlint 창의 **Agents** 탭에서 *Connect a coding agent*를 누른 뒤 *Install the skills*와
*Add copperlint to Claude Code*를 누르는 것입니다. 터미널에서는 스킬 폴더에 설치하세요.

```bash
copperlint install-skills            # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir
copperlint install-skills --dest DIR --force   # --force overwrites the files of a skill that exists
```

이미 있는 스킬은 `--force`를 지정하지 않으면 건너뜁니다. 스킬 이름은 `copperlint-planner`이며, "plan this board", "propose design
intent", "read the datasheet for layout limits" 같은 요청에 반응합니다.

## Claude Code 연결

창의 Agents 탭에서 버튼 하나로 할 수 있습니다(위 참고). 터미널에서는 다음과 같이 합니다.

```bash
claude mcp add copperlint -- copperlint mcp-stdio
```

다른 클라이언트용 설정은 `copperlint mcp-config`로 출력합니다. 서버는 플래너 도구(`get_planner_context`, `propose_intent`)와
`plan_board` 프롬프트를 제공하며, 이 프롬프트는 `session_id`, `board_path`, `focus` 인수를 받습니다.
Claude Code에서는 `plan_board`가 서버의 슬래시 명령어로 표시됩니다. [데몬과 MCP](daemon-mcp.md)를 참고하세요.

## 첫 프롬프트

KiCad가 닫혀 있든 열려 있든, 프로젝트 폴더에서 다음과 같이 요청합니다.

```text
Plan this board with copperlint: board.kicad_pcb. Start with the ADC and its reference.
List the critical parts and which datasheets you need; I will add them.
```

또는 프롬프트 `/mcp__copperlint__plan_board`에 `board_path`와 `focus`를 주어도 됩니다. 요청이 있을 때마다 데이터시트를 추가합니다. 창의 Flow 탭에서 *Add datasheets*를 누르고, 부품 옆의 *Add its PDF*를 눌러 내려받은
파일을 고르면 됩니다. 터미널에서는 다음과 같이 합니다.

```bash
copperlint documents add ads1115.pdf --mpn ADS1115
```

## 좋은 제안의 모습

- 항목은 적고, 각각에 이유가 있습니다. 인용된 한계가 룰 기본값과 다르다면 그 까닭이 적혀 있습니다.
- 모든 한계와 제약에 `citations`가 있어, 페이지와 문장을 직접 열어 읽을 수 있습니다.
- 역할(컨버터 핀, 레퍼런스, 그라운드 도메인, 클록)은 넷 이름만이 아니라 데이터시트의 핀 표를 따릅니다.
- 추측은 `(heuristic)`으로 표시하고, 없는 수치는 지어내지 않고 필요한 입력으로 나열합니다.
- 마지막 메시지에 무엇을 먼저 승인할지, 무엇이 불확실한지, 무엇이 빠져 있는지가 담깁니다.

## 검토와 승인

제안은 파일이며, 기본 경로는 보드 파일과 같은 폴더의 `copperlint/design_intent.yaml`입니다. `proposed` 항목은 린트 결과를 바꾸지 않습니다. 창의 Flow 탭의 *Review and approve the plan*에서는 제안 항목마다 이유,
인용한 페이지, 검사 결과를 보여 줍니다. 동의하는 항목을 체크한 뒤 *Approve selected*를 누르면 됩니다. 터미널에서는 다음과 같이 합니다.

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint documents cited --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board board.kicad_pcb \
    --by "Your Name" limits/U1_REF_DECAP groups/BUCK
```

`documents cited`는 어떤 항목이 어떤 페이지를 인용하는지 보여 주므로, 페이지를 열어 인용문을 직접 읽어 볼 수 있습니다. 동의하는
항목만 승인하고, 나머지는 파일에서 고치거나 지웁니다. 항목이 승인되면 플레이서(`place_board` 프롬프트, MCP 루프 또는
`copperlint place`)를 실행하면, 리포트가 승인된 항목을 기준으로 보드를 판정합니다.

실제 도구 출력이 담긴 전체 세션은 저장소의 `examples/planner/`에 있습니다.
