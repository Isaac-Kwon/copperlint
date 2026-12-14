---
translates: b7f69b35c7e5
---

# 레이아웃 패턴

*레이아웃 패턴*은 부품 묶음이 규칙적으로 놓인다는 선언입니다. 동일한 채널 8개, 거울 대칭인 한 쌍, 데이지
체인, 보드 가장자리의 커넥터 줄 같은 것입니다. [설계 의도](intent.md)의 `layout_patterns` 항목으로 한 번 선언해
두면, copperlint가 승인된 항목으로 두 가지 일을 합니다.

- SOFT **룰**이 보드에서 선언과 다른 부분을 보고합니다.
- **생성기**(generator)가 위치를 계산하고, `apply_pattern` 액션으로 적용합니다.

## 설계 의도 항목

모든 항목에는 `id`, `kind`, 공통 필드인 `provenance`와 `status`, 그리고 종류별 필드가 있습니다. 아래 예시에는 채널
3개짜리 배열(각 열에 채널별 부품이 하나씩 들어가며, `null`은 그 채널에 해당 부품이 없다는 뜻)과 컨버터를 잇는
데이지 체인 항목이 있습니다.

```yaml
layout_patterns:
  - id: adc
    kind: array
    status: proposed
    provenance: {by: human}
    roles: [adc, r_in, c_filt]
    channels:
      - {id: CH1, parts: [U1, R1, C1]}
      - {id: CH2, parts: [U2, R2, null]}
      - {id: CH3, parts: [U3, R3, C3]}
    lattice: {pitch_mm: [0, 7.5]}      # one channel to the next; x, y on the board, y points down
  - id: adc_chain
    kind: chain
    status: proposed
    provenance: {by: human}
    links:
      - {from: U1.DOUT, to: U2.DIN}
      - {from: U2.DOUT, to: U3.DIN}
    array: adc                         # the chained parts are the channel leads of that array
```

각 채널에는 **대표 부품**(lead)이 있습니다. `lead` 열(기본값: 첫 열)의 부품이며, 채널의 위치와 방향을
정합니다. **기준**(reference) 채널(`reference`, 기본값: 첫 채널)은 다른 채널의 원본이 됩니다. 여러 행으로 배치할 때는
`lattice`에 `per_row`, `row_pitch_mm`, `order: serpentine`을 쓸 수 있습니다. 모든 필드는
[설계 의도 스키마](../schemas/index.md)에 있습니다.

`copperlint intent check`가 항목을 검사합니다. 예를 들어 채널별 부품 수가 다른 경우, 단일 경로로 이어지지 않는 체인,
연결된 배열과 맞지 않는 커넥터 레일 피치를 잡아냅니다.

## 승인

패턴도 [일반 승인 절차](intent.md)를 따릅니다. 룰, 생성기, 플레이서는 **승인된** 항목만 씁니다. 예외는 하나입니다.
dry run으로 실행한 `apply_pattern`은 제안 상태의 항목도 받으므로, 결정하기 전에 변경 내용을 미리 볼 수 있습니다. 승인 후에
부품이 바뀐 항목은 최신이 아닌(stale) 것으로 보고 쓰지 않습니다.

```bash
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" layout_patterns/adc
```

에이전트는 넷리스트와 시트에서 항목 초안을 만들 수 있습니다. `kind: "suggestions"`,
`sections: ["layout_patterns"]`로 `get_planner_context`를 호출한 다음 `propose_intent`로 제안합니다. 제안되는 것은
배열과 거울 쌍(반복되는 시트나 동일한 블록에서), 체인, 저항·커패시터 뱅크, 커넥터 레일입니다. 초안을 만들 때는 부품의
현재 위치를 읽지 않습니다. 승인된 설계 의도에 커넥터 피치가 없으면 격자(lattice) 피치를 알 수 없으므로,
`lattice`는 사람이나 플래너가 채웁니다.

## 패턴과 룰

