---
translates: 407f30ded649
---

# KiCad 플러그인과 대시보드

## 리포트 뷰어

`copperlint view REPORT.json`은 저장된 리포트를 copperlint 창에서 엽니다. 동일한 뷰어는 데몬 없이 브라우저에서도
동작합니다. 뷰어를 열고 리포트를 끌어다 놓으면 됩니다. [데모](../demo/index.md)에서 저장소에 포함된 예제 보드로 동작을 확인할 수 있습니다.
뷰어는 지적 사항을 목록으로 보여주며 필터(티어, 룰, 우선순위, 레퍼런스)를 쓸 수 있고, 키보드로 항목을 차례로 넘겨 볼 수 있습니다.

## 라이브 대시보드

`copperlint app [file]`은 copperlint 데몬에 연결된 창을 엽니다. `.kicad_pcb` 파일을 지정하면 해당 보드를 오프라인으로 열고
(`--intent`와 `--fab` 선택 가능), KiCad가 실행 중이면 라이브 세션(점수, 지적 사항, 단계 이력, 오버레이, 잠금, 트랜잭션)을
보여줍니다. 페이지는 일회성 실행 URL로 로그인하므로 URL에 장기 시크릿이 남지 않습니다. `--print-url`은 브라우저를 열지
않고 새 URL을 출력합니다.

## KiCad 플러그인

```bash
copperlint install-plugin [--dest DEST] [--kicad-version VERSION] [--print-dir]
```

이 명령은 플러그인을 KiCad의 사용자별 플러그인 폴더에 복사하고 copperlint를 시작하는 방법을 기록합니다. 플러그인은 PCB 편집기
툴바에 다음 액션을 추가합니다.

| 액션 | 설명 |
| --- | --- |
| copperlint: start session | 실행 중인 KiCad에 copperlint를 연결하고 창을 엽니다. |
| copperlint: lint now | 보드를 다시 읽고 모든 배치 룰을 실행합니다. |
| show window | 실행 중인 세션의 copperlint 창을 엽니다. |
| clear overlays | copperlint가 보드에 그린 마커 도형을 제거합니다. |

오버레이는 IPC API를 통해 사용자가 선택한 레이어에 그려지며 언제든 제거할 수 있습니다. copperlint는 레이어를 활성화·비활성화하거나
이름을 변경하지 않습니다. 보드 변경은 KiCad 커밋으로 처리되므로 실행 취소(Undo)가 평소처럼 동작하고, HARD 위반 건수를 늘리는
단계는 롤백됩니다.
