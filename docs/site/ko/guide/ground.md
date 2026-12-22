---
translates: 5c81d978eb30
---

# 그라운드 플레인: 린트, pour, refill

배선이 끝난 보드의 그라운드 동박을 검사하는 배선 단계 린트 룰 다섯 개와 파티션 경계를 넘는 트랙을 검사하는 룰 하나가 있고,
`copperlint pour`와 `copperlint refill` 두 명령은 보드의 별도 사본에 그라운드 pour를 기록합니다. 룰과 모든 파라미터는 [룰 레퍼런스](../rules/index.md)에 있습니다.

## 룰이 검사하는 것

일반 [린트](lint.md) 실행에서 보드에 동박이 있으면 함께 실행됩니다. 그라운드 플레인 룰은 존이, `PART-CROSS`는 트랙이 있어야 하며, 없으면 룰이 "해당 없음"으로 보고합니다. 부품을 옮겨도 동박은 따라 움직이지 않으므로 이 룰들은
배선이 끝난 보드만 검사합니다. 해치(hatched) 패턴이거나 채워지지 않은 존은 통과로 보지 않고 unknown("KiCad에서 존을 다시 채우세요")으로
보고합니다. 룰이 직접 존을 다시 채우지는 않습니다.

| 룰 | 검사 대상 |
| --- | --- |
| `ISLAND` | 해당 넷의 패드에 이어지지 않은 고립 동박(dead copper), 그리고 패드·비아·트랙 연결이 두 개 미만인 큰 동박 조각(약한 연결). 넷이 지정되지 않은 존은 건너뜁니다. |
| `PLANE-FRAG` | 한 층에서 여러 조각으로 갈라진 그라운드 플레인, 그리고 같은 층의 그라운드 플레인을 길게 가르며 지나가는 다른 넷의 트랙. 조각을 잇거나 트랙을 신호층으로 옮기세요. |
| `STITCH` | 겹치지만 비아로 충분히 이어지지 않은 두 동박층의 그라운드 pour. 연결 비아나 스루홀 핀에서 가장 먼 지점과, 허용 거리를 넘는 영역의 면적을 보고합니다. |
| `EMC-EDGE-STITCH` | 두 층의 그라운드 pour가 보드 가장자리까지 닿는 곳에 비아 펜스가 없는 경우. |
| `GND-POLICY` | 승인된 파티션의 `ground_policy`를 따르지 않는 그라운드 플레인(아래 참고). |
| `PART-CROSS` | 승인된 아날로그·디지털 파티션의 경계를 창(window) 밖에서 넘는 트랙(아래 참고). 신호·전원·그라운드 넷을 검사하되, facts가 플레인 넷으로 표시한 넷(그라운드 플레인 넷은 `GND-POLICY`가 맡습니다)과 동박이 없는 넷은 제외합니다. |

`EMC-EDGE-STITCH`는 보드에 `max_freq_mhz`(피치는 FR-4에서 파장의 1/20, `er` 4.2) 또는 `pitch_mm`를 지정했을 때만 실행됩니다. 둘 다
없으면 "해당 없음"으로 보고합니다. `GND-POLICY`에는 `ground_policy`와 영역(region)이 있는 승인된 파티션이 필요합니다.

임계값은 휴리스틱 기본값이며 표준이 정한 값이 아닙니다. 예를 들어 `ISLAND`는 면적이 `weak_min_area_mm2`(20) 이상이면서 연결이
`min_links`(2)개 미만인 조각을 약한 연결로 보고, `STITCH`는 `pitch_mm`(10) 간격의 정사각형 격자를 기준으로 판단하며,
`PLANE-FRAG`는 플레인을 지나가는 다른 넷의 트랙을 `max_cut_mm`(5)까지 허용하고 외층 pour는 `judge_outer_cuts`를 켜야 판단합니다. 다른 파라미터와
마찬가지로 덮어쓸 수 있습니다. 보드 전체는 `--param RULE.name=value` 또는 `rules.<RULE-ID>.params`로, 넷별 값은 승인된
`limits` 항목으로 정합니다([설계 의도](intent.md) 참고). 지적마다 한도의 출처가 적힙니다.

## 사본에 pour하기

```bash
copperlint pour BOARD -o COPY --net GND [--layers F.Cu,B.Cu|all] [--policy auto|solid|split]
                [--intent INTENT] [--fab FAB] [--stitch-pitch-mm MM] [--no-stitch]
                [--edge-fence --max-freq-mhz F] [--fence-band-mm MM]
                [--split-gap-mm MM] [--bridge-margin-mm MM]
                [--replace] [--no-refill] [--result FILE] [--overwrite-copy]
```

