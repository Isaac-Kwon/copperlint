---
translates: 8521f8155252
---

# 회로도에서 배치까지

회로도는 끝났고 이제 배치된 보드가 필요하다면, copperlint가 열 단계에 걸쳐 안내합니다. 회로도의 부품을 가져오는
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
| 7 | 첫 배치 | 이동 가능한 부품이 모두 보드 위에, 엣지 커넥터는 모두 보드 가장자리에 있음 | [플레이서](placer.md) |
| 8 | HARD 위반 해소 | 린트 리포트에 HARD 위반이 없음 | 플레이서, [플레이서 에이전트](placer-agent.md), 또는 사용자 |
| 9 | 엣지 커넥터 | 외곽선이 엣지 커넥터 탭마다 그 둘레를 감쌈 | 사용자, KiCad에서 (오프라인: 배치된 사본) |
| 10 | DRC 검사 | 현재 배치로 KiCad DRC를 통과함 | copperlint가 `kicad-cli`를 실행 |

상태는 *완료*, *할 일*, *선택*(해 두면 좋지만 이 단계를 기다리는 단계는 없음), *대기*(필요한 앞 단계가 끝나지 않음, 어느 단계인지
알려 줌), *건너뜀* 가운데 하나입니다. **현재** 단계는 상태가 *할 일* 또는 *대기*인 첫 단계입니다. 남은 단계가 없으면 보드는 배치와
검사가 끝난 것이고, 다음은 KiCad에서 배선입니다.

회로도에서 업데이트한 직후 새 부품은 보드 밖 아무 데나 놓여 있어도 됩니다. 첫 배치 단계에서 보드 위로 옮깁니다. 풋프린트에
자체 Edge.Cuts 탭이 있는 엣지 커넥터(PCIe나 M.2 카드 엣지)는 탭이 바깥을 향하게 보드 가장자리에 놓입니다.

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

**단계를 건너뛰고 진행하기.** 팹 프로파일, 데이터시트, 계획, 승인, 엣지 커넥터, DRC 검사는 건너뛸 수 있고, 부품, 외곽선,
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

승인, 팹 프로파일 선택, 계획 가져오기, 데이터시트 추가는 창 자체의 로그인에서만 허용됩니다. 토큰으로 데몬에 접근하는 코딩
에이전트는 거부됩니다.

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
