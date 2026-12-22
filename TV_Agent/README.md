# TV Agent (Timing Violation Agent)

새 timing report가 지정된 경로에 저장되면 violation을 OpenSTA로 직접 확인하고, 끼어들지 않을지(quiet), 알리기만 할지(notify), 고칠 안을 들고 승인을 요청할지(ask_approval)를 스스로 판단하는 반도체 설계 교육생용 Personal Agent입니다.

팀명: **GGANG**

> **대회 제출작.** 본 산출물은 LangChain KR(랭체인코리아)이 주최하고 AIFactory(인공지능팩토리)가 주관하는 “2026 LangChain Personal Agent Hackathon”에 제출하기 위해 작성했습니다.

| 항목 | 내용 |
|---|---|
| 대회 | [2026 LangChain Personal Agent Hackathon](https://aifactory.space/ko/competitions/9326) |
| 대회 주제 | “내가 매번 묻지 않아도 무엇을 해야 하는지 알아차리고, 실제로 도움이 되는 다음 단계까지 준비할 수 있는가?” |
| 대상 | Timing report 해석이 아직 익숙하지 않은 반도체 설계 교육생 |
| 구현 내용 | report 저장 감지, violation path 진단, ECO(replace_cell, insert_buffer) 계획과 OpenSTA 사전 test, 재합성 test, 승인 후 적용과 수정 내역 |
| 기반 | LangChain Deepagents (Python), Gemini 3.5 Flash-Lite, OpenSTA 3.2.0, Yosys, Nangate45 |

## 개요

Timing report를 처음 보는 교육생에게 Violation은 "무엇을 고쳐야 할지 모르는 숫자 목록"입니다. TV Agent(Timing Violation Agent)는 그 목록을 분석하여 최적의 해결 방법을 추천합니다.

TV Agent(Timing Violation Agent)는 사용자의 컴퓨터에서 지정된 폴더를 감시하다가 새 Timing report가 생기면 동작합니다. 공통 병목 Cell을 찾고, 해결 방안을 OpenSTA로 스스로 돌려 본 후 판단 결과와 근거를 보여줍니다. 설계 변경은 사용자가 승인해야만 실행됩니다.

- 파일 인식: Report 파일이 생기거나 바뀌는지 감지. 이미 처리한 Report와 내용이 같으면 AI를 호출하지 않음
- 다음 단계: Violation을 해결하는 ECO 묶음을 OpenSTA로 미리 Test하고, 승인하면 적용 전후 report와 수정 내역 생성
- 개인화: 거절할 때 고른 이유(번호)를 기억해 다음 Report부터 계획과 설명에 반영

## 제출 자료

- 설명서: [description.pdf](description.pdf)
- 시연 영상: [TV Agent.mp4](TV%20Agent.mp4)
- 실행 기록: [logs/](logs) (한 session 전체 원문은 [logs/full_session.txt](logs/full_session.txt))
- 코드: [main.py](main.py), [sta.tcl](sta.tcl), [goals.json](goals.json)
- 설계와 제약: [rtl/circular_queue.v](rtl/circular_queue.v), [cq.sdc](cq.sdc), [out/cq_netlist.v](out/cq_netlist.v)
- 예제 report: [inbox/](inbox)
- 장면별 결과 파일: [examples/](examples) (승인 화면, 적용 전후 report, OpenSTA 실행 기록, run_log)
- 합성 스크립트: [synth.ys](synth.ys)
- 6장면을 처리한 뒤의 state.json: [examples/state.json](examples/state.json) (판단 기록, 처리한 report 지문, 거절 이유)
- Area 상한 실행 기록: [examples/07_p1.2_area_limit/](examples/07_p1.2_area_limit) (goals.json에 적용 후 전체 Area 상한을 넣고 실행)

## 폴더 구성

```
TV_Agent/
├─ main.py              Agent 전체 (감시, 도구 9종, 승인 화면, 기록)
├─ sta.tcl              처음 timing report를 만드는 OpenSTA 스크립트
├─ goals.json           사용자 목표와 margin, cell 수·area 제한
├─ cq.sdc               clock 1.2ns, input·output delay 0.2ns
├─ requirements.txt
├─ .env.example         환경변수 예시 (키는 저장소에 없음)
├─ rtl/circular_queue.v Circular_Queue2 RTL (DEPTH 10)
├─ lib/                 nangate45_typ.lib을 넣는 곳
├─ synth.ys             out/cq_netlist.v를 만드는 Yosys 스크립트
├─ out/cq_netlist.v     Yosys로 합성한 gate netlist
├─ inbox/               예제 report (이 폴더에 .rpt를 넣으면 Agent가 동작)
├─ logs/                실행 기록 6장면
├─ examples/            장면별 결과 파일
│   ├─ 01_p1.2_approved/   승인 → 적용 (cell 1개)
│   ├─ 03_p0.8_eco_limit/  ECO 한계 → 재합성 → RTL 수정 필요 알림
│   ├─ 04_p1.0_rejected/   승인 요청 → 거절 (이유 4번)
│   ├─ 05_p1.1_approved/   거절 이유 반영 → 승인 → 적용 (버퍼 1개 + cell 1개)
│   ├─ 07_p1.2_area_limit/ Area 상한을 넘는 수정안 → 승인 요청 대신 알림
│   └─ state.json          6장면을 처리한 뒤의 기록
└─ figures/             시스템 구성도, 판단 흐름
```

## 시스템 구성

Python 프로그램이 지정된 폴더를 감시하다가 새 Report가 생기면, AI 호출 전 점검(중복 확인, SDC 보정)을 거쳐 Deepagent를 한 번 실행합니다. OpenSTA와 Yosys는 WSL Ubuntu에서 동작하고, Agent는 도구를 통해서만 설계 파일에 접근합니다.

![시스템 구성도](figures/architecture.png)

| 구성 요소 | 내용 |
|---|---|
| 설계 | Circular_Queue, Yosys로 합성한 gate netlist `out/cq_netlist.v` |
| SDC | `cq.sdc`: clock 1.2ns, input·output delay 각 0.2ns. 실험에서는 주기만 0.8~1.4ns로 바꿈 |
| 라이브러리 | Nangate45 typical (open source) |
| 실행 환경 | Windows + WSL Ubuntu, OpenSTA는 docker 이미지(`openroad/opensta`) |

## 판단 절차

Agent는 Trade-off가 가장 적은 방법부터 시도합니다: ECO → 재합성 → RTL 수정 권고

![판단 흐름](figures/decision_flow.png)

ECO 계획(plan_full_fix)이 묶음을 만드는 방법은 다음과 같습니다.

1. Violation path를 가장 많이 지나는 Cell을 고릅니다.
2. 그 Cell을 한 단계 키운 방법(replace_cell)과, fanout 4 이상이면 버퍼를 넣은 방법(insert_buffer)을 OpenSTA로 돌려 봅니다.
3. Violation 수 → Margin 미달 수 → 최악 Slack 순으로 비교해 더 나은 쪽을 선택합니다.
4. 나아지지 않는 Cell은 건너뛰고, Violation과 Margin 미달이 0이 되거나 더 고를 Cell이 없을 때까지 반복합니다(최대 80라운드). 더 고를 Cell이 없으면 “ECO의 한계”로 판정하고 재합성을 합니다.

goals.json에 Cell 수나 Area 제한(증가율, 증가량, 적용 후 전체 Area)을 넣으면, ECO로 풀리더라도 제한을 넘을 경우 승인을 요청하지 않고 어떤 제한을 넘었는지 알립니다(notify). 저장소의 goals.json은 6장면과 같은 조건이 되도록 제한을 모두 비워 두었습니다.

| goals.json 항목 | 값 | 뜻 |
|---|---|---|
| 목표 | setup violation 0개 | RTL은 최후 수단. ECO로 풀 수 있으면 ECO로 |
| min_slack_margin | 0.005ns | 고친 뒤 모든 path의 slack이 이 값 이상이어야 함 |
| max_cells_changed | 없음 | 한 번에 바꾸는 cell 개수 제한 |
| max_area_increase_pct | 없음 | 수정 후 전체 area가 늘어나는 비율 제한 |
| max_area_increase | 없음 | ECO로 늘어나는 area 제한 (um²) |
| max_total_area | 없음 | ECO 적용 후 전체 area 제한 (um²). 07에서는 1500으로 설정 |

## Deepagents 활용

판단은 모델이 하고, 숫자는 도구가 만들고, 설계 변경은 사람이 승인합니다.

| 기능 | 적용 | 적용 이유 |
|---|---|---|
| create_deep_agent | 모델 Gemini 3.5 Flash-Lite, 도구 9종, 시스템 프롬프트 | 이벤트마다 한 번 실행되며, 도구를 쓰는 순서는 AI가 정함 |
| interrupt_on | apply_eco에 approve / reject만 허용 | 설계 파일을 바꾸는 유일한 도구라서 사람 승인 없이는 실행 불가 |
| checkpointer (MemorySaver) | 이벤트마다 thread_id 1개 | 승인 화면에서 진행 상태를 저장해 두고, y/n 입력 뒤 이어서 진행 |
| 거절 메시지 | 거절 시 적용하지 않고, 수정안과 거절 이유만 기록으로 남김 | 거절 사실과 이유를 알고, 거절 이유는 다음 report부터 반영 |
| 도구 오류 처리 | 도구에 safe_tool을 적용 | 도구 에러가 발생해도 프로그램이 멈추지 않고 AI가 사용자에게 알림 |

| 도구 | 하는 일 | 설계 변경 |
|---|---|---|
| read_history | 실행 이력, 거절 이력, 거절 이유와 반영할 점 | 없음 |
| read_goals | goals.json의 목표, margin, cell 수, area 제한 | 없음 |
| read_timing_report | report 원문 가져오기 | 없음 |
| find_bottlenecks | violation path가 함께 지나는 공통 병목 cell 순위 | 없음 |
| plan_full_fix | violation이 0이 될 때까지 replace_cell, insert_buffer를 OpenSTA로 test해 묶음을 만듦 | 없음 (OpenSTA만 실행) |
| try_eco | ECO만 따로 test | 없음 |
| try_resynth | Yosys 재합성 후 violation 수, area 비교 | 없음 (새 파일에만 씀) |
| save_eco_draft | 추천 명령을 `out/eco_draft.tcl`로 저장 | 없음 |
| apply_eco | 적용 전후 report와 `out/cq_netlist_eco.v` 생성 | 있음, 승인 필수 |

모델에게 맡기지 않은 것

- 중복 판단: python 코드가 report 내용(sha256)을 먼저 비교해 같으면 모델을 호출하지 않습니다.
- 숫자: violation 수, area, 라운드 수는 python 코드가 도구 결과에서 직접 출력합니다.
- 재합성 목표: (주기 − input delay − output delay)를 python 코드가 계산합니다 (0.8ns → 400ps).
- SDC 보정: report clock과 SDC clock이 다르면 report clock에 맞춘 SDC로 test합니다.

## 대표 사례: 1.1ns report

clock 1.1ns에서 violation이 17개 발생했고, Agent는 버퍼 1개와 cell 1개(area +0.17%)로 해결하는 방안을 만들어 승인을 요청했습니다. 이전 1.0ns에서 "설명이 잘 이해가 안 돼요"로 거절한 기록이 있어, 이번 승인 화면에는 용어 풀이가 추가로 붙었습니다.

| 라운드 | 바꾼 곳 | 방법 | 남은 violation | 비교한 다른 방법 |
|---|---|---|---|---|
| 시작 | – | – | 17개, WNS −0.225ns | – |
| 1 | `_0704_` (AOI22_X1, fanout 33) | 버퍼 BUF_X4로 fanout 분리 | 4개 + margin 미달 2개, worst −0.018 | replace_cell: 17개 |
| 2 | `_0720_` (OAI21_X1) | replace_cell OAI21_X2 | 0개, 목표 달성 | 버퍼: 0개 |

| 승인 화면 | 적용 전 | 적용 후 (OpenSTA 사전 test) |
|---|---|---|
| WNS | −0.225ns | 0.006ns |
| TNS | −3.484ns | 0.000ns |
| violation path | 17개 | 0개 |
| Trade-off | – | 버퍼 1개 + cell 1개, area +2.660 (+0.17%) |

승인 후 `_0704_`의 cell delay는 0.302 → 0.061ns, `_0720_`은 0.217 → 0.124ns로 줄었고, 17개 path 모두 MET입니다. 원본 netlist는 그대로 두고 `out/cq_netlist_eco.v`를 새로 만듭니다.

## 실행 기록

한 session으로 report 6개를 차례로 넣었고, Agent는 6번 모두 상황에 맞게 quiet / notify / ask_approval 중 하나를 골랐습니다. 실행 기록 원문은 [logs/](logs) 폴더에 있습니다. [logs/full_session.txt](logs/full_session.txt)의 첫 이벤트는 state.json에 남아 있던 이전 실행 기록과 같은 report라서 quiet로 넘어간 것입니다.

| 번호 | report | 판단 | 근거 (코드가 확인한 숫자) | 사용자 결정 |
|---|---|---|---|---|
| 01 | 1.2ns, violation 17개 | ask_approval | cell 1개(`_0704_` AOI22_X1→X2)로 17→0, WNS −0.125→0.038ns, area +0.07% | 승인 |
| 02 | 01과 같은 report | quiet | 01과 내용이 같은 report로 확인. 모델 호출 없음 | – |
| 03 | 0.8ns, violation 17개 | notify | 66라운드 ECO test 후에도 17→17. 재합성(목표 400ps)도 17→17 → RTL 수정 권고 | – |
| 04 | 1.0ns, violation 17개 | 승인 요청 → 거절 (최종 기록 notify) | 15곳 변경(cell 10 + 버퍼 5)으로 17→0, WNS 0.011ns, area +1.21% | 거절, 이유 4(설명이 잘 이해가 안 돼요) |
| 05 | 1.1ns, violation 17개 | ask_approval | 버퍼 1개 + cell 1개로 17→0, WNS 0.006ns, area +0.17%. 승인 화면에 용어 풀이 추가 | 승인 |
| 06 | 1.4ns, violation 0개 | quiet | violation 없음 | – |

모델 호출량 (LangSmith 추적, 승인 화면 전후로 나뉜 실행은 합산). 같은 report 6개로 두 번 실행한 기록입니다. [logs/](logs)와 [examples/](examples)는 12/22 실행입니다.

| 번호 | 12/22 토큰 | 12/22 시간 | 12/21 토큰 | 12/21 시간 |
|---|---|---|---|---|
| 01 | 58.1K | 35.1s | 58.1K | 8.8s |
| 02 | 0 (모델 호출 없음) | – | 0 (모델 호출 없음) | – |
| 03 | 113K | 61.0s | 108K | 59.8s |
| 04 | 88.4K | 62.7s | 108.5K | 30.5s |
| 05 | 60.3K | 14.9s | 107.0K | 14.9s |
| 06 | 9.4K | 2.5s | 19.4K | 4.9s |

12/22 실행의 모델 비용은 8개 실행을 합쳐 약 $0.066입니다. 장면별 판단(quiet, notify, ask_approval)은 두 번 모두 같았고, 토큰과 시간은 실행마다 달라졌습니다.

6장면과 별도로, goals.json에 적용 후 전체 Area 상한(`max_total_area`)을 1500um²로 넣고 01과 같은 1.2ns report를 다시 넣었습니다. 시험용으로 상한을 원래 area(1536.9um²)보다 낮게 잡았습니다.

| 번호 | report | 판단 | 근거 (코드가 확인한 숫자) | 사용자 결정 |
|---|---|---|---|---|
| 07 | 1.2ns, violation 17개 (01과 같은 report) | notify | cell 1개(`_0704_` AOI22_X1→X2)로 17→0이 가능했지만, 적용 후 전체 area 1538.0um²가 상한 1500um²를 넘어 apply_eco를 부르지 않음 | – (승인 요청 없음) |

07의 "코드가 확인한 숫자"에는 `적용 후 전체 면적 1538.0um^2 (상한 1500um^2 초과)` 줄이 출력되고, [run_log.jsonl](examples/07_p1.2_area_limit/run_log.jsonl)에도 같은 줄이 남습니다. 승인(`approved`)이나 적용(`eco_applied`) 기록은 없어 설계 파일은 바뀌지 않았습니다.

## 개인화: 거절 이유

거절할 때 이유를 번호로 고르면, python 코드가 state.json에 남기고 다음 report부터 계획과 설명에 반영합니다. 초보자도 쉽게 고를 수 있도록 자유 입력 대신 번호로 선택합니다.

| 번호 | 거절 이유 | 다음부터 바뀌는 것 |
|---|---|---|
| 1 | area가 너무 늘어나요 | 같은 violation 수라면 area가 덜 늘어나는 안을 선택 |
| 2 | replace_cell이 너무 많아요 | 같은 violation 수라면 바꾸는 cell이 적은 안을 선택 |
| 3 | 버퍼는 넣고 싶지 않아요 | 버퍼 후보는 test하지 않고 cell 크기만 조정 |
| 4 | 설명이 잘 이해가 안 돼요 | 승인 화면에 용어 풀이 추가, 답변 용어에 괄호 풀이 |

| 시점 | Agent 답변 |
|---|---|
| 거절 전 (01) | “33개의 높은 팬아웃(Fanout, 신호가 연결된 입력 개수)과 52.3fF의 큰 용량 부하(Capacitance)로 인해 가장 큰 지연(Delay, 0.302ns)을 발생시켰습니다” |
| 거절 후 (05) | “공통 병목 셀인 _0704_에 버퍼(지연을 줄이기 위해 중간에 넣는 소자)를 넣어 부하(연결된 신호 용량)를 나누고” |

05 승인 화면에는 python 코드가 [용어 풀이] 블록을 붙입니다. slack, fanout, 셀 크기 키우기, 버퍼, ECO를 한 줄씩 풀어 쓰고, 모델 답변과 달리 실행할 때마다 문장이 바뀌지 않습니다.

## 통제와 기록

설계를 바꾸는 방법은 apply_eco 하나뿐이고, 사용자가 y를 입력해야만 실행됩니다. 모델이 어떤 판단을 내렸든 숫자와 결정은 파일로 남아 나중에 다시 확인할 수 있습니다.

| 장치 | 동작 | 확인한 장면 |
|---|---|---|
| 승인 필수 | interrupt_on이 apply_eco 직전에 멈추고 y / n 입력을 받음 | 01, 04 거절, 05 승인 |
| 사전 test | 승인 화면의 적용 후 수치는 OpenSTA 안에서만 바꿔 돌려 본 값 (파일은 그대로) | 01, 04, 05 |
| 중복 차단 | 이미 처리한 report와 내용이 같으면 모델을 호출하지 않고 quiet | 02 |
| 원본 보존 | 원본 netlist는 그대로 두고, 적용 결과는 `out/cq_netlist_eco.v`로 따로 저장 | 01, 05 |
| 사용자 제한 | goals.json의 cell 수, area 제한을 넘으면 승인 요청 대신 알림(notify) | 07 |

| 기록 | 담는 것 |
|---|---|
| `state.json` | 처리한 report 기록, 판단, 결과, 거절과 거절 이유 (다음 판단 때 다시 읽음) |
| `out/run_log.jsonl` | 이벤트 시작, 승인, 거절, 최종 답변, 코드가 확인한 숫자 |
| `out/opensta_runs.log` | Agent가 OpenSTA에 넘긴 스크립트와 출력 전체 |
| `out/approval_view.txt` | 승인 화면의 violation path 전부 (원문, 문제, 바꿀 cell, 적용 후 예상) |
| `out/eco_result.txt` | 적용 전 path 전부 → 수정 과정 → 적용 후 같은 path 전부 |
| `out/cq_samepaths_before.rpt` ↔ `cq_samepaths_eco.rpt` | violation path의 전후 비교 |
| LangSmith (웹 추적 화면) | 이벤트마다 모델 호출, 도구 호출 순서, 토큰, 시간 |

매 이벤트 끝에는 "Agent 답변"과 "코드가 확인한 숫자"가 따로 출력됩니다. 앞부분은 모델이 쓴 판단과 설명이고, 뒷부분은 python 코드가 도구 결과에서 직접 만든 사실(clock, 계획 결과, Trade-off, 승인 여부)입니다. 모델의 문장이 틀려도 숫자는 바뀌지 않게 하기 위한 장치입니다.

## 실행 방법

저장소의 예제 report와 설계 파일로 6장면을 다시 실행할 수 있습니다. 모델 응답을 저장해 두지 않아 재현하려면 Gemini API 키가 필요하고, 모델의 문장은 실행할 때마다 조금씩 달라집니다.

```sh
# 준비: WSL Ubuntu, docker(openroad/opensta 이미지), yosys, Python 가상환경
docker pull openroad/opensta
python -m pip install -r requirements.txt

# (선택) netlist 다시 만들기 (out/cq_netlist.v가 이미 있어서 건너뛰어도 됨)
yosys -s synth.ys

# Nangate45 typical library를 lib/nangate45_typ.lib로 넣기 (저장소에는 없음)

# 환경변수: GOOGLE_API_KEY (필수)
#          LANGSMITH_TRACING, LANGSMITH_ENDPOINT, LANGSMITH_API_KEY (추적을 볼 때만)
#          .env.example 참고. 키는 저장소에 없음
# main.py는 기본으로 ~/hackathon 폴더를 씁니다. 저장소 폴더에서 실행하려면:
export HACKATHON_DIR=$(pwd)

python main.py                      # 폴더 감시: inbox/*.rpt, out/cq_timing*.rpt
python main.py --replay             # inbox의 예제 report를 이름 순서대로 처리
python main.py report.rpt           # report 하나만
python main.py --forget report.rpt  # 그 report를 처리한 기억만 지움
```

report의 clock이 cq.sdc와 다르면 python 코드가 주기만 맞춘 SDC 사본(out/agent_sdc.sdc)으로 test합니다. 그래서 예제 report 6개(0.8~1.4ns)를 cq.sdc 하나로 처리할 수 있습니다.

## 사용한 tool과 구현 범위

| 구분 | 내용 |
|---|---|
| 설계·라이브러리 | Circular_Queue RTL, Nangate45 open cell library (typical) |
| Open source | OpenSTA 3.2.0 (docker `openroad/opensta`), Yosys |
| Open package | deepagents, langchain, langgraph, langchain-google-genai, langsmith |
| 대회 기간 구현 | `main.py` 전체 (감시, 도구 9종, ECO 계획, insert_buffer, 승인 화면, 기록), `sta.tcl`, 예제 report |
| 도움 | Gemini 3.5 Flash-Lite, Claude(Opus 5.5) |

## 한계

- Circular_Queue 설계 1개와 corner 1개(typical)에서만 확인했습니다. Nangate45에는 VT 종류가 없어 VT 교체는 하지 않습니다.
- P&R 전 분석입니다. clock은 ideal로 두고 net delay는 반영하지 않았습니다.
- setup(max) 검사만 다룹니다. hold violation은 검사하지 않습니다.
- insert_buffer는 violation path에 없는 부하를 non-critical로 보고, 이 부하들을 버퍼 뒤로 옮깁니다. 옮긴 뒤의 새 path는 OpenSTA로 다시 확인합니다.
- 재합성(03, 목표 400ps)으로 나온 netlist가 원래 netlist와 파일 내용까지 같았습니다. 그래서 area(1536.9)와 violation 수(17개)도 그대로였습니다.
- 판단 정확도는 직접 만든 6장면으로만 확인했습니다.
- 모델(Gemini 3.5 Flash-Lite)의 설명 문장은 가끔 부정확합니다. 예: 버퍼를 "신호를 중간에 끊어주는 소자"로 설명. 그래서 숫자와 승인 여부는 python 코드가 직접 출력합니다.
- 화면은 터미널만 지원합니다.

## 향후 개선

- 사용자가 설명 오류를 지적하면, 도구 결과와 정해진 용어 풀이로 다시 확인해 정정하고 그 지적을 다음 설명에 반영
- 기대 판단을 미리 정해 둔 검증 세트로 판단 정확도 측정
- hold 검사와 P&R 후 report(net delay 포함) 지원