이 명령은 원본 `BOARD` 파일을 절대 수정하지 않습니다. `COPY`가 입력 파일과 같거나, 이미 존재하는데 `--overwrite-copy`를 지정하지 않았거나, 저장소의 비공개
폴더 안에 있으면 거부합니다. 사본에 다음 작업을 합니다.

1. pour 층마다 보드 외곽선 전체를 덮는 존을 하나씩 추가합니다. 이름은 `copperlint:pour:<net>:<layer>`이고 기본 층은 `F.Cu`와
   `B.Cu`입니다.
2. 자체 임시 사본에서 `kicad-cli`로 존을 다시 채웁니다.
3. 모든 pour 층에 클리어런스가 확보된 그라운드 동박이 있는 곳마다 격자 간격(`--stitch-pitch-mm`, 기본 10 mm)으로 해당 넷의
   스티칭 비아를 놓고 존을 다시 채웁니다.
4. `--edge-fence --max-freq-mhz F`를 지정하면 보드 가장자리를 따라 해당 주파수 파장의 1/20 간격으로 비아 펜스도 놓습니다(가장자리에서
   안쪽으로 잡는 폭 `--fence-band-mm`, 기본 2 mm).

우선순위 0인 사용자 존이 이미 있는 층은 건너뜁니다. 겹치는 존은 KiCad에서 우선순위가 달라야 하기 때문이며, 어느 층을 왜
건너뛰었는지 결과에 적습니다. 사용자의 존은 바뀌지 않고, 잠긴 풋프린트도 움직이지 않습니다. `--replace`는 이전 실행에서 추가한
존, 분할 킵아웃 영역, 스티칭 비아만 먼저 지우고 나머지는 건드리지 않습니다. 이 옵션이 없을 때 `copperlint:pour:*` 존이 이미 있으면
거부합니다. 같은 옵션으로 실행하면 사본은 바이트 단위까지 같습니다.

`kicad-cli`가 없거나 `--no-refill`을 지정하면 존을 채우지 않은 채로 기록하고 비아를 놓지 않으며, 결과에 이를 적습니다.

```bash
copperlint pour board.kicad_pcb -o board.pour.kicad_pcb --net GND --intent board.intent.yaml \
    --edge-fence --max-freq-mhz 2450
copperlint lint board.pour.kicad_pcb --intent board.intent.yaml --summary
```

사본을 KiCad에서 열어 확인하고, 필요한 부분만 원본에 반영하세요. 사본의 존만 다시 채우려면 다음 명령을 씁니다.

```bash
copperlint refill BOARD -o COPY [--overwrite-copy]
copperlint wire ... --refill
```

`refill`은 `kicad-cli pcb drc --refill-zones --save-board`로 모든 존을 다시 채운 사본을 저장합니다. `wire --refill`은 배선한 사본에
같은 일을 하며, 결과의 note에 `kicad-cli` 버전이 적힙니다.

`pour`의 종료 코드: `0` 정상, `1` 입력과 비교해 사본에 새 DRC 지적이 생김, `2` 사용법 또는 입력 오류. `refill`은 `0` 또는
`2`를 반환합니다.

## 분할 또는 단일: `ground_policy`

[설계 의도](intent.md)의 승인된 `partitions` 항목은 파티션 경계에서 그라운드 플레인을 어떻게 처리할지 정할 수 있습니다.

```yaml
partitions:
  - id: ADC_ZONE
    kind: analog
    components: [U_ADC, C_ADC1, C_ADC2]
    boundary_components: [U_ADC]
    ground_policy: split_at_boundary   # 또는 solid_partitioned
    status: approved
```

영역은 항목의 `region_mm` 다각형이고, 없으면 `components` 부품 코트야드의 외곽(convex hull)입니다.

- `split_at_boundary`: 그라운드 동박은 `boundary_components`(ADC, 아이솔레이터) 아래, 즉 브리지 창(bridge window)에서만 경계를 넘을 수 있습니다.
  `GND-POLICY`는 그 밖에서 `max_bridge_mm`(0.5)를 넘게 건너는 경우를 지적합니다.
- `solid_partitioned`: 파티션 아래의 플레인은 주변 플레인과 끊기지 않고 한 조각으로 이어져야 하며, 경계를 따라 `max_gap_mm`(5)보다 긴 슬롯이
  없어야 합니다.

