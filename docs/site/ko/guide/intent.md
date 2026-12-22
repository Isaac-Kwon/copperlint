---
translates: 5ac2390f5937
---

# 설계 의도 (Design intent)

넷리스트는 무엇이 연결되어 있는지를 알려줍니다. *설계 의도* 파일은 그 밖에 엔지니어가 원하는 것을 담습니다.
어떤 부품들이 함께 있어야 하는지, 어떤 커넥터가 어느 가장자리에 놓이는지, 디커플링 캡이 핀에 얼마나 가까워야
하는지 같은 것들입니다. 기본 위치는 `<보드 폴더>/copperlint/design_intent.yaml`이며, 다른 파일은 `--intent`로
지정합니다. 파일 형식은 `schema: copperlint/intent@0`입니다. [설계 의도 스키마](../schemas/index.md)와 예제를
참고하세요.

## 승인

모든 항목에는 `provenance`(누가 또는 무엇이 어떤 근거로 만들었는지)와 `status`가 있습니다.

- `proposed`: 에이전트, 스킬 또는 라벨 마이너가 작성한 것. **룰이 무시합니다.**
- `approved`: 사람이 수락한 것. 승인된 항목만 린트 결과를 바꿉니다.

에이전트는 승인된 항목을 직접 고치지 않고 새 항목이나 diff를 제안합니다. 승인은 사람의 행동입니다.

```bash
copperlint intent check   --intent design_intent.yaml --board board.kicad_pcb [--json] [--strict]
copperlint intent diff    old.yaml new.yaml
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" groups/BUCK
copperlint intent approve --all-proposed ...     # every proposed entry without errors
copperlint intent approve --auto ...             # apply the project's approval policy (needs --board)
copperlint intent propose-merge ...              # merge a draft or an agent proposal into the project intent
```

`intent approve --dry-run`은 무엇이 바뀔지 보여줍니다. *승인 정책*(`schema: copperlint/approval-policy@0`)은 에이전트가
제안할 수 있는 항목의 종류와 자동 승인이 허용되는 제안을 정합니다. 예를 들면 넷리스트에서 추출되어 근거가 붙은
디커플링 근접 항목이 있습니다.

## 한계값 (Limits)

`limits`는 보드 전체가 아니라 특정 부품, 핀, 넷, 페어(pair) 또는 설계 의도(intent) 항목에 대해 룰 파라미터를 설정합니다.

```yaml
limits:
  - id: U_BUCK_VIN_CIN
    rule: PROX-DECAP
    param: max_distance_mm
    value: 2.0
    on: {pin: U_BUCK.VIN}
    provenance: {by: human, evidence: "datasheet layout guidance"}
    status: approved
```

우선순위(높은 순): 승인된 인스턴스별 `limits` 항목, 보드 수준 `rules.<RULE-ID>.params`, 명령줄 `--param`,
fab 프로파일, 룰의 기본값. 각 지적 사항에는 한계값의 출처(`limit_source`)가 표시되고, 리포트는 사용된 모든 override를
나열합니다. 부품을 지정하는 항목은 `bound` 해시를 갖고 있어, 부품이 바뀌면 무효(stale) 항목이 되어 적용되지 않습니다.

어떤 파라미터가 인스턴스별 값을 받는지, "더 엄격함"이 어느 방향인지는 각
[룰 페이지](../rules/index.md)에 나와 있습니다.

## 제약 조건 (Constraints)

이름 붙은 룰로 표현되지 않을 때는 `constraints`로 일반적인 요구를 적습니다. 각 `kind`는 승인된 항목만 판정하는
SOFT 룰입니다.

| Kind | 표현하는 것 |
| --- | --- |
| `CON-DIST` | 두 부품 또는 핀 사이의 최소 또는 최대 거리 |
| `CON-REGION` | 배치 허용(keep-in) 또는 금지(keep-out) 영역 (부품을 따라 움직일 수 있음) |
| `CON-SIDE` | 부품이 놓이는 보드 면, 또는 다른 부품과 같은 면 |
| `CON-ORIENT` | 허용 회전각, 또는 다른 부품에 대한 상대 회전 |
| `CON-SPREAD` | 부품 집합의 최대 범위 |
| `CON-NET-LEN` | 넷 또는 경로의 최대 길이 |
| `CON-NET-VIAS` | 넷당 최대 비아 수 |

제약 조건과 한계값에는 `citations`(문서 해시, 페이지, 인용문)를 붙일 수 있어, 수치의 출처를 추적할 수 있습니다.

## 넷 신호 (Net signals)

