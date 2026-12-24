---
translates: 2ce44098d746
---

# 사본 배선

`copperlint route`는 트랙, 비아, 그라운드 pour로 보드를 배선합니다. 오프라인으로 동작합니다. 보드를 읽고 별도의 사본에 씁니다. KiCad에서 열려 있는 보드에 배선을 적용하는 명령은 없습니다.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

기존 트랙, 비아, 존은 그대로 두고 라우터는 항목을 추가하기만 합니다. 내층 플레인으로 쓰이는 존의 채움은 사본의 존을 다시 채울 때 새로 계산됩니다. 이전 copperlint 실행의 pour 존은 다시 쓰고 중복해서 추가하지 않습니다. 같은 보드, 같은 옵션, 같은 의도는 같은 id를 가진 같은 항목을 만듭니다.

## 기록하는 파일

| 파일 | 내용 |
| --- | --- |
| 사본(`-o`) | 새 존, 트랙, 비아를 넣은 보드 |
| `<copy>.route.json` | 결과. [`copperlint/route@0`](../schemas/route.schema.json) 형식이며, 다른 이름은 `--result`로 지정합니다 |
| `<copy stem>.kicad_dru` | 패드가 자신의 존 설정과 다르게 pour에 연결될 때 쓰는 설계 규칙. 필요할 때만 씁니다 |

입력 보드에는 쓰지 않습니다. `--overwrite-copy` 없이는 기존 사본을 덮어쓰지 않으며, 사본 이름이 입력 보드의 `.kicad_dru`와 같으면 거부합니다. 결과 파일은 입력 보드 프로젝트의 파일로 지정할 수 없습니다. 입력 보드의 `.kicad_dru`와 프로젝트 파일은 사본 옆에 복사하지 않습니다.

## 어느 넷을, 어떻게

패드가 두 개 이상인 넷만 배선합니다. 범위는 다음 순서로 정합니다.

1. `--nets`, 넷 이름 목록 또는 `all`;
2. 없으면 승인된 [설계 의도](intent.md)의 `routing` 항목이 지정한 넷;
3. 그런 항목이 없으면 모든 넷.

넷은 **트랙**으로 잇거나 **pour**합니다. 그라운드 넷은 pour하고, `--pour`로 다른 넷을 더 지정할 수 있습니다. 동박층이 네 개 이상인 보드에서는 라우터가 먼저 내층 플레인을 찾습니다. 승인된 `routing.planes` 항목, 보드 자체의 큰 내층 존, 또는 기본 신호/그라운드/전원/신호 스택입니다. 플레인이 있는 그라운드·전원 넷은 그 플레인을 사용하고 패드마다 팬아웃 비아가 배치되며, 결과 파일의 `planes`에 나열됩니다. 그라운드 넷에 플레인이 없으면 `--pour`나 `--pour-layers`로 지정하지 않는 한 트랙으로 배선합니다. routing 항목은 넷의 방식(`trace`, `pour`, `auto`)을 정할 수 있습니다. `auto`일 때는 동박층이 네 개 이상인 보드에서 항목에 층이 지정된 전원 넷도 pour합니다. 동박층 하나에는 넷 하나의 pour만 들어갑니다. 비어 있는 pour 층을 찾지 못한 넷은 트랙으로 배선하고, 그 사실을 노트에 적습니다. 기본 pour 층은 마지막 동박층입니다. `--pour-layers`나 항목의 `layers`로 다른 층을 고를 수 있습니다.

트랙은 0도, 90도, 대각선 방향으로 놓으며, 설계 규칙에서 얻은 격자에 맞춥니다. 폭은 넷 클래스의 폭이나 routing 항목의 `width_mm`을 따르며, 설계 의도에서 넷 클래스에 최대 전류(IPC-2221)를 지정하면 그에 맞춰 넓힙니다. 비아는 넷 클래스의 크기를 따르되, 팹 프로파일의 최소 드릴과 annular ring 제한을 지킵니다. 차동 쌍은 쌍으로 배선하지 않고, 길이도 맞추지 않습니다.

## 패드 연결

pour 층에서 pour되는 넷의 모든 패드에는 써멀 릴리프가 적용됩니다. 노출된 패드는 솔리드로 연결합니다. routing 항목은 넷(`thermal` 또는 `solid`)이나 개별 패드(`thermal`, `solid`, `none`)에 다른 연결 방식을 요청할 수 있고, 원하면 스포크 폭도 지정할 수 있습니다. pour 층에 동박이 없는 패드는 트랙으로 잇고, 비아를 통해 플레인으로 내려갑니다. 항목의 솔리드 연결은 그 항목이 승인된 경우에만 적용합니다.

작은 2패드 부품은 라우터가 양쪽 패드의 동박을 미리 계산합니다. 양쪽의 차이가 너무 크면 패드의 얇은 트랙을 넓히거나 그 부품의 스포크를 좁혀서 묘비 현상(tombstoning) 위험을 낮춥니다. 결과 파일과 출력 요약에 수행한 조치가 기록됩니다.

## 설계 의도의 routing 항목

```yaml
routing:
  - id: main
    status: approved
    rationale: Ground on the bottom layer, supply tracks wider.
    scope: {nets: all, exclude_nets: [NC_TEST]}
    layers: [F.Cu, B.Cu]          # track layers
    nets:
      - {net: GND, method: pour}
      - {net: VIN, width_mm: 0.6, critical: true}
    joins:
      - {pad: J1.4, join: solid, reason: carries the return current}
    params: {grid_pitch_mm: 0.1}
```