`pour --policy auto`(기본)는 승인된 파티션이 `split_at_boundary`를 요구하면 분할하고, 아니면 단일로 pour합니다.
`--policy solid` 또는 `--policy split`으로 바꿀 수 있습니다. 분할은 `copperlint:split:*`라는 이름의 동박 채우기 금지(킵아웃)
룰 영역으로 만들며, 폭은 `--split-gap-mm`(기본 1 mm)입니다. 경계 부품의 코트야드에 `--bridge-margin-mm`(기본 1 mm)를 더한
범위는 킵아웃에서 제외하여, 그라운드가 이어지는 브리지 창으로 남겨 둡니다.
승인된 `ground_domains` 항목에 그라운드 넷이 둘이면 `--net`에 두 넷을 모두 지정합니다. 그러면 파티션 영역에는
그 파티션 자체의 그라운드 넷으로 별도의 존이 만들어집니다.

## 파티션 경계 넘기: `PART-CROSS`

트랙에도 그라운드와 같은 창이 적용됩니다. 아날로그·디지털 파티션 안과 밖에 모두 핀이 있는 넷은 `boundary_components` 부품
코트야드에서 `bridge_margin_mm`(1 mm) 이내, 또는 `solid_partitioned` 파티션이라면 승인된 `ground_domains` 항목의 브리지 부품
코트야드에서 그 거리 이내에서만 파티션 경계를 넘을 수 있습니다. `split_at_boundary` 파티션에서는 pour가 경계 부품에서만 열리므로
경계 부품만 창이 되고, 경계는 pour가 분할되는 외곽선입니다. `PART-CROSS`가 지적하는 것은 다음과 같습니다.

- 창 밖에서 넘는 모든 교차(비용: 교차 수)
- 한 넷이 창 안에서 `max_crossings`(2)번보다 많이 넘는 경우. 이 한도는 넷별 또는 파티션별로 정할 수 있습니다.
- 아날로그 파티션에서, 설계 의도에서 아날로그로 표시하지 않았고 모든 핀이 어느 파티션에도 속하지 않는 부품에 있는 신호 넷의 동박이 해당 영역에 들어오는 경우. 모든 교차를 세며 창을 통과해도 면제되지 않습니다(이런 부품의 전원 넷은 검사하지 않습니다).
- `region_mm`로 그린 경계나 `split_at_boundary` 파티션에서, 모든 핀이 파티션 부품(멤버 또는 경계 부품)에 있는 넷의 동박이 경계 밖으로 나갔다가 돌아오는 경우. 이런 교차도 창을 통과해야 합니다.
- `region_mm`가 없는 `split_at_boundary` 파티션에서, PART-AD가 해당 파티션의 외부 넷으로 보는 넷(다른 종류의 파티션 부품에는 핀이 있고 이 파티션의 부품에는 없는 넷, 예를 들어 아날로그 부품 사이를 지나는 디지털 넷)의 동박이 pour가 분할되는 외곽선을 넘는 경우. 모든 교차를 세며 창을 통과해도 면제되지 않습니다.

모서리를 살짝 스치는 경우처럼, 경계를 넘었다가 `min_excursion_mm`(0.5) 미만의 동박 길이 이내에 되돌아오는 트랙은 교차로 세지
않습니다. 두 파티션이 경계를 공유하면 그곳의 교차는 두 파티션의 창을 모두 기준으로 한 번만 판단하고, 두 id를 함께 적어 한 번만
보고합니다. 그 넷이 두 파티션 중 한쪽의 외부 넷이면(위 목록의 마지막 경우) 그 교차는 외부 넷의 교차로, 분할 파티션의 id만 적어 한 번만
보고합니다. 다른 파티션의 창을 통과해도 면제되지 않습니다.

그 밖의 경우 파티션의 외부 넷은 PART-AD에 맡깁니다. PART-AD는 이런 넷이 PART-AD의 영역 안을 `min_net_inside_mm`보다 길게 지날 때
지적하며, 그 영역은 `region_mm` 다각형이거나, 없으면 파티션 부품 클러스터마다 하나씩 만든 외곽(hull)입니다. `region_mm`가 없는 분할
파티션에서는 pour가 모든 부품을 감싸는 하나의 외곽을 따라 분할되는데, 이 외곽은 클러스터별 외곽보다 넓습니다. 그래서 두 클러스터 사이를
지나는 외부 넷의 트랙은 분할 외곽선 안쪽이면서 PART-AD의 영역 바깥에 놓이고, 이 때문에 그런 파티션에서는 `PART-CROSS`가 외부 넷이
분할 외곽선을 넘는 교차를 셉니다. 클러스터의 외곽 안까지 지나는 외부 넷은 두 룰이 각각 지적합니다. PART-AD는 외곽 안을 지나는 길이를,
`PART-CROSS`는 분할 외곽선을 넘은 횟수를 보고합니다.

