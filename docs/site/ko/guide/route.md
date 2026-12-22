---
translates: 4296d1bd284b
---

# 사본 배선

`copperlint route`는 트랙, 비아, 그라운드 pour로 보드를 배선합니다. 오프라인으로 동작합니다. 보드를 읽고 별도의 사본에 씁니다. KiCad에서 열려 있는 보드에 배선을 적용하는 명령은 없습니다.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

기존 트랙, 비아, 존은 그대로 둡니다. 라우저는 항목만 추가합니다. 같은 보드, 같은 옵션, 같은 의도는 같은 id를 가진 같은 항목을 만듭니다.

## 기록하는 파일

| 파일 | 내용 |
| --- | --- |
| 사본(`-o`) | 새 존, 트랙, 비아를 넣은 보드 |
| `<copy>.route.json` | 결과. [`copperlint/route@0`](../schemas/route.schema.json) 형식이며, 다른 이름은 `--result`로 지정합니다 |
| `<copy stem>.kicad_dru` | 패드가 자신의 존 설정과 다르게 pour에 연결될 때 쓰는 설계 규칙. 필요할 때만 씁니다 |

입력 보드에는 쓰지 않습니다. `--overwrite-copy` 없이 기존 사본을 바꾸지 않으며, 사본 이름이 입력 보드의 `.kicad_dru`와 같으면 거부합니다. 결과 파일은 입력 보드 프로젝트의 파일일 수 없습니다. 입력 보드의 `.kicad_dru`와 프로젝트 파일은 사본 옆에 복사하지 않습니다.

## 어느 넷을, 어떻게

패드가 두 개 이상인 넷만 배선합니다. 범위는 다음 순서로 정합니다.

1. `--nets`, 넷 이름 목록 또는 `all`;
2. 없으면 승인된 [설계 의도](intent.md)의 `routing` 항목이 지정한 넷;
3. 그런 항목이 없으면 모든 넷.

넷은 **트랙**으로 잇거나 **pour**합니다. 그라운드 넷은 pour하고, `--pour`로 다른 넷을 더 지정할 수 있습니다. routing 항목은 넷의 방식(`trace`, `pour`, `auto`)을 정할 수 있습니다. `auto`일 때는 동박층이 네 개 이상인 보드에서, 항목이 층을 지정한 전원 넷도 pour합니다. 동박층 하나에는 넷 하나의 pour만 들어갑니다. 비어 있는 pour 층을 찾지 못한 넷은 트랙으로 배선하고, 그 사실을 노트에 적습니다. 기본 pour 층은 마지막 동박층입니다. `--pour-layers`나 항목의 `layers`로 다른 층을 고를 수 있습니다.

트랙은 0도, 90도, 대각선 방향으로 놓으며, 설계 규칙에서 얻은 격자에 맞춥니다. 폭은 넷 클래스의 폭이나 routing 항목의 `width_mm`이고, 의도가 넷 클래스에 최대 전류(IPC-2221)를 주면 그에 맞춰 넓힙니다. 비아는 넷 클래스의 크기를 따르며, 팹 프로파일의 최소 드릴과 annular ring 안에 맞춥니다. 차동 쌍은 쌍으로 배선하지 않고, 길이도 맞추지 않습니다.

## 패드 연결

pour 층에서 pour되는 넷의 모든 패드는 써멀 릴리프를 받습니다. 노출된 패드는 솔리드로 연결합니다. routing 항목은 넷(`thermal` 또는 `solid`)이나 패드 하나(`thermal`, `solid`, `none`)에 다른 연결 방식을 요청할 수 있고, 원하면 스포크 폭도 줄 수 있습니다. pour 층에 동박이 없는 패드는 트랙으로 잇고, 비아를 통해 플레인으로 내려갑니다. 항목의 솔리드 연결은 그 항목이 승인된 경우에만 씁니다.

작은 2패드 부품은 라우저가 양쪽 패드의 동박을 미리 계산합니다. 두 쪽의 차이가 너무 크면 패드의 얇은 트랙을 넓히거나 그 부품의 스포크를 좁혀서 묘비 현상(tombstoning) 위험을 낮춥니다. 결과 파일과 출력 요약에 무엇을 했는지 적힙니다.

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

critical 넷과 clock, critical 넷 클래스는 다른 넷보다 먼저 배선합니다. `params`는 `via_cost`, `iterations`, `budget`도 받습니다. 승인된 항목 둘이 한 넷에 다른 방식이나 다른 층을 주면 오류입니다. `--include-proposed`는 제안(proposed) 항목도 쓰지만, 제안 항목에서는 솔리드 연결을 만들지 않습니다. 모든 필드는 [의도 스키마](../schemas/intent.schema.json)에 있습니다.

## 파티션 존

설계 의도에 승인된 `partitions`가 있으면, 라우저는 각 넷을 그 넷이 속하지 않는(foreign) 파티션 밖에 둘 수 있습니다. 파티션은 린트가 읽는 방식 그대로 읽습니다. `PART-AD`가 측정하는 영역, 그리고 `AN-DIG-UNDER`가 보호하는 컨버터, 레퍼런스, 아날로그 경계 부품의 몸체입니다.

