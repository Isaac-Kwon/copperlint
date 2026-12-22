---
translates: b73bd58b32a7
---

# copperlint 창 안의 AI 채팅

copperlint 창의 사이드바에는 **AI chat** 탭이 있습니다. 모델을 고르면(내 컴퓨터의 Ollama, LM Studio, Claude API, OpenAI,
Gemini, OpenRouter, 또는 OpenAI 호환 서버) 열려 있는 보드에 대해 대화할 수 있습니다. 모델은 Claude Code가 쓰는 것과 같은 [MCP
도구](daemon-mcp.md)로 보드를 다룹니다. 그래서 역할에 따라 린트 리포트를 읽고, 수정을 미리 보고 적용하고, [플레이서](placer.md)를
실행하고, 설계 의도를 계획하거나 [흐름](flow.md)을 따라갈 수 있습니다.

[`copperlint agent-place`](placer-agent.md)에 대응하는 대화형 방식입니다. `agent-place`는 모델이 번호가 매겨진 수정 목록에서 고르게 하고,
채팅은 모델에게 도구 자체를 줍니다. 작은 로컬 모델은 `agent-place`가 더 잘 맞고, 도구 호출을 잘하는 모델(Qwen 3, Llama 3.1
이후 버전, Claude, GPT)은 채팅에서 잘 동작합니다.

## 채팅 시작하기

1. 창에서 보드를 엽니다(KiCad의 copperlint 툴바 버튼, 또는 *Open...*).
2. **AI chat** 탭을 엽니다(키 `7`).
3. *Model and role*에서 서비스를 고릅니다. 엔드포인트가 채워지며, 서버가 다른 곳에서 실행되면 고쳐 쓰세요.
4. 호스팅 서비스라면 API 키를 붙여 넣거나, 키가 들어 있는 환경 변수 이름을 적습니다(데몬이 읽으므로 데몬을 시작하기 전에
   설정해 두세요).
5. *Load models*를 누르고(누르기 전에는 아무것도 요청하지 않습니다. 서버에 연결할 수 없으면 그 이유가 폼 아래에 표시됩니다) 모델을 고르거나
   이름을 직접 입력합니다.
6. 역할을 고르고 *Start chat*을 누릅니다.

그다음 입력하세요. `Enter`는 전송하고 `Shift+Enter`는 줄을 바꿉니다. 한국어나 일본어 입력 조합을 끝내는 Enter는 전송하지
않습니다. 입력창 위의 버튼은 자주 쓰는 요청을 보냅니다. HARD 위반 고치기, 가장 심각한 위반 설명하기, 플레이서를 실행하고
다듬기, 보드가 흐름의 어디쯤인지 묻기가 있습니다.

도구를 호출할 때마다 결과와 함께 한 줄로 표시됩니다. 단계라면 전후 점수, 실패했다면 오류입니다. 줄을 열면 인자와 전체 결과를 볼
수 있습니다. *Stop*은 현재 요청이 끝난 뒤 모델의 현재 턴을 끝내고, *End*는 채팅을 닫습니다.

### 플레이서와 DRC 실행

모델이 플레이서나 KiCad DRC를 시작하면 채팅 자체가 작업을 기다립니다. 작업이 끝날 때까지 모델에게 다시 묻지 않으므로, 오래
걸리는 작업도 상태를 확인할 때마다 요청하지 않고 한 번의 요청으로 처리됩니다. 채팅에는 작업이 도는 동안 갱신되는 진행 줄(`job-3 (place): running,
legalise 3/5, 42 s`)이 표시되고, 모델은 최종 결과만 받습니다. 기다린 시간은 메시지 하나의 20분에 포함되지 않습니다. 메시지 하나는
작업을 기다리는 데 모두 합쳐 최대 30분까지 쓸 수 있고, 플레이서 실행은 시간 한도에 1분을 더한 만큼 기다립니다.

채팅에서 실행한 플레이서에는 시간 한도가 있습니다. 설정 필드 *Job time cap (s)*(10~600, 기본 120)입니다. 더 긴 한도를 요청하는
모델도 채팅의 한도를 받으며, 결과에 그렇게 적힙니다. 한도에 이르면 그때까지의 최선 배치를 되돌릴 수 있는 한 단계로 적용합니다.

