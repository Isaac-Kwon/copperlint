---
translates: 7ec2dad76064
---

# 플레이서 (Placer)

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--result RESULT] [--moves MOVES] [--overwrite-copy]
```

플레이서는 시드가 같으면 결정론적으로 동작합니다. 린트가 보고하는 값(HARD 크기와 가중 SOFT 비용)을 룰과 같은 평가기로 그대로
최적화합니다. `BOARD`는 절대 수정하지 않습니다. 결과는 별도 파일 `COPY`로 나가며, `COPY`가 입력 파일이거나 이미 존재하면
(`--overwrite-copy`가 없는 한) 거부됩니다.

| 옵션 | 설명 |
| --- | --- |
| `--mode` | `improve`(기본), `readjust`, `scratch`. `copperlint place --help` 참고. |
| `--seed` | 난수 시드. 입력과 시드가 같으면 결과가 같습니다. |
| `--budget` | 후보 평가 횟수 상한(기본 2000000). |
| `--anneal` | 어닐링 단계를 추가합니다(기본은 꺼짐). |
| `--move-routed` | 동박(트랙)이 연결된 부품도 이동합니다. 기본은 꺼짐(scratch 모드는 이를 포함). |
| `--keep-routing` | 라우팅된 보드의 scratch 모드에서 사본에 기존 트랙, 비아, 존 채움을 유지합니다. `--move-routed`가 필요합니다. |
| `--result` | 결과 파일(기본 `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | 수락된 이동 로그를 JSON lines로 씁니다. |

KiCad에서 또는 설계 의도(intent)로 잠긴 풋프린트는 절대 이동하지 않습니다. 명령은 요약을 출력하고, HARD 위반이 남으면 종료 코드
`1`, 아니면 `0`, 입력 오류면 `2`로 끝납니다.

라우팅된 보드에서 scratch 모드를 쓰면 라우팅이 무효가 됩니다. 그래서 이동한 부품이 있는 모든 넷의
트랙, 비아, 존 채움(존 외곽선은 유지)을 사본에서만 제거하고, 결과 파일에 넷별로 무엇을 제거했는지 기록합니다(`body.routing`).
따라서 사본의 린트 결과는 탐색이 본 것과 일치합니다. `BOARD`는 절대 수정하지 않습니다.