`net_signals`는 넷별 속도와 노이즈 정보를 담아, 이후의 검사와 라우터가 넷이 얼마나 빠른지, 노이즈를 얼마나
견디는지 알 수 있게 합니다. 각 레코드는 `nets`(이름 또는 글롭)를 지정하고 아래 필드 중 일부를 정수로 적습니다. 한 넷이 승인된 레코드 여러 개에 들어 있으면 필드마다 보수적인 값을 씁니다(`edge_rise_ps`와 `noise_tolerance_uv`는 가장 작은 값, `swing_mv`, `toggle_khz`, `bandwidth_khz`는 가장 큰 값). 역할이 서로 다르면 `both`가 됩니다. 린트 리포트는 겹치는 항목과 어떤 넷에도 일치하지 않는 패턴도 알려 줍니다.

| 필드 | 단위 | 의미 |
| --- | --- | --- |
| `role` | | `aggressor`(빠른 엣지를 구동), `victim`(조용한 경로 필요), `both` |
| `edge_rise_ps` | ps | 부하와 전원 조건에서 넷의 가장 빠른 10-90 % 엣지 |
| `toggle_khz` | kHz | 가장 높은 클록, 비트 또는 토글 속도. 0은 정적 |
| `bandwidth_khz` | kHz | victim: 깨끗하게 유지해야 하는 신호 대역 |
| `swing_mv` | mV | aggressor: 엣지의 전압 변화폭 |
| `noise_tolerance_uv` | uV | victim: 넷이 견디는 최대 결합 노이즈. 컨버터 입력이면 0.5 LSB |

생략한 필드는 0이 아니라 알 수 없음으로 취급합니다. 모든 숫자에는 `basis`(`datasheet`, `intent`, `heuristic`)가
필요하고, `datasheet`와 `intent`에는 `cite`도 필요합니다. 데이터시트의 페이지나 표, 또는 숫자의 출처인 설계 의도
항목의 id입니다. victim의 `bandwidth_khz`와 `noise_tolerance_uv`는 데이터시트에서만 가져오며 추정하지 않습니다.
이 값이 없는 victim은 노이즈를 견디지 못하는 것으로 봅니다. 설계 의도 검사는 basis 누락, 값 없는 basis, cite 누락, victim 필드의 데이터시트가 아닌 basis를 오류로 보고합니다. 룰은 유효한 basis가 없는 필드를 heuristic으로 취급하고, basis가 데이터시트가 아닌 victim 필드는 무시하며(컨텍스트 unknown으로 보고), 정수가 아니거나 최솟값보다 작은 값도 무시합니다(`edge_rise_ps`, `swing_mv`, `noise_tolerance_uv`는 1 이상, `toggle_khz`와 `bandwidth_khz`는 0 이상). 플래너는 카테고리별 대략적인 기본값을 `heuristic`으로
표시해 레코드를 제안하고, 사람이 다른 항목과 똑같이 승인하며, 승인된 레코드만 읽힙니다. 넷 클래스와 모순되는
레코드는 설계 의도 검사에서 경고(`signal-class-conflict`)로 보고됩니다. `clock`이나 `high_speed` 넷의 victim, 또는 `analog`이나 `sensitive` 넷에서 엣지가 10 ns(10000 ps) 이하인 aggressor입니다.

승인된 레코드는 린트 룰이 읽습니다. 엣지가 범위 한계(`scope_max_rise_ps`, 기본 10 ns) 이하인 레코드가 있으면 그 넷은 고속·리턴 경로 룰(`HS-BEND`, `RET-PATH`, `RET-VIA`, `STACK-REF`, `STUB`)의 적용 범위에 들어갑니다. 노이즈를 견디지 못하는 victim 레코드(역할이 `victim`이나 `both`이고 데이터시트 근거의 `noise_tolerance_uv`가 없는 레코드)가 있으면, 그 넷에서는 허용치에 가까운 구간뿐 아니라 허용치의 `sim_margin_ratio`에 이르는 `MS-CLK-ADC`, `MS-DIG-AWAY`, `NOISE-3W` 구간도 시뮬레이션이 필요한 것으로 나열됩니다. 레코드는 `ROUTE-DETOUR`가 쓰는 넷 속도 순서도 정합니다. 따라서 레코드를 승인하면 설계 의도 해시뿐 아니라 린트 리포트도 바뀔 수 있습니다.

## 그 밖의 섹션

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs`, `locks`는 룰과 플레이서에 입력됩니다. 부품은 `components`
테이블을 통해 해석되는 별칭으로 지정합니다. 심볼 경로가 우선이며, 보드에만 있는 항목에는 풋프린트 UUID를 쓰고, 레퍼런스 지정자(reference
designator)는 마지막 순위이며 경고가 붙습니다. 모든 필드는 스키마에 문서화되어 있습니다.

`layout_patterns`는 채널 배열, 데이지 체인, 커넥터 줄처럼 반복되거나 순서가 있는 배치를 선언합니다.
[레이아웃 패턴](patterns.md)을 참고하세요.
