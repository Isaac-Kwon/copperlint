---
translates: ef6d5548cdaf
---

# 린트와 리포트

```bash
copperlint lint BOARD [--fab FAB] [--intent INTENT] [--drc] [--no-project-exclusions]
                      [--param RULE.name=value] [-o OUTPUT] [--summary]
```

| 옵션 | 설명 |
| --- | --- |
| `--fab FAB` | 제조사(fab) 프로파일. `fab_profiles/` 폴더 안의 프로파일 이름 또는 프로파일 파일 경로. |
| `--intent INTENT` | 설계 의도 YAML. [설계 의도](intent.md) 참고. |
| `--drc` | 임시 사본에 `kicad-cli` DRC도 실행해 결과를 합칩니다. `kicad-cli`가 필요합니다. |
| `--no-project-exclusions` | 보드와 같은 폴더의 `.kicad_pro`에 저장된 DRC 제외 항목을 무시합니다. |
| `--param RULE.name=value` | 이번 실행에 한해 룰 파라미터를 덮어씁니다. 예: `HARD-OVERLAP.min_gap_mm=0.1`. 여러 번 지정할 수 있습니다. |
| `-o OUTPUT` | 전체 JSON 리포트를 이 파일에 씁니다. |
| `--summary` | JSON 대신 텍스트 요약을 출력합니다. |

종료 코드: `0`은 HARD 위반 없음, `1`은 HARD 위반 하나 이상, `2`는 사용법 또는 입력 오류입니다.

보드 파일은 읽기만 합니다. 저장소에 포함된 fab 프로파일: `jlcpcb_2l_standard`, `jlcpcb_4l_standard`,
`jlcpcb_pcba_standard`, `pcbway_2l_standard`.

## 리포트에 담기는 내용

리포트는 `schema: copperlint/report@0`인 JSON 문서이며, `envelope`(시각, 도구 버전, 본문 해시)와 `body`로 이뤄집니다.
본문에는 다음이 들어 있습니다.

- **점수**: HARD 위반의 개수와 총 크기(magnitude), 그리고 SOFT 비용의 합.
- 모든 **위반**: 룰, 티어, 관련 레퍼런스, 측정값과 단위, 한계값(limit)과 그 출처(룰 기본값, ruleset, 보드, fab 프로파일,
  또는 인스턴스별 항목), 힌트, 제안되는 수정.
- 실행된 **ruleset**: 사용된 모든 파라미터 값과 그 출처.
- **MANUAL** 항목과 사람이 확인(attest)했는지 여부.
- 입력(보드, 설계 의도, fab 프로파일)의 해시. 리포트가 어떤 상태를 판정한 것인지 추적할 수 있습니다.

같은 입력이면 어느 머신에서든 본문이 바이트 단위로 같습니다. 시각에 의존하는 것은 envelope뿐입니다. 형식은
[리포트 스키마](../schemas/index.md)에 설명되어 있습니다.

## 요약 읽는 법

`--summary`는 HARD 개수와 크기, SOFT 비용, 상태 해시, 실행된 룰당 한 줄, 상위 지적 사항을 출력합니다. 마지막 줄은
커버리지를 알려줍니다. 카탈로그 항목 중 구현된 룰이 검사한 개수와 사람에게 남겨진 항목 수입니다.

보드를 판정할 수 없는 룰(예: 트랙이 없는 보드에 대한 라우팅 룰)은 이유와 함께 해당 없음(not applicable)로 보고되며,
조용히 건너뛰는 일은 없습니다. 모든 룰과 파라미터는 [룰 레퍼런스](../rules/index.md)에 나열되어 있습니다.

## 렌더링

```bash
copperlint render BOARD [--report REPORT] [--focus VIOLATION_ID] [--side top|bottom|both]
                        [-o OUTPUT.svg|.png] [--highlight REF] [--crop X0,Y0,X1,Y1]
```

보드와 리포트의 지적 사항을 SVG(또는 PNG)로 그립니다. `--focus`는 위반 하나에 맞춰 잘라냅니다. `--kicad`는
`kicad-cli`로 내보낸 이미지를 배경 레이어로 추가합니다.

## 그 밖의 명령

- `copperlint pour`와 `copperlint refill`은 보드의 별도 사본에 그라운드 pour를 기록하고, 그라운드 플레인 룰이 이를 검사합니다. [그라운드 플레인](ground.md)을 참고하세요.
- `copperlint facts BOARD`는 보드에서 도출한 정보(넷 종류, 부품 역할, 디커플링 후보)를 JSON으로 출력합니다.
- `copperlint view REPORT`와 `copperlint app`은 [리포트 뷰어와 대시보드](plugin-dashboard.md)를 엽니다.
