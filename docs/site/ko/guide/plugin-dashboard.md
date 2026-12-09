---
translates: 1fd5b023467e
---

# KiCad 플러그인과 대시보드

## 리포트 뷰어

`copperlint view REPORT.json`은 저장된 리포트를 copperlint 창에서 엽니다. 동일한 뷰어는 데몬 없이 브라우저에서도
동작합니다. 뷰어를 열고 리포트를 끌어다 놓으면 됩니다. [데모](../demo/index.md)에서 저장소에 포함된 예제 보드로 동작을 확인할 수 있습니다.
뷰어는 지적 사항을 목록으로 보여주며 필터(티어, 룰, 우선순위, 레퍼런스)를 쓸 수 있고, 키보드로 항목을 차례로 넘겨 볼 수 있습니다.

## 라이브 대시보드

`copperlint app [file]`은 copperlint 데몬에 연결된 창을 엽니다. `.kicad_pcb` 파일을 지정하면 해당 보드를 오프라인으로 열고
(`--intent`와 `--fab` 선택 가능), KiCad가 실행 중이면 라이브 세션(점수, 지적 사항, 단계 이력, 오버레이, 잠금, 트랜잭션)을
보여줍니다. 데몬이 한 번만, 약 20초 동안 유효한 일회용 링크로 브라우저에 페이지를 직접 엽니다. 그래서 오래 유지되는
비밀 값도, 링크 자체도 명령 출력에 나오지 않습니다. 다른 브라우저로 로그인하려면 열려 있는 창에서 **Logins**의
*Link for another browser*를 쓰거나, 데몬을 `copperlint serve --launch-url-on-console`로 실행하세요
([데몬과 MCP](daemon-mcp.md)의 '보안' 섹션 참고).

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

오버레이는 IPC API를 통해 사용자가 선택한 레이어에 그려지며(선택하지 않으면 창이 켜져 있는 첫 `User.N` 또는 `Eco1.User`를 제안하고, 어느 것을
썼는지 알려 줍니다) 언제든 제거할 수 있습니다. copperlint는 레이어를 활성화·비활성화하거나 이름을 변경하지 않습니다.
오버레이는 일반 보드 항목이라 보드를 저장하면 함께 저장됩니다. 마커가 있는 동안 창에 안내가 나오고 *start session*과 *show window*가 경고 상자를
띄우므로, 저장하기 전에 지우세요. 창이 보이는 동안에는 부품, 트랙, 비아, 존, 외곽선, 네트를 편집한 뒤 자동으로 다시 린트합니다. 보이는 오버레이는
Controls 탭의 *Redraw overlays after my edits*를 켠 경우에만 편집 뒤 다시 그려집니다(다시 그릴 때마다 실행 취소 항목이 하나 늘어납니다). Flow 탭은 회로도에서 배치 완료까지 중 보드가 어느 단계에 있는지 보여 주고([회로도에서 배치까지](flow.md)), 헤더 아래 줄에 다음 단계가 표시됩니다. 이 탭의 버튼으로 사용자가 수행해야 하는 단계를 터미널 없이 진행할 수 있습니다. 팹 프로파일 선택, 데이터시트
추가, 계획 가져오기, 계획 검토와 승인입니다. Agents 탭은 Claude Code를 copperlint에 연결하고 스킬을 설치합니다. 보드 변경은 KiCad 커밋으로 처리되므로 실행 취소(Undo)가 평소처럼 동작하고, HARD 위반 건수를 늘리는
단계는 롤백됩니다.