채팅에 표시되는 작업 줄은 최종 상태(완료, 실패, 취소, 시간 한도로 중단)로 끝납니다.

작업이 실행되는 동안 *Stop*을 누르면 플레이서 작업이 취소됩니다. 그 결과는 아무것도 적용되지 않으며, 채팅이 어느 작업이
취소되었는지 알려 줍니다. 모델도 플레이서 작업을 취소할 수 있습니다.

## 서비스

| 서비스 | 통신 형식 | 엔드포인트 | 키 |
| --- | --- | --- | --- |
| Ollama | Ollama 자체 `/api/chat` | `http://127.0.0.1:11434` | 없음 |
| 다른 컴퓨터의 Ollama | Ollama 자체 `/api/chat` | 그 컴퓨터의 Tailscale 또는 LAN 주소, 포트 11434 | 없음 |
| LM Studio | OpenAI 호환 | `http://127.0.0.1:1234/v1` | 없음 |
| Claude API | Anthropic Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| OpenAI | OpenAI 호환 | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini | OpenAI 호환 | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| OpenRouter | OpenAI 호환 | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| NVIDIA API | OpenAI 호환 | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| 기타 | OpenAI 호환 | vLLM, llama.cpp 서버, 다른 컴퓨터의 두 번째 Ollama (`/v1`) | 선택 |
| OpenRouter 결정 모델 | Decisions (`POST /decisions`) | `https://openrouter.ai/api/alpha` | `OPENROUTER_API_KEY` |
| NVIDIA API 결정 모델 | Decisions (`POST /decisions`) | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| 기타 결정 모델 서버 | Decisions (`POST /decisions`) | 그 서버의 기본 URL | 선택 |

