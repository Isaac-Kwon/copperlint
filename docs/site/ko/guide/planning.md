---
translates: 176c981f4903
---

# LLM으로 큰 보드 계획하기

이동 가능한 부품이 80개 이상인 보드는 단계별로 배치합니다. [단계별 조립](assembly.md)은 작은 부품 그룹을 먼저 배치하고, 그
그룹으로 이루어진 블록을 배치한 다음, 나머지를 배치합니다. 어떤 부품이 한 그룹을 이루는지, 그룹을 어떤 순서로 배치할지, 보드의 어느
구역에 들어갈지가
*조립 계획*입니다. 조립 계획은 LLM 플래너가 작성합니다. MCP로 연결한 Claude Code(또는 다른 코딩 에이전트)나, copperlint 창의 AI
채팅에서 *Planner* 역할이 그 일을 합니다. 이 페이지는 플래너가 어떻게 작업하는지 차례로 설명하므로, 무엇을 요청하고 무엇을
확인해야 하는지 알 수 있습니다.

계획은 `copperlint/assembly.yaml` 파일입니다. [설계 의도](intent.md)가 아니므로 승인이 필요 없고, 린트 결과를 바꾸지 않으며, 보드
파일에는 절대 쓰지 않습니다. 조립 실행이 어디를 탐색할지만 알려 줄 뿐입니다. 부품이 IC에서 너무 멀리 떨어져 있는지는 여전히 린트가 판정합니다.

## 시작하기 전에

