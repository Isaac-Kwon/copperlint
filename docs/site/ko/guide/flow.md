---
translates: ca899dc4bb08
---

# 회로도에서 배치까지

회로도는 끝났고 이제 배치된 보드가 필요하다면, copperlint가 열한 단계에 걸쳐 안내합니다. 회로도의 부품을 가져오는
단계부터 KiCad DRC를 통과하는 배치까지 이어지며, 지금 어느 단계가 다음인지, 그 단계를 KiCad에서, copperlint 창에서,
명령줄에서, 또는 코딩 에이전트로 어떻게 하는지를 그때그때 보여 줍니다. 사용자가 해야 하는 단계에는 모두 copperlint 창에
버튼이 있으므로 터미널은 필요 없습니다. 명령은 터미널을 선호하는 분을 위해 남겨 두었습니다.

어느 단계에서든 시작할 수 있습니다. 각 단계의 상태는 무엇을 실행했는지 기록한 것이 아니라 지금 있는 파일과 결과(보드,
[설계 의도 파일](intent.md), 문서 저장소, 마지막 린트와 DRC)에서 읽어 냅니다. 다른 플래너가 만든 계획, 손으로 배치한 부품,
지난주에 그린 외곽선도 여기서 한 작업과 똑같이 인정됩니다.

## 단계

| # | 단계 | 완료 조건 | 누가 하나 |
| --- | --- | --- | --- |
| 1 | 회로도의 부품 | 보드에 부품과 네트가 있음 | 사용자, KiCad에서: Tools > Update PCB from Schematic (F8) |
| 2 | 보드 외곽선 | 닫힌 Edge.Cuts 외곽선이 있음 | 사용자, KiCad에서 |
| 3 | 팹 프로파일 (선택) | 설계 의도 파일에 `project.fab_profile`이 있음 | 사용자: 창의 *Choose a fab profile* |
| 4 | 데이터시트 (선택) | IC 부품 그룹마다 저장된 데이터시트가 있음 | 사용자: 창의 *Add datasheets* |
| 5 | 계획 | 설계 의도 파일에 항목이 있음 | [플래너 에이전트](planner.md), 또는 다른 곳에서 만든 계획 |
| 6 | 계획 승인 | 제안 상태 항목이 남지 않았고 파일에 오류가 없음 | **사용자만 가능**: 창의 *Review and approve the plan* |
| 7 | 단계별 조립 (큰 보드) | 조립 계획의 모든 클러스터를 배치했거나 건너뜀 (이동 가능한 부품 80개 미만이면 선택) | [LLM 플래너](planning.md)가 만든 계획으로 코딩 에이전트 또는 채팅이 수행 |
| 8 | 첫 배치 | 이동 가능한 부품이 모두 보드 위에, 엣지 커넥터는 모두 보드 가장자리에 있음 | [플레이서](placer.md) |
| 9 | HARD 위반 해소 | 린트 리포트에 HARD 위반이 없음 | 플레이서, [플레이서 에이전트](placer-agent.md), 또는 사용자 |
| 10 | 엣지 커넥터 | 외곽선이 엣지 커넥터 탭마다 그 둘레를 감쌈 | 사용자, KiCad에서 (오프라인: 배치된 사본) |
| 11 | DRC 검사 | 현재 배치로 KiCad DRC를 통과함 | copperlint가 `kicad-cli`를 실행 |

상태는 *완료*, *할 일*, *선택*(해 두면 좋지만 이 단계를 기다리는 단계는 없음), *대기*(필요한 앞 단계가 끝나지 않음, 어느 단계인지
알려 줌), *건너뜀* 가운데 하나입니다. **현재** 단계는 상태가 *할 일* 또는 *대기*인 첫 단계입니다. 남은 단계가 없으면 보드는 배치와
검사가 끝난 것이고, 다음은 KiCad에서 배선입니다.

회로도에서 업데이트한 직후 새 부품은 보드 밖 아무 데나 놓여 있어도 됩니다. 첫 배치 단계에서 보드 위로 옮깁니다. 풋프린트에
자체 Edge.Cuts 탭이 있는 엣지 커넥터(PCIe나 M.2 카드 엣지)는 탭이 바깥을 향하게 보드 가장자리에 놓입니다.