- `--zones wall`은 그 셀을 foreign 넷에 닫습니다. 다른 경로가 없거나, 경로를 찾는 탐색이 탐색당 한도를 다 쓴 연결은 벽을 지나도록 한 번 더 배선하므로, 벽으로 막혀 돌아갈 길이 없는 연결은 벽 없이 배선됩니다. 단위 예산이 바닥나면 존이 없을 때처럼 연결이 열린 채 남을 수 있고, 드물게 같은 넷의 앞선 경로의 비아가 뒤 연결의 비아 자리를 막을 수도 있습니다. 비용 항목이면 어느 것이나 그럴 수 있습니다. 결과는 그런 연결을 `stats.zone_relaxed`에 세고, 넷과 함께 `partition_zones.relaxed`에 나열합니다.
- `--zones cost`는 대신 그런 셀로 들어가는 걸음마다 가격을 더합니다(routing `params`의 `zone_mult`, 기본 걸음의 1/1000 단위).
- `--zones off`는 존 없이 배선합니다. 옵션을 주지 않으면 routing 파라미터 `zone_mode`가 정하며, 기본값은 `off`입니다.

`wall` 모드에서도 가격만 받는 쌍이 있습니다. 예를 들어 파티션 안에 패드가 있는 넷입니다. 결과는 이런 쌍을 이유와 함께 `partition_zones.cost_only`에 나열하고, 요약에도 출력합니다. pour되는 넷은 벽도 가격도 받지 않으며, 존은 트랙 층에만 놓입니다. 파티션이 없는 보드는 존을 만들지 않으므로 결과가 `--zones off`와 같습니다. 파티션은 있지만 존이 하나도 만들어지지 않으면(예: `PART-AD`가 꺼져 있거나, 모든 넷이 경계를 가로지르기만 할 때) 결과의 노트가 그 이유를 알려 줍니다. 파티션 경계를 가로지르는 것은 아직 벽도 가격도 받지 않습니다. 그것을 보고하는 규칙이 아직 없습니다.

### 누가 비켜 주는가

존을 적용한 뒤에도 두 넷이 같은 셀을 원하면, `--yield`(또는 routing 파라미터 `yield_by_speed`)가 각 넷의 속도 등급(quiet, slow, medium, fast)에 따라 어느 쪽이 비켜 줄지 정합니다.

- `analog_first`(기본값): quiet 넷은 비켜 주지 않습니다. 아날로그, 기준(reference), hi-Z, 가드, 접지, 전원 넷, 크리스털과 그 IC 사이의 넷, 그리고 계획이 아날로그로 표시한 모든 넷(센서 체인, 대칭 쌍, 컨버터의 아날로그 또는 기준 핀, analog 또는 sensitive 넷 클래스)이 속도와 상관없이 여기에 듭니다. 디지털 넷이 비켜 주며, 느린 넷이 먼저 비켜 주므로 빠른 넷이 가장 덜 꺾입니다.
- `faster`: 빠른 넷이 먼저 비켜 줍니다. quiet 넷은 비켜 주지 않습니다.
- `slower`: quiet 넷이 먼저 비켜 줍니다. 빠른 넷은 비켜 주지 않습니다.
- `off`: 어느 쪽도 우선하지 않습니다.

비켜 주지 않는 넷은 다른 넷을 위해 자기 벽을 내주도록 선택되는 일이 없습니다. 다만 돌아갈 길이 전혀 없으면 완화된 재탐색이나 존 없는 재배선이 그 넷도 벽을 지나도록 배선하며, 배선 메모에 그렇게 적힙니다. 그 밖의 단계에서는 우선될 뿐 더 짧은 경로가 보장되지는 않습니다. 공유하는 셀이 다른 넷보다 덜 비싸고, rip-up 라운드에서 비켜 줄 수 있는 실패한 넷보다 먼저 배선되고, 열린 채 남으면 탐색이 먼저 다룹니다. 다른 넷에 돌아갈 길이 없으면 이 넷도 움직일 수 있습니다. 넷은 계획 순서대로 확정됩니다. routing 파라미터 `yield_commit_order: quiet_first`를 주면 비켜 주지 않는 넷을 같은 묶음 안에서 먼저 확정합니다.

`--zones wall`에서 과사용 셀이 더 줄지 않으면, 비켜 줄 수 있고 자기 경로가 세 번을 넘는 반복 동안 연달아 자기 벽 위나 바로 옆의 과사용 셀을 지난 벽에 막힌 넷을 그 벽을 지나도록 배선합니다(순서에서 맨 앞의 넷, 같으면 계획에서 나중의 넷). 연결이 열린 채 남은 벽에 막힌 넷은 존 없이 한 번 더 배선합니다. 결과는 그런 연결을 `partition_zones.relaxed`에 원인 `yield` 또는 `unzoned`와 함께 나열하고, `partition_zones.per_net`이 넷별로 세면서 그 넷의 등급, 계수, 그 등급의 이유를 적습니다. `params.costs`에는 등급별 계수가 들어 있습니다. 이 순서는 존이 만들어졌을 때만 작동합니다.