critical 넷과 clock, critical 넷 클래스는 다른 넷보다 먼저 배선합니다. `params`는 `via_cost`, `iterations`, `budget`도 받습니다. 승인된 두 항목이 같은 넷에 서로 다른 방식이나 층을 지정하면 오류입니다. `--include-proposed`는 제안(proposed) 항목도 사용하지만, 제안 항목에서는 솔리드 연결을 만들지 않습니다. 모든 필드는 [설계 의도 스키마](../schemas/intent.schema.json)에 정의되어 있습니다.

## 존과 `kicad-cli`

라우터는 pour 존을 계획하지만 채우지는 않습니다. `kicad-cli`를 찾으면 사본의 존을 다시 채우고(copperlint 자체 임시 사본에서), 두 개 이상의 층에 pour되는 넷에 스티칭 비아를 놓고, 새로 생긴 끊어진(dangling) 트랙과 비아를 지운 뒤, 다시 채운 보드에서 모든 넷의 연결 수를 셉니다.

`kicad-cli`가 없거나 `--no-refill`을 지정하면 존을 채우지 않은 채로 기록합니다. pour된 넷은 `poured_unverified`로 보고합니다. KiCad에서 사본의 존을 다시 채우고(B 키) 확인하세요.

## 결과 읽기

명령은 연결을 몇 개 배선했는지, 패드 연결이 몇 개인지, 완료되지 않은 넷이 무엇인지 출력합니다. 열린 연결마다 두 핀과 이유(예: `blocked: no path on the grid`, `no drop via within 2 mm`, `budget`)도 함께 출력합니다. 끝의 노트도 읽으세요.

- `--lint`는 입력과 사본을 린트하고, 두 쪽의 HARD 지적과 SOFT 비용을 `ROUTE-OPEN`, `ROUTE-VIA`, `TOMBSTONE` 개수와 함께 출력합니다.
- `--verify-drc`는 두 쪽에 KiCad DRC를 실행하고 새로 생긴 지적을 보고합니다. `kicad-cli`가 필요합니다.

종료 코드는 사용법이나 입력 오류면 2, `--verify-drc`가 새 DRC 지적을 찾으면 1, 그 밖의 경우에는 0입니다. **종료 코드가 0이라고 해서 모든 넷이 배선되었다는 뜻은 아닙니다.** 요약이나 결과 파일을 확인하세요.

라우터는 HARD 규칙을 어기더라도 연결을 닫을 수 있습니다. 예를 들어 길이 제한보다 긴 경로가 그렇습니다. 이렇게 닫은 HARD 위반은 결과 파일의 `force_closed`에 위반과 배선한 넷마다 한 항목씩 그 연결 수와 함께 나열되고, 요약에는 `FORCE-CLOSED`로 출력됩니다. `counts.force_closed`와 **배치 후보** 탭은 이 항목 수를 셉니다. 해당 위반은 사본의 린트 보고서에 있습니다.

결과 파일의 `needs_sim`에는 `MS-DIG-AWAY`, `MS-CLK-ADC`, `NOISE-3W`가 허용치 이내여서 통과했지만 허용치에 가까운 구간(허용치 아래 `sim_margin_ratio`, 기본 20 % 이내), 그리고 승인된 `net_signals` 레코드가 victim을 노이즈에 취약하다고 표시한 넷에서는 허용치의 `sim_margin_ratio`(기본 20 %)에 이르는 결합 구간도 나열됩니다. 이 비율에 못 미치는 결합 구간은 민감한 넷에서도 나열되지 않습니다. 린트는 이 구간을 판정하지 않으므로 회로 시뮬레이션으로 확인하세요. 요약에는 `NEEDS SIMULATION`으로 출력됩니다. 이 목록은 기본 규칙 매개변수를 사용하므로(route 명령에는 `--param`이 없습니다) 매개변수를 바꿔 린트를 실행하면 다른 구간이 나열될 수 있습니다. 참고용이며 판정 결과나 비용을 바꾸지 않습니다.

## 옵션

| 옵션 | 의미 |
| --- | --- |
| `-o`, `--out PATH` | 새 보드 사본 (필수) |
| `--nets all\|NET[,NET...]` | 배선할 넷 (여러 번 지정할 수 있습니다) |
| `--pour NET[,NET...]` | 지정한 넷도 pour합니다 |
| `--pour-layers LAYER[,...]` | pour 층 (기본: 마지막 동박층) |
| `--layers LAYER[,...]` | 트랙 층 (기본: routing 항목의 층, 없으면 내층 플레인을 제외한 모든 동박층. 단, 스택업에서 `mixed`로 표시된 층은 포함) |
| `--include-proposed` | 제안 routing 항목도 사용합니다 |
| `--refill`, `--no-refill` | `kicad-cli`로 사본의 존을 다시 채웁니다 (찾으면 기본 켜짐) |
| `--verify-drc` | 입력과 사본의 DRC를 비교합니다 |
| `--lint` | 배선 전후를 린트합니다 |
| `--pitch MM` | 격자 간격, 최소 0.05 (기본: 설계 규칙에서 얻은 값) |
| `--budget N` | 탐색 확장 횟수 상한 (기본: 없음) |
| `--seed N` | 결과에만 기록합니다. 배선은 바꾸지 않습니다 |
| `--fab NAME`, `--intent PATH` | 팹 프로파일과 설계 의도 |
| `--result PATH` | 결과 파일 |
| `--overwrite-copy` | 기존 출력 사본을 덮어씁니다 |
