---
translates: 0132d4de4797
---

# 플레이서 에이전트

copperlint는 [계획과 배치를 분리](../philosophy.md)합니다. 플래너가 보드에 무엇이 필요한지 정해 승인된 설계 의도로 남기고,
플레이서는 린트 리포트가 나아질 때까지 부품만 옮깁니다. 플레이서에는 자체 판단이 필요 없으므로 [결정론적 플레이서](placer.md),
코딩 에이전트, 작은 로컬 모델 중 무엇이든 맡을 수 있습니다. 이 페이지는 뒤의 두 가지를 다룹니다. Claude Code용
**copperlint-placer** 스킬, 그리고 더 저렴한 모델이나 로컬 모델이 제한된 선택지로 같은 일을 하게 하는 하네스
`copperlint agent-place`입니다.

두 방식 모두 같은 [데몬과 MCP 도구](daemon-mcp.md)를 거치므로, 모든 단계는 미리보기를 거치고 KiCad에서 되돌릴 수 있으며
같은 리포트로 판정됩니다.

## 스킬을 쓰는 Claude Code

저장소에는 `skills/copperlint-placer/SKILL.md`에 스킬이 들어 있습니다. 이 스킬은 작업 루프를 가르칩니다. 세션에 연결하고,
리포트를 고칠 수 있는 것부터 읽고, 미리보기를 한 뒤, `expected_state_hash`와 함께 적용하고, 단계를 트랜잭션으로 묶고, 많은
부품이 멀리 벗어나 있으면 플레이서(`run_placer`)를 실행하고, 분명한 기준에 따라 멈추고, 결과를 보고합니다. 또한 이전 에이전트
실행에서 시간을 가장 많이 잡아먹은 함정도 정리해 둡니다.

```bash
# once: give Claude Code the tools and the skill
claude mcp add copperlint -- copperlint mcp-stdio
mkdir -p ~/.claude/skills && cp -r skills/copperlint-placer ~/.claude/skills/
```

그다음 예를 들어 이렇게 요청하세요. "Place the decoupling caps and clear the HARD findings on this board; the intent is
approved." 스킬은 설계 의도, 잠금, 라우팅을 수정하지 않으며 사용자의 보드 파일에 직접 쓰지 않습니다. 라이브 변경은 되돌릴 수 있는
KiCad 커밋이고, 오프라인 세션은 별도 사본에 씁니다.

## `agent-place`로 쓰는 로컬 또는 저렴한 모델

```bash
copperlint agent-place BOARD -o COPY [--hybrid] [--provider none|openai|anthropic] [--model NAME]
                       [--endpoint URL] [--api-key-env NAME] [--max-turns N] [--max-tokens N] [--wall-s S]
copperlint agent-place --session s1 [--provider ...]     # attach to a live (or offline) session
```

모델은 좌표를 직접 만들지 않으며, 잘못 사용할 수 있는 도구도 보지 못합니다. 하네스는 매 턴 리포트를 읽고 모델에게 간결한 상태를
보여 줍니다. 점수 키와, copperlint가 직접 나열한 수정안이 붙은 상위 수정 가능 지적 사항입니다.

```text
Turn 1 of 20. Score: HARD 6 (161.6 mm), SOFT 293.549. Lower is better.
Fixes:
[0] GROUP HARD HARD-OUTLINE 161.6 | move_inward C1 dx_mm=-28.501,dy_mm=0.0; move_inward C9 ...; +2 more
[1] HARD HARD-OUTLINE 28.5 | C1 pad copper extends 28.5 mm beyond the board edge. | move_inward C1 ...
[7] SOFT PROX-CRIT 134.425 | Put load cap C2 beside Y1 on the same side ... | place_adjacent C2 target_ref=Y1,...
Reply with {"choose": [indices]} or {"choose": "stop"}.
```

모델은 수정안 번호 하나, 짧은 목록(최대 세 개이며, 같은 부품을 옮기는 둘은 안 됨), 또는 `stop`으로 답합니다. 그 밖의 답은
이유와 함께 한두 번 돌려보내고, 그래도 안 되면 실행을 끝냅니다. 나머지는 하네스가 처리합니다.