## 큰 보드: 단계별로 조립하기

이동 가능한 부품이 80개 이상인 보드(휴리스틱 기준값이며, 조립 계획의 `params.assemble_min_parts`로 정함)는 플레이서를 한 번 돌려서는 제대로 되지 않고, 작은 로컬 모델은 손댈 곳을 찾지 못합니다. *조립* 단계는 이런 보드를 여러 클러스터로 나누어 단계적으로 배치합니다. 승인과 첫 배치 사이에 있으며, 작은 보드에서는 *선택*입니다("Small board: place it directly").

1. **계획.** LLM 플래너(MCP로 연결한 Claude Code, 또는 *Planner* 역할의 AI 채팅)가 프로젝트 문서와 넷리스트 그래프를 읽고,
   부품을 기능별로 묶고, 각 그룹에 배치 영역을 할당하고, `propose_assembly`로 설계 의도 파일 옆의 `copperlint/assembly.yaml`에 계획을 저장합니다.
   그러면 copperlint가 작은 주변 부품(디커플링 커패시터, 레귤레이터 주변 소자)을 플래너가 만든 그룹에 추가합니다.
   [큰 보드 계획하기](planning.md)가 이 단계를 차근차근 설명합니다. 플래너가 없으면 자동 제안 기능(`start: proposal` 또는 창의
   Assembly 탭에 있는 *Make a plan from the proposal*)으로 초안을 만듭니다. 계획은 설계 의도가 아니므로 승인이 필요 없고, 계획을
   저장해도 보드 파일은 건드리지 않습니다.
2. **검토(선택).** 계획을 읽고 창에서 검토됨으로 표시할 수 있습니다. 검토 없이 진행하라고 에이전트에게 말하면 에이전트가 자기 이름으로 검토를 *건너뜀*으로 기록합니다. *검토됨*은 사용자만 지정합니다. 검토나 건너뛰기 여부와 관계없이 실행은 기다리지 않고 진행됩니다.
3. **실행.** 프롬프트 `assemble_board`(Claude Code에서는 `/mcp__copperlint__assemble_board`)가 계획을 클러스터(부품 그룹) 하나씩 진행합니다. `get_assembly`가 현재 단계를 작은 카드로 보여 주고, `assembly_step`으로 응답합니다(수락, 후보 선택, 재시도, 분할, 다른 클러스터와 병합, 건너뛰기. `auto`는 기본 정책을 실행). 채팅의 *Assembler* 역할과 창의 Assembly 탭도 같은 단계를 실행합니다. 적용된 각 단계는 KiCad에서 한 번에 실행 취소할 수 있는 단위로 기록되며, 다른 단계와 마찬가지로 HARD 위반 개수로 검사합니다. 클러스터는 보드 외곽선 옆에서 먼저 구성한 뒤 보드 위에 배치합니다.

모든 클러스터를 배치했거나 건너뛰었으면 이 단계는 끝난 것이고, 첫 배치는 보통 할 일이 없습니다. 선택 단계와 마찬가지로 이 단계도 건너뛸 수 있습니다. [단계별 조립](assembly.md) 페이지에서 계획, MCP 도구, 명령줄의 `copperlint assemble`을 설명합니다.

## 어디서 보나

**copperlint 창에서.** **Flow** 탭이 단계와 상태를 보여 주고, 현재 단계는 펼쳐져 있습니다. 헤더 아래 줄에는 어느 탭에서든
다음 단계가 표시됩니다. 창에서 할 수 있는 단계는 버튼으로 실행합니다. 팹 프로파일 선택, 데이터시트 추가, 계획
가져오기, 계획 검토와 승인, 플레이서 실행, DRC 실행이 그렇습니다. KiCad나 코딩 에이전트에서 하는 단계는 글로 설명하고(프롬프트에는
복사 버튼이 있습니다), 터미널 명령은 *Other ways* 아래에 접어 둡니다. 목록 위에 이름을 한 번 입력하세요. 단계를 건너뛰거나
승인할 때마다 그 이름이 기록됩니다.

**명령줄에서.**

```bash
copperlint flow BOARD.kicad_pcb            # 보드가 어디까지 왔는지, 다음 단계를 어떻게 하는지
copperlint flow BOARD.kicad_pcb --drc      # 마지막 단계를 위해 KiCad DRC도 실행
copperlint flow BOARD.kicad_pcb --json     # 같은 내용을 JSON으로 (스키마 copperlint/flow@0)
```