분할 외곽선 안에 놓인 부품(아날로그 부품 사이에 놓인 디지털 부품)에서 끝나는 외부 넷은 외곽선을 돌아가도록 배선할 수 없습니다. 이때
지적은 그 부품을 알려 주며, 해결 방법은 부품을 외곽선 밖으로 옮기거나 파티션의 부품으로 넣는 것입니다. 배선만 다시 해서는 지적이
없어지지 않습니다. 잠긴 부품은 잠겨 있다고 표시하며, 직접 옮겨야 합니다.

컨버터, 아이솔레이터, 전원 필터 부품은 이들이 잇는 두 파티션 모두의 `boundary_components`에 넣으세요. 그러면 경계를 넘어야 하는 모든
선이 양쪽에 창을 갖고, 분할 pour도 그곳에서 열립니다. 창이 하나도 없는데 교차가 있는 파티션은 unknown으로 한 번 보고됩니다.

## 결과 파일

사본 옆의 `COPY.pour.json`(또는 `--result FILE`)은 `schema: copperlint/pour@0` 형식이며, 명령이 추가한 모든 존·킵아웃·비아,
요청한 정책과 실제 사용한 정책, refill과 스티칭의 상태(이유와 배치하지 못한 후보 비아 포함), 그리고 그라운드 플레인 린트의 전후 결과(룰별
지적과 unknown 수)를 담습니다. 같은 방식으로 존을 다시 채운 원본과 비교한 KiCad DRC 변화와 note도 들어 있습니다. 명령은 같은 내용을
짧은 요약으로 출력합니다. 도구가 처리하지 못한 곳(예: 부품 패드 때문에 스티칭 비아를 놓을 수 없는 곳)은 사용자가 직접 고치도록 린트 지적으로 남습니다.
[스키마](../schemas/index.md)도 참고하세요.

## 한계

- pour는 별도 사본에만 기록합니다. 실행 중인 KiCad에 pour를 바로 커밋하지 않으며, 열려 있는 보드는 건드리지 않습니다.
- 기존 존은 그대로 둡니다. 우선순위 0인 사용자 존이 있는 층에는 pour하지 않습니다.
- `region_mm`도 없고 그라운드를 분할하지 않는 파티션은 `PART-CROSS`가 PART-AD의 영역, 즉 부품 클러스터들의 외곽(hull)을 기준으로
  측정합니다. 두 클러스터 사이를 지나는 트랙도 그 경계를 넘는 것으로 셉니다. 또한 어느 외곽에도 들어가지 않고 두 클러스터 사이를 지나는
  외부 넷은 그 영역 밖에 있으므로 두 룰 모두 보고하지 않습니다. 교차가 중요한 파티션에는 `region_mm`를 그려 두세요.
- `region_mm`가 없는 `split_at_boundary` 파티션에서 `PART-CROSS`는 외부 넷의 동박이 분할 외곽선을 넘는 곳만 보고합니다. 분할 외곽선
  안쪽이면서 어느 클러스터의 외곽에도 들지 않는 곳에만 있는 다른 종류의 동박(양 끝이 모두 클러스터 사이에 놓인 부품에 있는 경우)은
  외곽선을 넘지 않고, PART-AD도 그곳에 놓인 다른 종류의 부품을 보고하지 않으므로, 두 룰 모두 이를 보고하지 않습니다. 이런 파티션에는
  `region_mm`를 그려 두세요. 그러면 PART-AD가 그린 경계를 기준으로 외부 넷의 동박과 부품을 측정합니다.
- 임계값과 격자·펜스 피치는 휴리스틱 기본값입니다. 보드별 또는 넷별로 조정해 쓰는 출발점이며, 최종 승인(사인오프) 기준이 아닙니다.
- refill과 스티칭에는 `kicad-cli`가 필요합니다. `COPPERLINT_KICAD_CLI`로 지정하거나, `PATH`에 두거나, KiCad가 기본
  설치 폴더에 있으면 찾습니다.