## 존과 `kicad-cli`

라우저는 pour 존을 계획하지만 채우지는 않습니다. `kicad-cli`를 찾으면 사본의 존을 다시 채우고(copperlint 자체 임시 사본에서), 두 개 이상의 층에 pour되는 넷에 스티칭 비아를 놓고, 새로 생긴 끊어진(dangling) 트랙과 비아를 지운 뒤, 다시 채운 보드에서 모든 넷의 연결 수를 셉니다.

`kicad-cli`가 없거나 `--no-refill`을 주면 존은 채우지 않은 채로 씁니다. pour된 넷은 `poured_unverified`로 보고합니다. KiCad에서 사본을 다시 채우고(B 키) 확인하세요.

## 결과 읽기

명령은 연결을 몇 개 배선했는지, 패드 연결이 몇 개인지, 완료되지 않은 넷이 무엇인지 출력합니다. 열린 연결마다 두 핀과 이유(예: `blocked: no path on the grid`, `no drop via within 2 mm`, `budget`)도 함께 출력합니다. 끝의 노트도 읽으세요.

- `--lint`는 입력과 사본을 린트하고, 두 쪽의 HARD 지적과 SOFT 비용을 `ROUTE-OPEN`, `ROUTE-VIA`, `TOMBSTONE` 개수와 함께 출력합니다.
- `--verify-drc`는 두 쪽에 KiCad DRC를 실행하고 새로 생긴 지적을 보고합니다. `kicad-cli`가 필요합니다.

종료 코드는 사용법이나 입력 오류면 2, `--verify-drc`가 새 DRC 지적을 찾으면 1, 그 밖의 경우에는 0입니다. **종료 코드 0이 모든 넷이 배선되었다는 뜻은 아닙니다.** 요약이나 결과 파일을 확인하세요.

라우터는 HARD 규칙을 어기더라도 연결을 닫을 수 있습니다. 예를 들어 길이 제한보다 긴 경로가 그렇습니다. 이런 연결은 결과 파일의 `force_closed`에 나열되고 요약에는 `FORCE-CLOSED`로 출력됩니다. 해당 위반은 사본의 린트 보고서에 있습니다.

결과 파일의 `needs_sim`에는 `MS-DIG-AWAY`, `MS-CLK-ADC`, `NOISE-3W`가 허용치 이내라서 통과시켰지만 허용치에 가깝거나, 승인된 `net_signals` 기록이 민감하다고 표시한 넷에 있는 결합 구간도 나열됩니다. 린트는 이 구간을 판정하지 않으므로 회로 시뮬레이션으로 확인하세요. 요약에는 `NEEDS SIMULATION`으로 출력됩니다. 이 목록은 기본 규칙 매개변수를 사용하므로(route 명령에는 `--param`이 없습니다) 매개변수를 바꿔 실행한 린트는 다른 구간을 나열할 수 있습니다. 참고용이며 판정 결과나 비용을 바꾸지 않습니다.

## 옵션

| 옵션 | 의미 |
| --- | --- |
| `-o`, `--out PATH` | 새 보드 사본 (필수) |
| `--nets all\|NET[,NET...]` | 배선할 넷; 여러 번 지정할 수 있습니다 |
| `--pour NET[,NET...]` | 이 넷도 pour합니다 |
| `--pour-layers LAYER[,...]` | pour 층 (기본: 마지막 동박층) |
| `--layers LAYER[,...]` | 트랙 층 (기본: routing 항목의 층, 없으면 전체) |
| `--include-proposed` | 제안 routing 항목도 사용합니다 |
| `--zones off\|cost\|wall` | 파티션 존(기본값: 의도의 `zone_mode`, 없으면 `off`) |
| `--yield analog_first\|faster\|slower\|off` | 존이 남긴 충돌에서 누가 비켜 줄지(기본값: 의도의 `yield_by_speed`, 없으면 `analog_first`) |
| `--refill`, `--no-refill` | `kicad-cli`로 사본의 존을 다시 채웁니다 (찾으면 기본 켜짐) |
| `--verify-drc` | 입력과 사본의 DRC를 비교합니다 |
| `--lint` | 배선 전후를 린트합니다 |
| `--pitch MM` | 격자 간격, 최소 0.05 (기본: 설계 규칙에서 얻은 값) |
| `--budget N` | 탐색 확장 횟수 상한 (기본: 없음) |
| `--seed N` | 결과에만 기록합니다. 배선은 바꾸지 않습니다 |
| `--fab NAME`, `--intent PATH` | 팹 프로파일과 설계 의도 |
| `--result PATH` | 결과 파일 |
| `--overwrite-copy` | 기존 출력 사본을 바꿉니다 |