```text
  [done]  1. Parts from the schematic
              41 parts, 27 nets.
  [done]  2. Board outline
              The board has a closed Edge.Cuts outline.
  [opt ]  3. Fab profile
              No fab profile: the rule defaults are used for clearances.
  ...
> [todo]  5. Plan (design intent)
              No design intent yet: the placer would follow the rule defaults only.
  [wait]  6. Approve the plan
              Nothing to approve yet.
  ...
Next: Plan (design intent)
  - Plan with a coding agent:
      In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes
      proposed entries only.
  - Import a plan made elsewhere:
      copperlint intent propose-merge --intent copperlint/design_intent.yaml --board BOARD.kicad_pcb
        --from PLAN.yaml --write
  - or skip it: copperlint flow BOARD.kicad_pcb --skip plan --by NAME
```

**코딩 에이전트로.** MCP 도구 `get_flow`는 같은 단계 목록을 (창의 버튼은 빼고) 반환하고, `run_placer`는 플레이서를 실행합니다.
프롬프트 `zero_to_placing`(Claude Code에서는 `/mcp__copperlint__zero_to_placing`)은 보드의 현재 단계부터 에이전트를
단계별로 이끌고, 사용자가 결정할 지점에서 멈춥니다. 설계 의도를 승인하거나 단계를 건너뛰는 일은 하지 않습니다. 스킬
`copperlint-flow`도 같은 절차를 안내합니다. Claude Code를 연결하려면 창의 **Agents** 탭에서 *Connect a coding agent*를 누르세요.
버튼 하나는 Claude Code에 copperlint를 추가하고, 다른 버튼은 스킬을 설치합니다(터미널에서는 `claude mcp add`와
`copperlint install-skills`, [플래너](planner.md) 참고).

## 중간부터 시작하기

**다른 플래너가 만든 계획.** `copperlint/intent@0` 파일을 만들어 내는 도구라면 무엇이든 계획을 만들 수 있습니다. 제안 항목으로
가져온 뒤, 동의하는 항목을 승인합니다. 창에서는 계획 단계의 *Import a plan file*이 YAML 파일을 요청하고, 무엇이 바뀌는지
보여 준 다음 *Bring the plan in*을 누르면 기록합니다. 이어서 *Review and approve the plan*으로 승인합니다. 터미널에서는 다음과 같습니다.

```bash
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml          # 무엇이 바뀌는지 보기
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml --write  # 병합
copperlint intent approve --board BOARD.kicad_pcb --by "이름" groups/BUCK anchors/J1
```

가져오는 과정에서 승인되는 것은 없습니다. 병합은 `status: proposed`인 항목만 받고, 이미 승인된 상태로 들어오거나 기존 승인 항목을
바꾸려는 항목은 이유와 함께 거부합니다. `zero_to_placing` 프롬프트는 계획 파일 경로를 `plan_path`로 받아 계획 단계에서
병합합니다.

**손으로 배치한 보드.** 이동 가능한 부품이 모두 보드 위에 있으면 첫 배치는 완료이고, 흐름은 HARD 위반 해소 단계로
넘어갑니다.

