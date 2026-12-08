---
translates: c29d21c0f1df
---

# 플레이서 (Placer)

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--split-edge-tabs] [--result RESULT] [--moves MOVES] [--overwrite-copy]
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
| `--split-edge-tabs` | 사본에만 적용: 보드 가장자리에 놓인 엣지 탭마다 탭 양 끝 사이의 가장자리 구간을 잘라내어, KiCad에서 탭이 외곽선과 이어져 닫히도록 합니다. 잘라낸 내역은 `body.edge_splits`에 기록됩니다. |
| `--result` | 결과 파일(기본 `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | 수락된 이동 로그를 JSON lines로 씁니다. |

KiCad에서 또는 설계 의도(intent)로 잠긴 풋프린트는 절대 이동하지 않습니다. 명령은 요약을 출력하고, HARD 위반이 남으면 종료 코드
`1`, 아니면 `0`, 입력 오류면 `2`로 끝납니다.

라우팅된 보드에서 scratch 모드를 쓰면 라우팅이 무효가 됩니다. 그래서 이동한 부품이 있는 모든 넷의
트랙, 비아, 존 채움(존 외곽선은 유지)을 사본에서만 제거하고, 결과 파일에 넷별로 무엇을 제거했는지 기록합니다(`body.routing`).
따라서 사본의 린트 결과는 탐색이 본 것과 일치합니다. `BOARD`는 절대 수정하지 않습니다.

엣지 커넥터: 자체적인 열린 Edge.Cuts 체인을 가진 풋프린트(카드 엣지 커넥터의 핑거 탭, 또는 보드 가장자리에 홈을 내어
감싸는 잭)에서 이 체인은 열린 외곽선이 아니라 해당 부품의 엣지 탭으로 인식합니다. 그래서 부품을 아직 배치하지 않은
보드도 읽을 수 있습니다. HARD-EDGE-TAB은 체인의 양 끝이 보드 가장자리에 놓이고 탭이 보드 바깥쪽을 향할 것을
요구합니다(내부에 패드가 없는 체인, 즉 홈은 보드 안쪽을 향해야 합니다). 플레이서는 다른 단계에 앞서 가장자리에서 벗어난
해당 부품을 찾아, 배치할 수 있는 가장 가까운 직선 가장자리에 올바른 방향으로 놓은 뒤 그대로 둡니다. KiCad에서는 탭 양 끝
사이의 보드 가장자리 구간도 잘라내야 외곽선이 닫힌 것으로 인식합니다. `--split-edge-tabs`를 사용하면 사본에서 이를
처리합니다. 라이브 세션에서 copperlint는 외곽선을 수정하지 않으니, KiCad에서 가장자리를 직접 잘라내세요.