- **Claude Code.** 연결하고 스킬을 설치합니다([데몬과 MCP](daemon-mcp.md) 참고). `copperlint-planner` 스킬이 아래 절차를 따릅니다.
  [단계별 도구 묶음](daemon-mcp.md#stage-tool-sets)을 켜 두었다면 Claude Code를 `planner` 프로필로 연결하세요.
- **copperlint 창 안의 채팅.** *Planner* 역할을 고릅니다([AI 채팅](ai-chat.md) 참고). 큰 보드의 계획에는 긴 컨텍스트(32k 토큰 이상)가 필요하므로,
  작은 로컬 모델보다 Claude API 같은 호스팅 모델이 더 잘 해냅니다.
- **문서.** 설계 노트, README, 주요 부품의 데이터시트를 프로젝트 폴더에 넣어 두세요(데이터시트는 *Add datasheets*로 추가해도
  됩니다). 플래너가 이 문서를 읽으며, 각 부품이 무엇을 위한 것인지 더 많이 알수록 그룹을 더 잘 나눕니다.

첫 요청은 이 정도로 짧아도 됩니다.

```text
Make the assembly plan for board.kicad_pcb with copperlint. Read the project notes first.
The input BNCs are on the right edge and the USB connector is on the left edge.
```

## 절차

플래너는 부품이 지금 어디에 있는지가 아니라 문서와 넷리스트를 보고 부품을 묶습니다. 부품이 아무렇게나 흩어져 있다면(*Update PCB from
Schematic* 직후처럼) 플래너에게 그렇게 알려 주세요. [부품이 아무 데나 놓여 있을 때](#when-the-parts-sit-anywhere)를 참고하세요.

### 1. 프로젝트 문서 읽기

`get_project_docs`는 보드의 프로젝트 폴더에 있는 문서를 읽습니다. Markdown, 텍스트, reStructuredText, AsciiDoc, HTML, PDF
파일이 대상입니다(PDF 텍스트 추출에는 `pypdf` 패키지가 필요합니다). 인수 없이 호출하면 문서 목록이 나옵니다. `query`는 문서를 검색해
일치하는 섹션을 반환하고, `section`은 섹션 하나를 읽고, `path`는 파일 하나를 읽거나 `docs/*.md` 같은 패턴으로 목록을 거릅니다.
숨김 폴더, 백업 폴더, `private` 폴더 아래의 파일은 목록에 나오지도 읽히지도 않습니다. 파일은 사용자의 컴퓨터에서 읽으며, 도구가
돌려준 내용만 플래너의 모델로 전달됩니다.

검색은 단순한 텍스트 일치이므로, 플래너는 문서가 쓰는 언어로 검색하고(예를 들어 "decoupling"과 "디커플링" 둘 다) 파일 전체가 아니라
찾아낸 섹션을 읽습니다. 에이전트가 회로 설계를 도왔다면 각 부품이 무엇을 위한 것인지 이미 알고 있으므로 그 지식을 써야 합니다.

### 2. 넷리스트 그래프 읽기

`get_netgraph`는 부품 위치를 읽지 않고 넷리스트를 부품 그룹으로 보여 줍니다.

| 보기 | 내용 |
| --- | --- |
| `summary` | 시트 트리, 전원 레일과 팬아웃, 적용 중인 제한값, 보드 크기와 외곽선의 바운딩 박스 `box_mm` |
| `text` | 시트마다 각 마스터 부품(IC 또는 커넥터)과 그 부품의 주변 부품들(레일과 핀별 디커플링 커패시터, 레귤레이터 부품, 크리스털, 풀업, 직렬 부품, 클램프), 그리고 다른 마스터와의 연결. `~medium`과 `~low`는 추정 표시 |
| `clusters` | 강하게 연결된 마스터를 묶은 제안 그룹. 이름을 붙이고 고쳐 나갈 출발점 |
| `blocks` | 플래너가 만든 그룹 사이의 같은 그래프 |
| `check` | 계획 검사(6단계) |

### 3. 기능별로 묶기

플래너는 기능마다 *블록* 하나를 씁니다. 채널, 기준 전압원(레퍼런스)과 드라이버가 딸린 컨버터, 전원부, 보호 회로가 딸린 커넥터가 그 예입니다.
블록 안에는 더 작은 그룹을 둘 수 있습니다. 아래에 그룹이 없는 그룹이 *리프*이며, 보통 IC 하나와 그 주변 부품들입니다. 트리는
얕게 유지하세요. 기능이 더 필요로 하지 않는다면 두세 단계로 충분합니다.

조립 실행은 각 리프를 하나의 덩어리로 구성하고, 리프들을 모아 블록을 구성한 뒤, 최상위 블록을 각각 하나의 고정된 단위로 보드에
배치합니다.
따라서 최상위 블록은 보드에 들어가야 합니다. 너무 넓다면 하위 블록을 최상위로 올리고 `order`(실행이 놓는 순서)에서 서로 가까이
두세요.

플래너가 작은 부품을 모두 이름으로 지정할 필요는 없습니다. 기능의 보조 부품(커패시터, 저항)은 블록 자신의 `members`에 넣어 두면,
*fill*이 알맞은 리프로 옮깁니다(7단계). 모든 부품은 어떤 그룹에 속하거나 이유(장착 구멍, 로고)와 함께 `unassigned_ok`에 적혀
있어야 합니다. 둘 다 아닌 부품은 *unassigned*로 보고되고 가장 나중에 놓입니다.

<a id="4-give-groups-a-region"></a>

### 4. 그룹에 영역 주기

영역은 그룹을 위한 보드의 구역입니다. 모서리, 한쪽 가장자리를 따라 이어지는 구간, 가장자리 전체를 따르는 띠, 또는 임의의 다각형이
될 수 있습니다. 영역은 그 영역을 지정한 그룹과 하위 그룹 전체의 배치 범위를 제한합니다. 실행은 매 단계에서 각 부품의 코트야드를 영역 안에
둡니다. 영역은 보드 외곽선을 감싸는 상자를 기준으로, KiCad 좌표계의 mm 단위로 잽니다(y는 아래로 증가하므로 `top`은 KiCad에서
화면 위쪽에 보이는 가장자리입니다).

| 형식 | 영역 |
| --- | --- |
| `corner: top_left`, `width_mm`, `depth_mm` | 그 모서리의 상자(`top_right`, `bottom_left`, `bottom_right`도 가능) |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | 가장자리의 한쪽 끝에서 시작하는, 가장자리를 따른 상자 |
| `edge_band: {edge: right, depth_mm: 40}` | 가장자리 전체를 따르는 깊이 40 mm의 띠. `from_pct`와 `to_pct`로 가장자리의 일부 구간만으로 제한 |
| `polygon_mm: [[x, y], ...]` | 임의의 다각형 |

플래너는 사용자가 플로어플랜에 대해 말한 것(어느 커넥터가 어느 가장자리에 가는지, 아날로그부가 어디에 있는지)만으로 영역을
정하며, 보드 영역을 스스로 지어내지 않습니다. 그 범위 안에서 아날로그와 디지털을 떨어뜨려 놓고, 컨버터는 둘의 경계에 둡니다.
영역은 담을 내용에 비해 충분히 커야 하며, 그렇지 않으면 계획 검사가 알려 줍니다.

### 5. 반복되는 채널은 한 번만 쓰기

똑같은 채널이 둘 이상인 보드에는 부품이 여러 벌씩 있습니다. 플래너는 첫 채널을 전부 쓰고, 나머지는 *미러*로 선언합니다.
`{id: ch2, mirror: {of: ch1}}`처럼 씁니다. copperlint는 멤버마다 대응하는 부품을 찾습니다. 기본은 같은 계층 시트의 다른
인스턴스에 있는 같은 심볼이고, 그렇지 않으면 레퍼런스 오프셋(`offset: 100`은 `R301`을 `R401`로 바꿈)이나 명시적인 `map`을
씁니다. 대응이 없는 부품은 이름과 함께 오류로 보고되고, `propose_assembly` 리포트가 모든 짝을 나열하므로 직접 확인할 수 있습니다.

### 6. 계획 검사

`get_netgraph`에 `view: check`와 계획을 주면 각 그룹의 크기, 면적(보드 또는 그 영역에서 차지하는 비율), 다른 그룹과 얼마나 강하게
연결되어 있는지(그룹 경계를 가로지르는 네트 가중치)를 보고하고, 문제일 수 있는 부분을 표시합니다.

| 표시 | 뜻 |
| --- | --- |
| `parts>N` | 실행이 한 덩어리로 잘 만들 수 있는 것보다 부품이 많은 리프 |
| `own>N` | 리프 밖에 자기 부품이 너무 많은 블록 |
| `wide` | 보드가 허용하는 것보다 넓은 최상위 블록 |
| `over_region` | 영역 안의 그룹들이 영역이 가진 것보다 많은 면적을 필요로 함 |
| `misplaced` | 자기 그룹보다 다른 그룹과 더 강하게 묶인 부품 |
| `apart` | 해당 IC와 다른 그룹에 배치된 부품 |
| `lone`, `deep` | 부품이 하나뿐인 리프, 필요 이상으로 깊은 트리 |

검사는 관문이 아니라 조언입니다. 문서가 검사에서 지적된 선택을 뒷받침하면 플래너는 그 선택을 유지하고 이유를 남깁니다. 멤버의
`reason`이나 그룹의 `note`에 적은 `ack: C12 reason` 한 줄이 그 예입니다. 그러면 검사에서 이를 확인 완료로 처리합니다.

### 7. 계획 제안

`propose_assembly`에 `start: planner`와 계획을 주면 `copperlint/assembly.yaml`을 한 번의 호출로 씁니다. 플래너는 먼저
`dry_run: true`로 호출합니다. 응답에는 계획의 모든 문제, 미배정 부품, fill이 한 일의 리포트가 한꺼번에 나옵니다. 문제를 고친 뒤에는
`dry_run` 없이 같은 호출을 보냅니다.

*fill*(기본값은 켜짐)은 플래너의 그룹 안에서 작은 리프를 만듭니다. 디커플링 커패시터, 레귤레이터의 입력·출력 부품, 전용 핀에 연결된
부품을 해당 IC와 한 리프로 묶습니다. 그룹 안에서만 동작하며, 플래너가 부품을 넣은 그룹 밖으로는 절대 옮기지 않습니다.
`fill: graph`를 쓰면 넷리스트 그래프가 IC의 주변 부품으로 지목한 부품도, 충분히 확실하고(`~low` 추정이 아니고) 리프에 자리가 있을 때
추가합니다.

### 8. 기다리는 대신 메모 남기기

문서에 아무 말이 없는 부분(어느 가장자리인지, 커넥터의 순서, 빠진 것 같은 부품)에서 플래너는 멈추고 묻지 않습니다. 가장 그럴듯한
선택을 하고 그룹의 `note`에 찾기 쉽게 표시해 적어 둡니다.

| 표시 | 용도 |
| --- | --- |
| `assume: ...` | 스스로 내린 선택과 그 이유 |
| `ask: ...` | 사용자에게 던지는 질문 |
| `change: ...` | 스스로 할 수 없는 변경(예: 회로도에 추가할 부품) |
| `ack: REF reason` | 일부러 유지하는 검사 경고 |

계획 검사는 모든 `assume:`, `ask:`, `change:` 줄을 나열합니다. 실행 전에 읽어 보거나, 답을 해 주고 플래너가 계획을 고치게 하세요.

### 9. 넘기고 실행하기

플래너는 파일, 그룹, 가정과 질문을 요약해 짧게 마무리합니다. 창에서 계획을 검토하는 것은 선택 사항이며 실행은 그것을 기다리지
않습니다. 실행은 `assemble_board` 프롬프트, 채팅의 *Assembler* 역할, 또는 창의 Assembly 탭으로 시작합니다([단계별 조립](assembly.md)
참고). 이후 변경은 `propose_assembly`의 편집 연산으로 하며, 한 번에 최대 200개까지 함께 검사됩니다. 전부 적용되거나 하나도
적용되지 않습니다.

## 예시

가상의 2채널 데이터 로거를 간단히 그려 봅니다. 왼쪽 가장자리에 USB 커넥터, 오른쪽 가장자리에 BNC 커넥터가 달린 똑같은 아날로그
입력 채널 둘, 왼쪽 아래 모서리의 전원부, 그리고 크리스털이 딸린 마이크로컨트롤러가 있습니다. 플로어플랜(가장자리와 모서리)은 사람이
정한 것이고, 레퍼런스는 예시를 위해 지어낸 것입니다.

```yaml
order: [usb, power, ch1, ch2, mcu]
regions:
  - {id: usb_edge, domain: digital, edge: left, at: top, length_mm: 30, depth_mm: 15}
  - {id: power_corner, domain: power, corner: bottom_left, width_mm: 40, depth_mm: 25}
  - {id: analog_in, domain: analog, edge_band: {edge: right, depth_mm: 40}}
groups:
  - id: usb
    label: USB input and protection
    region: usb_edge
    members: [J1, U5, R1, R2]
  - id: power
    label: Power
    kind: power
    domain: power
    region: power_corner
    note: "assume: the LDO is fed from the buck, so the buck goes first (no supply tree in the notes)"
    members: [L1, C20, C21, C22, C23]
    children:
      - {id: buck, seed: U2, members: [U2]}
      - {id: ldo, seed: U3, members: [U3]}
  - id: ch1
    label: Channel 1
    domain: analog
    region: analog_in
    note: "ask: which BNC is channel 1 on the front panel?"
    members: [R30, R31, R32, C30, C31, C32]
    children:
      - {id: ch1_amp, seed: U10, members: [U10, J10]}
      - {id: ch1_adc, seed: U11, members: [U11]}
  - id: ch2
    mirror: {of: ch1, rename: {"Channel 1": "Channel 2"}}
    region: analog_in
  - id: mcu
    label: Microcontroller
    domain: digital
    members: [U1, Y1, C40, C41, C42]
unassigned_ok: [{ref: MH1, reason: mounting hole}]
```

`ch2`는 `ch1`과 그 리프를 복사해 `ch2_amp`, `ch2_adc`를 만들며, 채널 시트의 두 번째 인스턴스에 속한 부품을 씁니다. 각 블록의
`members`에 있는 커패시터와 저항은 fill이 실행될 때 해당 IC의 리프로 들어갑니다.

<a id="when-the-parts-sit-anywhere"></a>

## 부품이 아무 데나 놓여 있을 때

보드의 부품이 아무렇게나 놓여 있다면(*Update PCB from Schematic* 직후이거나 기존 배치를 유지하고 싶지 않은 경우) 플래너에게 알려 주세요.
그러면 플래너가 계획에 `params: {placement: untrusted}`를 설정합니다. 이 경우 실행은 이미 보드 위에 있는 부품 둘레에 리프를
만드는 대신, 현재 위치와 무관하게 이동 가능한 모든 부품을 보드 옆에서 처음부터 새로 배치합니다. 잠긴 부품, 사용자가 위치를
유지(hold)한 부품(이번 세션에서 수동으로 옮긴 것), 트랙에 묶여 고정된 부품은 절대 움직이지 않습니다.

기본값인 `trusted`는 이미 보드 위에 있는 부품을 그 자리에 두고 그 둘레에 리프를 만듭니다. 일부를 수동으로 배치한 보드에 알맞습니다.