**단계를 건너뛰고 진행하기.** 팹 프로파일, 데이터시트, 계획, 승인, 조립, 엣지 커넥터, DRC 검사는 건너뛸 수 있고, 부품, 외곽선,
배치, HARD 위반은 건너뛸 수 없습니다. 건너뛰기는 사람만 할 수 있으며 누가 언제 건너뛰었는지 기록합니다. 창에서는 *Skip this stage*를 누르고, 터미널에서는 다음과 같이 합니다.

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "이름" --note "이 보드는 룰 기본값으로 충분"
copperlint flow BOARD.kicad_pcb --unskip plan
```

건너뛴 단계는 보드와 같은 폴더의 `copperlint/flow.yaml`(스키마 `copperlint/flow-state@0`)에 기록됩니다. 에이전트 세션은 이
파일에 기록할 수 없습니다. 이미 완료된 단계는 파일 내용과 상관없이 완료로 남습니다.

<a id="review-and-approve-in-the-window"></a>

## 창에서 검토하고 승인하기

6단계의 *Review and approve the plan*은 제안 상태인 항목을 모두 나열하고, 항목마다 작성자가 밝힌 이유, 인용한 데이터시트
페이지(인용문 포함), 파일 검사에서 나온 결과를 보여 줍니다. 동의하는 항목을 체크하고 *Approve selected*를 누르거나,
*Approve all without errors*를 두 번 누릅니다. 오류가 있는 항목은 고치기 전에는 승인할 수 없고, 동의하지 않는 항목은 제안
상태로 두면 아무 영향이 없습니다. 승인할 때마다 사용자 이름이 기록되며, `copperlint intent approve`와 똑같이 설계 의도 파일
옆의 승인 기록(`design_intent.approvals.jsonl`)에 추가됩니다.

승인, 팹 프로파일 선택, 계획 가져오기, 데이터시트 추가는 창 로그인에서만 허용되며, 데몬의 bearer 토큰으로는 허용되지
않습니다. 따라서 MCP 클라이언트나 토큰을 사용하는 코딩 에이전트의 요청은 거부되고, 토큰으로 창 로그인을 얻을 수도
없습니다. 창은 데몬이 직접 엽니다. 다만 같은 사용자 계정으로 실행되는 프로그램은 여전히 브라우저나 데몬에 개입할 수
있으므로 완전히 막지는 못합니다. 모든 로그인은 창의 **Logins** 목록과 데몬 로그에 나타납니다([데몬과 MCP](daemon-mcp.md)의
'보안' 섹션 참고).

*Add datasheets*는 주요 부품을 데이터시트가 저장된 것과 없는 것으로 나누어 보여 줍니다. 브라우저에서 PDF를 내려받은 뒤 부품 옆의
*Add its PDF*를 눌러 파일을 고르면 부품 번호가 자동으로 채워집니다. copperlint가 직접 파일을 내려받지는 않습니다.

## 창이나 에이전트에서 플레이서 실행하기

**Run the placer**(Flow 탭, 에이전트는 `run_placer`)는 KiCad에 열려 있는 보드에 바로 동작하고, 결과를 한 번의
변경으로 적용합니다. KiCad 커밋 하나이므로 Ctrl+Z 한 번으로 되돌릴 수 있습니다. *scratch* 모드는 이동 가능한 부품을 모두 새로
배치하고(첫 배치), *improve* 모드는 현재 배치를 유지하면서 배치 비용(cost)을 낮춥니다.

- 잠긴 부품, 홀드(held)된 부품(이 세션에서 사용자가 옮긴 부품), 배선 동박이 연결된 부품은 제자리에 둡니다. 그래서 배선이 끝난 보드는
  옮길 것이 거의 없으며, 작업 결과에 제자리에 둔 부품 수와 이유(`frozen`)가 나옵니다.
- 회로도에서 업데이트한 직후처럼 보드 옆에 내려놓은 부품은 홀드된 것이 아니라 잠시 놓아 둔 것으로 봅니다. 플레이서가
  이 부품을 배치하고, 그 뒤로는 에이전트도 옮길 수 있습니다.
- 이 변경도 다른 변경과 똑같이 검사됩니다. HARD 위반 건수가 늘어나면 롤백됩니다.
- 플레이서가 실행되는 동안 보드가 바뀌면 아무것도 적용하지 않고 작업 결과에 그 사실을 표시합니다. 다시 실행하면 됩니다.

명령줄에서는 대신 `copperlint place BOARD -o COPY --mode scratch`가 배치된 사본 파일을 만듭니다. [플레이서](placer.md)를
참고하세요.

## 엣지 커넥터

카드 엣지 커넥터의 탭은 외곽선 밖으로 기판 영역을 넓히므로, KiCad에서는 탭 양 끝 사이의 보드 가장자리를 잘라 내야 합니다.
커넥터가 가장자리에 놓이면 엣지 커넥터 단계가 탭 양 끝의 위치를 보드 좌표로 알려 줍니다. KiCad에서 해당 위치의 Edge.Cuts 선을
나누고 그 사이 구간을 지우면 됩니다. 오프라인에서는 `copperlint place ... --split-edge-tabs`가 배치된 사본에서 이 작업을 합니다.