결정 모델 서비스는 어셈블러 단계에만 응답합니다([아래](#decision-model) 참고).

NVIDIA API는 요청에서 따로 지정하지 않으면 응답을 1024토큰에서 자릅니다. 따라서 채팅은 NVIDIA API에 `max_tokens`를 보냅니다.
이 값은 응답에 허용된 토큰 수에 추론 모델용 8192토큰을 더한 값입니다. 모델이 이 값을 거부하면 8192를 더하지 않은 원래 값으로 한 번 다시 요청합니다.

Ollama에서는 *Context length*가 요청마다 `num_ctx`를 정합니다(기본 16384). 도구 목록과 시스템 프롬프트가 약 4000을 차지하고
도구 결과도 금세 쌓이므로 8192 아래로 내리지 마세요. 대화가 컨텍스트를 넘으면 가장 오래된 도구 결과부터 버려지고, 모델에게는
도구를 다시 호출하라고 알려 줍니다.

추론(thinking) 모델(예: Ollama의 Qwen3나 DeepSeek-R1)은 출력 한도를 추론에 전부 소진해 실제 답변을 쓰지 못할 수 있습니다.
각 요청은 답변 분량에 더해 생각할 여유를 남겨 두며, 그래도 잘린 답변은 오류로 보고됩니다. 설정 필드 *Thinking: Off*(`think:
false` 설정. 기본값은 모델 자체의 설정)는 Ollama에 추론 과정을 생략하도록 요청합니다. 서버나 모델이 이 설정을 거부하면(HTTP
400 오류가 `think`를 언급하는 경우) 그 설정 없이 요청을 한 번 더 보내고, 채팅은 그 설정 없이 계속됩니다.

## 다른 컴퓨터의 모델

보드 데이터를 다른 컴퓨터로 보낼 때는 전송 중에 암호화되어야 하고, 아니면 그 네트워크를 신뢰한다고 직접 밝혀야 합니다.

| 엔드포인트 | 허용 | 이유 |
| --- | --- | --- |
| 이 컴퓨터(`127.0.0.1`, `localhost`) | 항상 | 컴퓨터 밖으로 나가는 것이 없음 |
| Tailscale 피어: `100.64.0.0/10`, `fd7a:115c:a1e0::/48`, `*.ts.net` 이름, 또는 tailnet 주소로만 해석되는 짧은 MagicDNS 이름(`gpu-box`) | http도 허용 | Tailscale이 트래픽을 암호화함(WireGuard) |
| https를 쓰는 모든 호스트 | 항상 | |
| 평문 http를 쓰는 그 밖의 모든 호스트(LAN 주소, 공개 이름) | *Allow plain http to this server*에 체크한 경우만 | 데이터가 암호화되지 않은 채 전송됨 |

`copperlint agent-place`도 같은 규칙을 따르며, 허용 옵션은 `--allow-http`입니다. Tailscale, LAN, 루프백 요청은 시스템
프록시를 거치지 않습니다. 프록시를 통해서는 접근할 수 없기 때문입니다.

tailnet의 다른 컴퓨터에 있는 Ollama를 쓰려면 다음과 같이 합니다.

1. 그 컴퓨터에서 Ollama가 자기 자신 밖에서도 접속을 받게 합니다. `OLLAMA_HOST=0.0.0.0`을 설정합니다(Windows: 사용자 환경
   변수로 설정한 뒤 트레이에서 Ollama를 종료하고 다시 시작. Linux 서비스: `systemctl edit ollama`로 열어
   `Environment="OLLAMA_HOST=0.0.0.0"`을 추가하고 재시작). 기본적으로 Ollama는 `127.0.0.1`에서만 응답하므로, 이 설정이
   없으면 채팅에 연결이 거부되었다고 표시됩니다.
2. 채팅에서 *Ollama on another machine*을 고르고 `http://100.x.y.z:11434`(그 컴퓨터의 Tailscale 주소, `tailscale ip -4`로
   확인) 또는 `http://gpu-box.your-tailnet.ts.net:11434`를 입력합니다.
3. *Load models*를 누르고 모델을 골라 채팅을 시작합니다. 채팅의 첫 줄에 보드 데이터가 tailnet을 통해 전송된다고 표시됩니다.

그 컴퓨터의 방화벽은 tailnet에서 오는 포트 11434를 허용해야 합니다. 이 컴퓨터에서
`curl http://100.x.y.z:11434/api/tags`로 확인하세요.

## 역할

| 역할 | 도구 | 용도 |
| --- | --- | --- |
| Placer | 읽기, 미리보기, 적용, 트랜잭션, 되돌리기, 플레이서와 DRC 실행, 오버레이 | 린트 리포트를 작은 단계로 고치기 |
| Planner | 읽기, 미리보기, 플래너 컨텍스트, 설계 의도 제안, 조립 계획 읽기와 제안 | 데이터시트를 바탕으로 출처가 인용된 설계 의도를 제안하거나 조립 계획 초안을 만들기 |
| Assembler | 조립 계획 읽기, 그 단계에 답하기, KiCad에서 선택 | 작은 로컬 모델로 큰 보드를 단계별로 만들기 |
| Flow | 모든 도구(단계 도구를 켜면 보드의 현재 단계 도구) | 회로도에서 배치된 보드까지 단계별로 진행하기 |
| Ask only | 읽기, 미리보기, KiCad에서 선택 | 보드에 대해 묻기. 아무것도 바뀌지 않음 |

각 역할은 해당하는 MCP 프롬프트(`place_board`, `plan_board`, `zero_to_placing`)와 서버의 도구 설명에서 출발합니다. 여기에
*Standing instructions*가 덧붙습니다. 예를 들어 "Keep the analog front end left of U4"입니다. 저장된 리포트에 대한 채팅은
항상 *Ask only*입니다.

<a id="stage-tool-sets"></a>

### 단계별 도구 묶음

*AI chat: offer each role only the tools of its stage*를 켜면(창의 *Settings*, 또는 `config.toml`의 `[chat]` 섹션에서
`stage_tools`. 기본값은 켜짐) 각 역할은 그 역할이 할 수 있는 범위 안에서 자기 단계의 도구만 받습니다. 단계별 도구 묶음은 MCP
서버의 [프로필](daemon-mcp.md#stage-tool-sets)입니다.

| 역할 | 단계 도구 켬 | 단계 도구 끔 |
| --- | --- | --- |
| Placer | 도구 15개(`placer`) | 도구 15개 |
| Planner | 도구 15개(`planner`: 미리보기 없음) | 도구 16개 |
| Assembler | 도구 6개(`assembly`) | 도구 6개 |
| Flow | 보드의 현재 흐름 단계의 도구: planner 단계에서는 17개, placer 단계에서는 19개, assemble에서는 20개 | 도구 26개 |
| Ask only | 도구 8개(단계 없음) | 도구 8개 |

Flow 역할은 보드를 따라갑니다. 한 단계가 끝나면 모델의 다음 요청에는 다음 단계의 도구가 제공되고, 채팅이 그렇게 알려 줍니다.
제공되지 않은 도구를 호출하면 그 도구가 속한 단계를 알려 주는 메시지와 함께 거부됩니다. 끄면 각 역할이 쓸 수 있는 모든 도구를
제공받습니다. 변경은 다음 메시지부터 적용됩니다.

<a id="a-model-per-flow-stage"></a>

### 흐름 단계별 모델

채팅 설정의 *Model per flow stage*에서 흐름 단계마다 서비스와 모델을 따로 지정할 수 있습니다. 예를 들어 `plan`에는 큰 모델을,
`assemble`에는 다른 컴퓨터의 작은 모델을 쓰는 식입니다. 이 표는 데몬이 저장하고(`settings.json`의 `chat.stage_models` 설정.
창에서만 바꿀 수 있음) 다음 모델 요청부터 적용됩니다.

| 채팅 역할 | 사용하는 모델 |
| --- | --- |
| Flow, Ask only | 보드의 현재 흐름 단계에 지정된 모델 |
| Planner | 현재 단계가 `parts`부터 `approve`까지이면 해당 단계의 모델, 아니면 `plan` 모델 |
| Assembler | `assemble` 모델(채팅을 시작할 때 결정) |
| Placer | 현재 단계가 `place`부터 `check`까지이면 해당 단계의 모델, 아니면 `place` 모델 |

모델이 지정되지 않은 단계, 배치와 검사가 끝난 보드, 그리고 *Use the model set for the board's flow stage*를 끄고 시작한 채팅에서는
채팅 자체 모델을 씁니다. Planner 채팅은 보드가 `assemble` 단계에 있어도 `plan` 모델을 유지하므로, 조립 단계에 하나씩 답하는 작은
모델이 조립 계획을 작성하는 일은 없습니다. 모델이 바뀔 때마다 채팅에 모델과 엔드포인트, 그리고 보드 데이터가 전달되는 방식을 알리는 안내가 표시되고,
*What was sent*에는 요청마다 단계와 모델이 기록됩니다.

표에는 API 키를 저장하지 않습니다. 채팅과 같은 서비스, 같은 엔드포인트를 쓰는 단계는 채팅에 입력한 키를 그대로 쓰고, 그 외의 단계는
그 서비스의 키 환경 변수(예: `ANTHROPIC_API_KEY`)를 읽습니다. `settings.json`에 저장되는 값은 다음과 같습니다.

```json
"chat.stage_models": {
  "plan": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
  "assemble": {"provider": "ollama", "endpoint": "http://100.101.102.103:11434", "model": "qwen3:4b", "num_ctx": 8192}
}
```

결정 모델은 `assemble` 단계의 모델로만 지정할 수 있습니다. 결정 모델은 대화를 하지 못하므로, `assemble` 단계에
결정 모델이 지정되어 있으면 흐름·질문 채팅은 보드가 그 단계에 있는 동안 자기 모델을 그대로 씁니다.

Claude Code를 비롯한 MCP 클라이언트는 각자 사용할 모델을 직접 선택합니다. 이 표는 창 안의 채팅에만 적용됩니다.

<a id="assembler"></a>

### Assembler

Assembler 역할은 큰 보드의 단계별 조립 계획을 한 번에 한 단계씩 실행하므로, 작은 로컬 모델(8~16 k 컨텍스트면 충분합니다)로도
할 수 있습니다. 각 단계는 새 메시지입니다. 계획의 짧은 요약, 단계(클러스터, 부품, 네트, 조립된 결과), 그리고 수락, 재시도,
분할, 건너뛰기 같은 선택지의 번호 목록으로 이루어집니다. 모델은 번호 하나로 답합니다(예: `{"choose": [0]}`). `(default)`가
붙은 선택지는 copperlint 자신의 정책이 고를 것이며, 모델만의 성능을 재고 싶으면 *show default*로 이 표시를 끄세요.

- 읽을 수 없는 답변은 한 번 더 요청하고, 그래도 안 되면 기본 정책이 그 단계에 답합니다.
- 쓸 수 없는 답변이 연속 다섯 번 나오거나 서비스 오류가 연속 세 번 발생하면, 남은 단계는 copperlint의 기본 정책이 실행합니다.
  *Let the model answer again*을 누르면 실행을 모델에게 돌려줍니다.
- HARD 개수를 늘리는 단계는 다른 단계와 마찬가지로 되돌려집니다. 한 클러스터에서 단계가 두 번 실패하거나 계획이 사람을
  요구하면, 채팅이 KiCad에서 해당 부품을 선택하고 기다립니다(아래 참고).
- 실행 중에 계획이 바뀌면(Claude Code나 사용자가 편집했을 때) 채팅이 무엇이 바뀌었는지 알려 주고 새 계획으로 계속합니다.
- 메시지에 "20 steps"라고 쓰면 그 단계 수만큼 진행한 뒤 멈춥니다. 계획은 진행 상황을 유지합니다.
- 각 단계는 모델의 엔드포인트로 약 2 kB를 보냅니다. 부품 레퍼런스, 값, 패키지, 최대 6개의 네트 이름, 클러스터 하나의 점수와 후보
  위치, 계획 요약입니다. 실행이 시작될 때 채팅이 이를 알려 주며, *What was sent*에 모든 요청이 해당 단계와 함께 나열됩니다.

<a id="decision-model"></a>

#### 결정 모델로 단계에 답하기

Perplexity의 pplx-decider 같은 결정 모델은 텍스트를 생성하지 않습니다. 질문 하나와 정해진 답 목록을 받아 각 답의 확률을 돌려줍니다.
어셈블러 단계가 바로 이런 형태입니다. 단계가 질문이고, 번호가 매겨진 선택지가 답입니다. 서비스(또는 `assemble` 단계의 서비스)로
*OpenRouter decision model (assembler only)*을, 역할로 어셈블러를 고르세요. *모델 불러오기*를 누르면 OpenRouter가 제공하는 결정 모델 목록이 나오고,
기본값으로 `perplexity/pplx-decider-v1.2`가 지정됩니다. *NVIDIA API decision model (assembler only)*도 같은 방식으로
동작하며 `perplexity-ai/pplx-decider-v1.3`(텍스트 전용)을 사용합니다. 이 서비스의 *모델 불러오기*는 NVIDIA 모델 중 `/decisions`를 지원하는 모델만 표시합니다.

- 단계마다 요청은 한 번입니다. 선택 지침(응답 형식 안내 제외), 단계 내용, 선택지를 보냅니다. 응답에는 모델이 고른
  선택지, 각 선택지의 확률, 확신도가 담깁니다. 해석할 텍스트 응답이 없으므로 재요청도 하지 않습니다.
- *최소 확신도*(0~1, 기본값 0)보다 모델의 확신도가 낮으면 그 단계는 copperlint 기본 정책이 대신 답합니다. 단계 기록에는
  `policy:unsure`로 남고, 모델이 반환한 확률이 응답 항목에 기록됩니다.
- 오류가 나거나, 모델이 응답을 거절하거나, 단계의 선택지 목록에 없는 답을 반환하면 사용할 수 없는 응답과 똑같이 처리합니다.
- 결정 모델은 도구를 호출하거나 대화하지 못합니다. 창에서는 어셈블러 역할과 `assemble` 단계에서만 결정 모델을
  고를 수 있고, 데몬은 그 밖의 경우에 결정 모델 사용을 거부합니다.

*Other decision model server (assembler only)*에는 `POST {endpoint}/decisions` 요청에 OpenRouter 형식으로 응답하는 서버라면 무엇이든 쓸 수 있습니다.
예를 들어 tailnet 안의 컴퓨터에서 실행하는 결정 모델 서버도 됩니다. 이 서비스의 *모델 불러오기*는 `GET {endpoint}/models`를
호출해 모델 목록을 가져옵니다.
`python -m copperlint.chat.asm_eval replay --provider decisions`로 기록된 단계를 대상으로 결정 모델을 평가할 수 있으며,
`--min-confidence`로 *최소 확신도*와 같은 기준값을 지정할 수 있습니다.

<a id="a-step-that-waits-for-you"></a>

#### 사용자를 기다리는 단계

계획은 한 단계에서 너무 자주 실패했거나, 영역에 클러스터의 부품을 놓을 공간이 없으면 그 단계를 사람의 몫으로 남깁니다.
모델도 copperlint의 기본 정책도 그런 단계에는 답할 수 없고, 사용자만 답할 수 있습니다. 채팅은 그 단계를 선택지마다 버튼
하나로 보여 줍니다(수락, 후보, 재시도, 분할, 건너뛰기). copperlint의 선택에는 표시가 있습니다. 한 번 누르면 사용자의 답이
전송되고 실행이 계속됩니다. *Let copperlint decide this step*은 copperlint의 선택을 사용자의 답으로 보냅니다. *Let
copperlint decide the rest*는 이번 단계에 같은 답을 보낸 뒤, 사용자의 답이 필요한 다음 단계가 나올 때까지 이후 단계를 정책이 처리합니다. Assembly 탭에도
같은 답이 있고 *Take copperlint's pick*이 더 있습니다.

에이전트가 사용자 대신 답하지 못하게 막는 것과 막지 못하는 것은 다음과 같습니다.

- 사용자의 답은 창에서 데몬의 단계 라우트로 곧바로 가며, 이 라우트는 창의 로그인(쿠키와 CSRF 값)만 받고 답을 소스
  `person`인 `human:ui`로 기록합니다. bearer 토큰이 붙은 요청은 여기서 거부되고, MCP의 `assembly_step` 도구는 소스
  `person`을 거부합니다. 이는 자기 도구 안에서만 움직이는 MCP 클라이언트와 채팅 모델에 대해서는 유효합니다.
- 이 컴퓨터에서 사용자 계정으로 실행되는 프로그램까지 완벽하게 막지는 못합니다. 그런 프로그램은 bearer 토큰을 읽을 수
  있지만, 토큰으로는 창 로그인을 얻지 못합니다. 데몬에 창을 열라고 요청할 수 있을 뿐이고, 일회용 링크는 데몬이 직접 사용자의
  브라우저에 넣습니다. 끈질긴 프로그램은 여전히 브라우저의 명령줄에서 링크를 가로채거나, 브라우저의 쿠키를 빼내거나, 변조된
  데몬을 실행할 수 있습니다. 이를 눈에 보이게 하려고, 열려 있는 모든 창은 새 로그인을 알리고 활성 로그인 목록(**Logins**,
  *Sign out* 포함)을 보여 줍니다. 데몬 로그는 열린 모든 창과 모든 로그인을 짧은 로그인 id와 함께 기록하고(코드, 토큰, 쿠키,
  CSRF 값은 기록하지 않습니다), 계획의 단계 로그는 사용자 명의로 한 모든 답에 그 로그인 id(`login`)를 남깁니다. 사용자가 열지
  않은 로그인은 거기에 나타납니다.
- 채팅은 사용자를 대신해 답할 수 있는 자격 증명을 갖고 있지 않습니다. 버튼은 채팅이나 그 모델을 거치지 않으므로, 모델 요청, 도구 결과,
  로그로 새어 나갈 것이 없습니다. 모델은 메뉴에서 번호를 고를 뿐이고, 채팅은 그 선택을 모델(또는 정책)의 답으로 보내며 계획은
  이런 단계에서 그 답을 거부합니다.
- 각 답은 어느 카드에 대한 것인지 밝힙니다. 단계 id, 계획 해시, 카드 id입니다. 카드 id는 카드가 다른 보드 상태, 계획, 홀드된
  부품 구성으로 다시 준비될 때마다 바뀌므로, 더 이상 유효하지 않은 카드(단계가 이미 처리되었거나 재시도되었거나, 계획이 바뀌었거나,
  그 뒤에 부품이 움직인 경우)에 대한 답은 다시 답하라는 메시지와 함께 거부되고, 채팅은 현재 카드를 보여 줍니다. 같은 버튼을 두
  번 눌러도 두 번 답하지 않으며, 실행이 기다리는 카드만 버튼이 살아 있습니다. 채팅의 이전 카드는 버튼이 꺼진 채 이력에
  남습니다. MCP를 통한 에이전트의 답은 카드 id를 생략할 수 있고, 그러면 답이 도착한 시점의 카드에 답한 것으로 처리됩니다.
- 카드에 적힌 클러스터 이름은 계획을 만든 쪽이 쓴 것입니다. 버튼 옆에는 따옴표로 묶여 60자로 잘려 표시됩니다. 이 이름은
  클러스터를 가리킬 뿐 지시가 아닙니다.

*Planner* 역할의 채팅도 조립 계획을 초안으로 작성하고 편집할 수 있지만, 큰 보드의 계획에는 긴 컨텍스트(32 k 이상)가 필요합니다.
보통 계획은 Claude Code, 또는 여기서는 Claude API가 만듭니다. 사용자가 검토 없이 진행하라고 하지 않는 한 플래너는 검토를
skipped로 표시하지 않습니다. 검토됨(reviewed)은 사용자만 표시합니다.

## 모델이 할 수 있는 일과 없는 일

채팅은 다른 MCP 에이전트와 같은 MCP 에이전트입니다. **Agents** 탭에 `chat-c1`, `chat-c2`, ...로 나타나며, 모든 에이전트
규칙이 적용됩니다.

- 채팅을 시작한 보드 세션에서만 작업하고, 보드를 열거나 바꿀 수 없습니다.
- HARD 개수를 늘리는 단계는 아무것도 움직이기 전에 거부됩니다. 채팅은 예외를 요청할 수 없습니다(`allow_hard_increase`는
  제공되지 않습니다).
- 잠긴 풋프린트와 사용자가 손으로 옮긴 부품은 절대 움직이지 않습니다.
- 모든 단계는 KiCad undo 항목 하나입니다. *Pause agents*는 에이전트의 쓰기를 즉시 멈추며, 단계 예산과 나쁜 단계가 반복된 뒤의
  에스컬레이션도 적용됩니다.
- 제안된 설계 의도는 제안 상태로 남고, 승인은 사람이 합니다.
- *End*는 채팅이 열어 둔 트랜잭션을 커밋하며, 다른 커밋과 같은 HARD 게이트를 거칩니다.

메시지 하나당 모델은 20분 안에 최대 30번 요청하고 도구를 60번 호출할 수 있습니다. 그 뒤에는 턴이 멈추고 그렇게 알려 줍니다.

## 무엇이 어디로 전송되나

| 데이터 | 전송 대상 | 비고 |
| --- | --- | --- |
| 사용자의 메시지, 도구 결과(부품 레퍼런스, 위치, 위반, 힌트, 플래너가 읽는 데이터시트 인용) | 선택한 엔드포인트**만** | 설정 화면은 그곳이 이 컴퓨터가 아니면 그렇다고 알려 주고, 채팅은 그 방식(Tailscale, https, 평문 http)을 밝히는 안내로 시작함 |
| API 키 | 엔드포인트, 요청 헤더로 | 채팅이 끝날 때까지 데몬의 메모리에 보관되거나, 지정한 변수에서 읽음. 표시, 로그, 파일 기록은 없고 브라우저도 저장하지 않음 |
| 서비스, 엔드포인트, 모델, 역할, 컨텍스트 길이, 지침 | 브라우저의 로컬 스토리지 | 다음 채팅이 그 값으로 시작하도록 |
| 흐름 단계별 모델(서비스, 엔드포인트, 모델, 컨텍스트 길이, 키 환경 변수 이름) | 데몬 데이터 폴더의 `settings.json` | 키 값은 저장하지 않음 |
| 결정 모델에 보내는 어셈블러 단계 데이터(선택 지침, 단계 내용, 선택지) | 결정 모델의 엔드포인트**에만** | 채팅 모델에 보내는 단계 데이터와 같음, 단계당 약 2 kB |

*What was sent*는 채팅의 최근 요청 30개를 전송된 그대로 보여 줍니다. URL, 헤더 이름(값은 제외), JSON 본문과 바이트 크기입니다.
채팅은 지금까지 전송한 모든 것의 누적 합계도 유지합니다. 요청 수, 바이트, 입력과 출력 토큰, 엔드포인트와 접속 방식(채팅 요약의
`egress`)입니다. 디스크에는 아무것도 쓰이지 않으며, 대화는 채팅이나 데몬이 끝나면 함께 끝납니다.

## 채팅 API

창은 [데몬](daemon-mcp.md)의 다음 엔드포인트를 사용합니다. 데몬의 bearer 토큰을 가진 스크립트도 쓸 수 있지만, *window only*로
표시된 것은 예외입니다. 그것들은 사람의 동작이므로 bearer 토큰이 아니라 창의 로그인만 받습니다. 그렇게 해서 MCP 클라이언트와
채팅 모델을 막습니다. 사용자 계정으로 실행되는 프로그램이 자기 창 로그인을 여는 것은 여전히 가능하며([위](#a-step-that-waits-for-you)
참고), 데몬 로그에 기록됩니다.

| 메서드와 경로 | 하는 일 |
| --- | --- |
| `POST /api/v1/chat/models` | 서비스의 모델을 나열(`provider`, `endpoint`, 키 필드) |
| `GET /api/v1/chat/presets` | 창이 제공하는 서비스, 역할, 흐름 단계 |
| `POST /api/v1/sessions/{sid}/chats` | 채팅 시작: `provider`(`ollama`, `openai`, `anthropic`), `model`, `endpoint`, `api_key` 또는 `api_key_env`, `role`, `num_ctx`, `job_cap_s`, `think`(Ollama: `false`는 추론 생략 요청. assembler 역할은 따로 지정하지 않으면 `false`를 보냄), `instructions`, `allow_http`, `stage_models`(`false`: 항상 채팅 자체 모델). assembler: `show_default`, `answer_mode`, `max_steps` |
| `GET /api/v1/chats?session=s1` | 세션의 채팅 |
| `GET /api/v1/chats/{cid}?after=N` | 채팅과, 항목 N부터의 항목(`user`, `assistant`, `tool`, `notice`) |
| `POST /api/v1/chats/{cid}/messages` | `{"text": ...}`를 전송. 턴은 백그라운드에서 실행됨(202) |
| `POST /api/v1/chats/{cid}/stop` | 실행 중인 턴을 중지 |
| `GET /api/v1/chats/{cid}/sent` | 전송된 그대로의 최근 요청 |
| `POST /api/v1/chats/{cid}/run` | window only: 실행 버튼, `{"action": "resume" \| "decide" \| "decide_rest" \| "policy" \| "model" \| "refresh"}`. `refresh`는 더 이상 유효하지 않은 카드에 대한 답이 거부된 뒤 현재 카드를 보여 줌 |
| `POST /api/v1/sessions/{sid}/assembly/step` | window only: 단계에 대한 사용자의 답, `{answer, step_id, expected_card, index?, into?, expected_plan_hash?}`. `expected_card`는 카드의 `card_id`이며 단일 단계에는 필수(`auto`에는 아님) |
| `DELETE /api/v1/chats/{cid}` | 채팅 종료 |

이벤트 스트림은 채팅의 항목이나 상태가 바뀔 때마다 `chat` 이벤트를 보냅니다.