1. 선택된 수정안을 미리 봅니다. 점수 키가 나아질 때만 단계를 적용하며, 비교 순서는 HARD 개수, HARD 크기, SOFT 비용입니다.
   HARD를 늘리는 단계는 항상 거부됩니다.
2. 방금 읽은 `state_hash`로 트랜잭션 안에서 단계를 적용하고 결과를 다시 확인하며, 결과가 미리보기에서 예상한 만큼 나아지지
   않았다면 롤백합니다.
3. 거부된 수정안은 어떤 단계가 적용되기 전까지 다시 제시되지 않으며, 연속으로 네 번 거부되면 실행을 멈춥니다.

모델이 `stop`이라고 답할 때, 남은 수정안이 없을 때(`--min-cost`(기본 1.0) 미만의 SOFT 지적 사항은 제시하지 않습니다), 또는 예산에
도달했을 때도 멈춥니다. 예산은 `--max-turns`(20), `--max-tokens`(60000, 입력과 출력의 합), `--wall-s`(600)입니다. HARD 지적 사항이
남아 있으면 종료 코드는 1, 아니면 0입니다.

### 공급자와 설정

| 공급자 | 통신 형식 | 용도 |
| --- | --- | --- |
| `none` (별칭 `mock`) | 네트워크 없음, 항상 수정안 0을 고름 | 테스트, 그리고 실제 모델이 넘어야 하는 기준선 |
| `openai` | OpenAI 호환 `POST {endpoint}/chat/completions` | Ollama, LM Studio, vLLM, OpenAI |
| `anthropic` | Anthropic Messages `POST {endpoint}/v1/messages` | Claude 모델 |

플래그가 환경 변수보다 우선합니다. API 키는 플래그 값이나 파일 항목이 될 수 없으며, 키를 담은 환경 변수의 **이름**만 지정합니다.

| 플래그 | 변수 | 기본값 |
| --- | --- | --- |
| `--provider` | `COPPERLINT_AGENT_PROVIDER` | `none` |
| `--endpoint` | `COPPERLINT_AGENT_ENDPOINT` | `http://127.0.0.1:11434/v1` (openai), `https://api.anthropic.com` (anthropic) |
| `--model` | `COPPERLINT_AGENT_MODEL` | 실제 공급자에는 필수 |
| `--api-key-env` | `COPPERLINT_AGENT_API_KEY_ENV` | openai는 없음, anthropic은 `ANTHROPIC_API_KEY` |

