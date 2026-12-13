---
translates: b127d9bed565
---

# KiCad 커스텀 룰 (`.kicad_dru`)

```bash
copperlint dru BOARD [--intent INTENT] [--fab FAB] [--copper-oz OZ] [--delta-t C]
                [--write | --in-place | --out OUT] [--force-block] [--check] [--quiet]
```

승인된 설계 의도(intent)와 fab 프로파일을 KiCad 커스텀 디자인 룰로 컴파일해, 엔지니어가 승인한 내용을 KiCad 자체 DRC가
강제하게 합니다. 기본적으로 관리 블록(managed block)을 출력합니다.

- `--write`는 보드와 같은 폴더에 `<보드 이름>.copperlint.kicad_dru`를 씁니다.
- `--in-place`는 백업 후 `<보드 이름>.kicad_dru`의 copperlint 마커 사이만 수정합니다. 마커 밖의 텍스트는 건드리지
  않으며, 손으로 고친 블록은 `--force-block`을 지정하지 않는 한 유지됩니다.
- `--out OUT`은 다른 위치에 룰 파일을 씁니다(파일이 있으면 마커 기준으로 병합).
- `--check`는 룰과 카나리(canary) 룰을 넣은 임시 사본에 `kicad-cli pcb drc`를 실행해 KiCad가 파일 전체를 읽었는지
  알려줍니다(`kicad-cli`는 구문 오류가 있는 룰 파일을 조용히 버립니다).

승인된 net class에 `voltage_v`가 있으면, 블록에 IPC-2221B 간격 표에 따른 넷 사이의 전압별 클리어런스도 들어갑니다. 내층, 그리고 코팅이 없는 외층 또는 승인된 `HV-SPACE` 룰 파라미터에 정한 코팅의 외층 값을 씁니다. HV-SPACE 린트 룰도 같은 표를 씁니다. 기능상의 간격이며, 안전 규격의 연면 거리나 공간 거리가 아닙니다.

`--copper-oz`와 `--delta-t`는 전류에서 도출하는 선폭에 쓰는 동박 두께와 온도 상승을 정합니다.
`.kicad_pcb`와 `.kicad_pro` 파일은 절대 수정하지 않습니다. 종료 코드: `0` 정상, `1` 검사 결과 룰이 로드되지 않음,
`2` 사용법 또는 입력 오류.