| `kind` | 선언 내용 | 룰 | `apply_pattern` |
| --- | --- | --- | --- |
| `array` | 반복 채널 | [SYM-CHANNEL](../rules/sym-channel.md): 각 채널이 기준 채널의 복사본. [PAT-GRID](../rules/pat-grid.md): 대표 부품이 격자 위에 있음. [PAT-BLOCK](../rules/pat-block.md): 채널끼리 섞이지 않음. [PAT-ORDER](../rules/pat-order.md): 채널 순서 | 나머지 채널을 각자의 격자 자리에 기준 채널과 같은 배치로 놓습니다. `lattice`가 필요합니다 |
| `mirror` | 채널 2개, 하나는 거울상 (`relation: mirror_x` 또는 `mirror_y`, `axis_mm`은 선택) | SYM-CHANNEL, PAT-BLOCK. `axis_mm`이 있으면 PAT-GRID | 기준 채널을 축에 대해 거울 대칭으로 상대 채널에 옮깁니다. 축이 없으면 상대 대표 부품의 현재 위치를 중심으로 합니다 |
| `chain` | 핀의 데이지 체인 | [CHAIN-HOP](../rules/chain-hop.md): 구간 길이가 고르고 순방향으로 진행함 | 자체 `lattice`나 `axis`가 있는 체인은 링크 순서대로 놓습니다. `array`에 연결된 체인은 아무것도 옮기지 않습니다(배열을 적용하세요) |
| `flow` | 신호 경로의 단계와 `direction` | [FLOW](../rules/flow.md): 각 단계가 이전 단계보다 뒤에 놓이지 않음 | 각 단계를 이전 단계 다음 위치로 옮깁니다 (`gap_mm`, 기본 1.0 mm) |
| `bank` | 한 IC의 연속된 핀에 연결되는 부품 | [BANK-CROSS](../rules/bank-cross.md): 연결이 교차하지 않고 핀 순서를 따름 | 핀과 나란히 한 줄로 놓으며, 간격은 `pitch_mm` 또는 핀 피치입니다 |
| `edge_rail` | 보드 가장자리의 커넥터 | [EDGE-PITCH](../rules/edge-pitch.md): 피치, 일직선, 회전 | 첫 커넥터에 맞춰 같은 방향으로 `pitch_mm` 간격을 둡니다 |
| `row` | 한 줄의 부품 (`axis: x` 또는 `y`) | [ROW-ALIGN](../rules/row-align.md) | 첫 부품을 기준으로 방향을 통일하고, `pitch_mm` 간격으로 또는 마지막 부품까지 균등 간격으로 정렬합니다 |
| `tidy` | 배치 그리드 위의 부품 | [GRID-SNAP](../rules/grid-snap.md) | 그리드에 맞춥니다. `rotation: same`이면 방향도 통일합니다 |
| `rooms` | 블록별 플로어플랜 | 자체 룰 없음. 영역을 승인한 뒤에는 [CON-REGION](../rules/con-region.md) | 아무것도 옮기지 않습니다. notes에 블록마다 keep-in 항목 하나가 담기며, 인용(citation)을 붙여 `propose_intent`로 보냅니다 |
| `testpoints` | 테스트 포인트 | [TESTPOINT](../rules/testpoint.md): 한쪽 면, 최소 간격 (기본 2.54 mm) | 문제없는 것은 두고 나머지는 빈 자리로 옮깁니다 |

패턴 룰의 기본 우선순위는 P3입니다. 설계 의도의 `priorities`로 해당 보드의 우선순위를 높일 수 있습니다. 기본 허용 오차는
경험값(heuristic)입니다. 룰 페이지가 허용하는 경우, 항목에 대한 [한계값](intent.md)으로 그 패턴의 허용 오차만 바꿀
수 있습니다.

```yaml
limits:
  - id: adc_pose
    rule: SYM-CHANNEL
    param: max_pose_mm
    value: 0.2
    on: {group: layout_patterns/adc}
    provenance: {by: human}
    status: approved
```

## 패턴 적용