[Ollama](https://ollama.com)로 `ollama pull qwen2.5:14b-instruct`를 한 뒤의 예시입니다.

```bash
export COPPERLINT_AGENT_PROVIDER=openai
export COPPERLINT_AGENT_ENDPOINT=http://127.0.0.1:11434/v1
export COPPERLINT_AGENT_MODEL=qwen2.5:14b-instruct
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --max-turns 15
```

LM Studio는 `http://127.0.0.1:1234/v1`이고, vLLM 서버는 지정한 `--port`에 `/v1`을 붙인 주소입니다. 추론 출력이 긴 모델은
`--max-tokens`를 올려야 할 수 있습니다. 요청은 스트리밍하지 않으며, OpenAI 호환 요청은 temperature 0을 사용합니다.

### 하이브리드 모드

```bash
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --hybrid --place-mode scratch --seed 1
```

`--hybrid`는 먼저 결정론적 플레이서를 실행하고(`copperlint place`와 같은 코드이며, 결과는 `COPY.place.json`에 저장됩니다),
그 결과를 세션으로 열어 남은 부분을 모델이 다듬게 합니다. 보드가 아직 배치와 거리가 멀 때 쓰세요. 솔버가 많은 부품을 적은 비용으로
옮기고, 모델은 몇 가지 선택만 하면 됩니다. `--place-mode`, `--seed`, `--place-budget`으로 플레이서를 설정합니다. 하이브리드에는
오프라인 `BOARD`가 필요합니다.

### 무엇이 어디로 전송되는가

| 데이터 | 전송처 | 비고 |
| --- | --- | --- |
| 보드 파일, 설계 의도, 린트 리포트 | 로컬 데몬(`127.0.0.1`) | 모든 copperlint 도구와 같음 |
| 모델에 보여 주는 상태(점수, 룰 이름, 부품 레퍼런스, 힌트, 수정안 텍스트) | 사용자가 설정한 엔드포인트**에만** | 실행 전에 stderr에 출력되며, 원격 엔드포인트는 https여야 함 |
| API 키 | 엔드포인트(요청 헤더로) | 지정한 변수에서 읽으며, 기록하거나 파일에 쓰지 않음 |
| 출력 | `COPY`와 그 옆의 로그 | 원본 보드는 쓰지 않으며, 라이브 세션은 KiCad 커밋으로만 바뀜 |

보드 파일과 넷리스트는 전송되지 않습니다. 모델이 보는 것은 보드가 아니라 번호가 붙은 수정안 목록입니다. `--provider none`이면
아무것도 컴퓨터 밖으로 나가지 않습니다.

### 로그 읽기

매 실행은 사본 옆에 JSON lines 로그를 씁니다(`COPY.agent.jsonl`, 또는 `--log PATH`. 라이브 세션의 기본값은 현재 폴더의
`copperlint-agent-place.jsonl`). 이것이 "무엇을 보냈는가"의 기록입니다.

| 레코드 | 필드 |
| --- | --- |
| `run` (처음) | 공급자, 모델, 엔드포인트, 모드, 하이브리드 여부, 예산 |
| `turn` (모델 호출마다 하나) | `turn`, `state_hash`, `score`, `options`(제시한 수정안 수), `sent`(요청: URL, 헤더 이름, 정확한 JSON 본문), `reply`(모델의 텍스트), `tokens`, `picks`, `outcome`, 단계가 있으면 `preview`와 `after` 점수 |
| `end` (마지막) | 중단 이유, 턴 수, 적용·거부된 단계 수, 사용할 수 없던 응답 수, 토큰, 소요 시간, 시작·종료 점수, `solver`(하이브리드) |

`outcome`은 `applied`, `rejected`(`why` 포함), `invalid`(응답을 사용할 수 없음), `stop`, `provider_error` 중 하나입니다. 로그를 간단히 요약하려면
다음과 같이 실행합니다.

```bash
python -c "import json,sys; [print(r['turn'], r['outcome'], r.get('why','')) for r in map(json.loads, open(sys.argv[1])) if r['kind']=='turn']" my.agent.kicad_pcb.agent.jsonl
```

로그에는 보드의 부품 레퍼런스와 룰 텍스트가 들어 있습니다. 로그는 사용자의 디스크에만 남으며, 다 쓴 뒤에는 지우세요.

## 방식 비교

`scripts/bench_placer_arms.py`는 커밋된 보드와 그 변형본(작은 부품을 외곽선 밖으로 옮긴 것)에서 세 가지 방식을 실행합니다. 솔버
단독, 루프 단독, 하이브리드입니다. 점수 키, 단계, 턴, 토큰, 소요 시간을 `bench/results/local/placer_arms.jsonl`(git 무시 대상)에
기록하고 표를 출력합니다. 기본 공급자는 `none`이라 오프라인으로 실행되며, 루프 방식은 "항상 수정안 0" 기준선이 됩니다. 모델을
시험하려면 플래그를 명시하세요.

```bash
python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct
```

같은 보드와 같은 점수 키에서 그 기준선을 넘어야만 그 모델을 쓸 가치가 있습니다.

## 관련 문서

- [copperlint를 만든 이유](../philosophy.md): 플래너와 플레이서의 분리.
- [플레이서](placer.md): 결정론적 플레이서.
- [데몬과 MCP](daemon-mcp.md): 두 방식이 쓰는 도구.
