---
translates: 8bd6fa5f4ba3
---

# 설계 의도 (Design intent)

넷리스트는 무엇이 연결되어 있는지를 알려줍니다. *설계 의도* 파일은 그 너머에 엔지니어가 원하는 것을 담습니다.
어떤 부품들이 함께 있어야 하는지, 어떤 커넥터가 어느 가장자리에 놓이는지, 디커플링 캡이 핀에 얼마나 가까워야
하는지 같은 것들입니다. 기본 위치는 `<보드 폴더>/copperlint/design_intent.yaml`이며, 다른 파일은 `--intent`로
지정합니다. 파일 형식은 `schema: copperlint/intent@0`입니다. [설계 의도 스키마](../schemas/index.md)와 예제를
참고하세요.

## 승인

모든 항목에는 `provenance`(누가 또는 무엇이 어떤 근거로 만들었는가)와 `status`가 있습니다.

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
제안할 수 있는 항목의 종류와 자동 승인이 허용되는 제안을 정합니다. 예를 들면 넷리스트에서 추출했고 근거가 붙은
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
fab 프로파일, 룰의 기본값. 각 지적 사항은 한계값의 출처(`limit_source`)를 밝히고, 리포트는 사용된 모든 override를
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

## 그 밖의 섹션

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs`, `locks`는 룰과 플레이서에 입력됩니다. 부품은 `components`
테이블로 해석되는 별칭으로 지정합니다. 심볼 경로가 먼저, 보드에만 있는 항목은 풋프린트 UUID, 레퍼런스 지정자(reference
designator)는 마지막이며 경고가 붙습니다. 모든 필드는 스키마에 문서화되어 있습니다.

`layout_patterns`는 채널 배열, 데이지 체인, 커넥터 줄처럼 반복되거나 순서가 있는 배치를 선언합니다.
[레이아웃 패턴](patterns.md)을 참고하세요.