`apply_pattern`은 MCP 도구 `apply_actions`의 액션입니다. 먼저 기준(기준 채널, 또는 체인·뱅크·커넥터 레일·줄의 첫
부품)을 배치한 다음, 미리 보고 적용합니다.

```json
{"actions": [{"tool": "apply_pattern", "args": {"entry": "adc"}}], "dry_run": true}
```

결과의 `pattern` 블록에는 옮기는 부품 수, 건너뛴(`skipped`) 부품과 그 이유, 메모가 담깁니다. `dry_run`이 없으면 한
단계로 적용되므로, 부품이 몇 개든 KiCad에서 실행 취소 한 번이면 됩니다. HARD 지적 수를 늘리는 액션 묶음은 다른
액션과 마찬가지로, 허용하지 않는 한 거부됩니다.

- `channels`는 배열이나 거울 쌍에서 지정한 채널만 적용합니다.
- `conflict`: `skip`(기본)은 목표 위치가 HARD 룰에 어긋나는 부품을 그 자리에 둡니다. `move`는 목표 위치를 유지하고 그
  단계의 HARD 검사에 맡깁니다.
- 잠긴(locked), 보류된(held), 고정된(anchored) 부품은 움직이지 않습니다. 배열이나 거울 쌍 채널의 대표 부품이 잠겨
  있으면, 채널은 그 대표 부품을 중심으로 배치됩니다.
- 한 번에 최대 2000개 부품을 옮깁니다.

건너뛴 부품이 있으면 채널이 일부만 정리될 수 있습니다. `skipped` 목록을 확인하세요. 여전히 다른 부분은 룰이 보고합니다.

## 플레이서와 패턴

`run_placer`는 `patterns`로, `copperlint place`는 `--patterns`로 `rigid`(기본) 또는 `off`를 받습니다. `rigid`에서는 채널이
이미 일치하는(SYM-CHANNEL 지적이 없는) 승인된 배열이나 거울 쌍이 하나의 강체로 움직입니다. 플레이서는 전체를 옮길
수 있지만 내부 부품은 옮기지 않습니다. 강체로 묶지 않은 항목은 메모에 표시됩니다.

[단계별 조립](assembly.md)에서는 `pattern`(배열 항목)과 `channel`을 지정한 거울(mirror) 단계로 복사한 클러스터를 그 채널의 격자 자리에
기준 채널과 같은 배치로 놓습니다.

"일치"란 각 채널이 기준 채널의 복사본이라는 뜻입니다. 격자는 검사하지 않으므로, 서로 똑같지만 간격이 고르지 않은
채널은 그 상태 그대로 묶입니다. 플레이서를 실행하기 전에 패턴을 먼저 적용하세요.

## 자동으로 하지 않는 것

- 자동으로 적용되는 것은 없습니다. 지적 사항이 `apply_pattern`을 제안할 뿐이고, 실행은 사용자나 에이전트가 합니다.
- 면을 바꾸지 않습니다. 기준 부품과 다른 면에 있는 부품은 건너뜁니다. KiCad에서 직접 뒤집으세요. 거울 쌍은 같은 면
  위에서의 위치 대칭이며, 클램셸(앞뒤 양면) 배치가 아닙니다.
- 격자가 없는 배열은 위치를 생성하지 않습니다. 채널을 어디에 둘지 알 수 없기 때문입니다. 그래도 SYM-CHANNEL과 PAT-BLOCK은
  검사하며, `order_from`으로 방향이 지정되어 있으면 PAT-ORDER도 검사합니다.
- KiCad의 *Repeat Layout*은 실행하지 않으며, 배치 규칙 영역(placement rule area)도 만들지 않습니다.
- 트랙, 비아, 존, 실크 텍스트는 복사하지 않습니다.
- 플레이서는 더 나은 피치를 찾지 않으며, 원형(polar) 배열이나 채널마다 번갈아 반전되는 배열은 지원하지 않습니다.
- 커넥터 레일의 `inset_mm` 필드는 허용되지만 사용되지 않습니다. 첫 커넥터는 둔 자리에 그대로 있습니다.
