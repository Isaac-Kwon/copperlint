---
translates: 99e7c0675a2f
---

# 성능과 네이티브 모듈

copperlint는 순수 Python이며 다른 것은 필요하지 않습니다. 선택 사항인 Rust 모듈 `copperlint-native`는 핫 루프를 더 빠르게 실행합니다. 모든 커널은 Python 코드를 기준 구현으로 유지합니다. 모듈을 사용하든, 사용하지 않든, `COPPERLINT_NO_NATIVE=1`을 설정하든 린트 리포트는 바이트 단위로 동일하고 플레이서의 이동도 동일합니다.

## Rust에서 실행되는 부분

| 커널 | 사용처 | 대체하는 것 |
| --- | --- | --- |
| S-expression 파서 | `.kicad_pcb`를 읽는 모든 명령 | 정규식 토크나이저 |
| 사이트 박스 필터 | 플레이서의 적법화(legalise) 탐색 | 후보 자세마다 numpy 박스 테스트 한 번 대신, 자세 링 하나당 호출 한 번 |
| 링 쿼리 | 구리 그래프 룰(리턴 패스, 패드 내 비아, 가드 및 웹(web) 룰) | 존 외곽선의 점-다각형 포함 판정과 박스 내 에지 판정. 큰 외곽선에는 구간 트리 사용 |
| 다각형 겹침, 침투, 간격, 박스 브로드페이즈(broadphase) | HARD-OVERLAP과 기하 헬퍼 | Python의 정확한 정수 기하 |
| 할당(헝가리안 알고리즘) | PROX-DECAP | Python 할당 |
| 점과 패드 박스의 고정소수점 회전 | 패드와 코트야드 배치 전반 | 점마다 numpy와 Python 정수 코드 |

모두 Python 코드와 동일한 반올림 규칙을 따르는 정수 연산을 사용합니다. 커널이 다루지 않는 입력(약 1 m를 넘는 좌표, 볼록하지 않은 코트야드 조각, 128비트로 표현할 수 없는 수)은 거부되고 Python 코드가 대신 처리하므로, 어느 쪽이 실행되든 결과는 달라지지 않습니다.

## 속도

일반적인 성능 향상 수치입니다. Windows 머신 한 대, CPython 3.12 기준이며(여러 번 실행한 중 최단 시간, 보드에 따라 달라집니다):

| 작업 | Python | 네이티브 모듈 사용 시 |
| --- | --- | --- |
| 테스트 코퍼스 보드 파일 파싱 | 1.5 s | 0.4 s (4x) |
| 전체 린트, 부품 40~800개 보드 16장 | 6.6 s | 4.2 s (1.6x) |
| 플레이서, 부품 300개, 후보 3000개 | 20.4 s | 7.4 s (2.8x; 할당 커널만으로 1.9x) |

넓은 룰 영역과 긴 배선 넷은 성능 향상 폭이 더 크고, 작은 보드는 덜합니다. 작은 린트의 시간 대부분은 Python을 시작하는 데 쓰이기 때문입니다. `bench/solver/native_speedup.py`로 이 수치를 직접 측정해 볼 수 있습니다.

## 모듈 설치

릴리스에는 플랫폼별 wheel이 하나씩 첨부됩니다(Windows x64, macOS Intel과 Apple silicon, Linux x86_64). 각각 Python 3.11 이상용입니다. 사용 중인 플랫폼의 wheel을 copperlint와 같은 환경에 설치하세요.

```bash
pip install --no-deps copperlint_native-<version>-cp311-abi3-<platform>.whl
python -c "from copperlint import _native; print(_native.NATIVE is not None)"
```

직접 빌드하려면 Rust와 maturin이 필요합니다. 프로젝트의 가상 환경에서 `maturin develop --release -m native/copperlint-native/Cargo.toml`을 실행하세요. 다른 버전의 커널로 빌드된 모듈은 무시됩니다. `COPPERLINT_NO_NATIVE=1`로 끌 수 있습니다.
