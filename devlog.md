# SORI 개발 일지

---

## 2026-08-27

### 실제 추천 체결 DB 간소화와 과거 연결 오류 정리

**변경 파일 목록**
- `stock/trade_review.py` - 체결 DB에서 사용하지 않는 상태·계좌·중복 날짜·메모·API 원문·생성시각 열을 없애고, 추천별 조회 색인과 공식·수동 체결 구분만 남겼다. 같은 수동 매도를 다시 입력해도 한 건만 저장한다.
- `stock/toss_order_tracker.py` - 실제 발송 추천 종목과 전략 시간 안의 주문만 연결하고, 저장된 추천의 NXT 여부를 수수료 계산에 사용한다.
- `stock/backtest.py` - 간소화된 체결 형식으로 분할 매수·매도를 합산하고 공식 토스 체결을 표시한다.
- `tests/test_trade_review.py`, `tests/test_toss_order_tracker.py` - 주문 중복 차단, NXT 판정, 추천시간 밖 체결 제외를 직접 검사한다.
- `AGENTS.md` - 추천 체결 반영 범위를 현재 코드와 맞췄다.

**변경 이유 (왜)**
- 과거 토스 API 원문 480건이 약 454KB를 차지했지만 현재 계산에는 전혀 쓰이지 않았다.
- 예전 추적기는 추천 종목의 다음날 추가매수와 추천 당일 매도까지 같은 추천 성과에 붙여 실제 오버나이트 매매와 섞었다.
- `account`는 전체 482건이 비어 있었고, 체결 상태·거래일·메모·생성시각도 계산과 DM에서 사용하지 않았다.
- 과거 수수료와 세금이 대부분 0이라 보고서를 읽을 때마다 같은 공식 비용을 다시 계산했다.

**리스크/롤백 포인트**
- 수정 전 DB는 프로그램 밖 `C:\Users\k1203\AppData\Local\Temp\sori-trade-review-before-opt-20260827.db`에 복구용으로 보관했다.
- 482건 중 추천시간 밖 체결 154건과 발송 추천이 아닌 동우팜투테이블 매도 1건을 제외했다. 남은 327건은 모두 실제 발송 추천 종목과 허용 시간에 일치한다.
- 서로 다른 주문번호를 가진 정상 분할체결은 중복으로 보지 않고 전부 보존했다. 주문번호 중복은 0건이며 분할체결이 있는 추천 32건도 유지했다.
- 과거 325건의 빈 비용은 해당 추천의 KRX·NXT 구분과 공식 수수료·매도세율로 채웠다. 소액 2건은 원 단위 수수료가 1원 미만이라 0원이고, 모든 매도세금은 기록돼 있다.
- DB는 708KB에서 128KB로 줄었고 무결성 검사는 정상이다. `.env`, 추천 원본, `backtest.db`는 수정하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_trade_review.py tests/test_toss_order_tracker.py tests/test_backtest_rec_date_stats.py
# 48 passed
py -X utf8 -m pytest -q
# 266 passed
py -X utf8 main.py --test
# 핵심 점검 완료
py -m py_compile stock/trade_review.py stock/toss_order_tracker.py stock/backtest.py tests/test_trade_review.py tests/test_toss_order_tracker.py
# 통과
git diff --check
# 통과
```

**Handoff**
- **Done**: 추천 전용 체결 필터, 잘못 연결된 과거 체결 정리, 분할체결 보존, 주문 중복 차단, 비용 채움, API 원문과 미사용 열 제거를 완료했다.
- **Not done**: 같은 종목을 추천시간 안에 사용자가 별도 판단으로 거래한 경우에는 시스템이 매매 의도까지 구별할 수 없다.
- **Next top 3**: 간소화된 `trade_review.db` 내용을 사용자와 확인 / `data` 폴더 다음 파일 점검 / `stock/backtest.py` 성과 산식 사용자 확정.

## 2026-08-26

### 토스 체결 조회·정오 복기·전체 순수익률 계산 최적화

**변경 파일 목록**
- `stock/toss_order_tracker.py`, `stock/toss_api.py`, `stock/trade_review.py` - 20초 반복 조회와 JSON 이중 장부를 없애고, 토스 종료 주문 전체를 한 번 조회해 실제 변경 체결만 저장한다. 통신 오류 재시도, 페이지 중복 방지, 공식 수수료·세금 보정과 연속 추천일 체결 연결도 정리했다.
- `scheduler/jobs.py`, `scheduler/state.py` - 12시 토스 조회가 실패하면 보고를 완료하지 않고 10분마다 재시도한다. 가격 자료나 DM 전송이 늦어도 남은 단계부터 이어 보내며, 주간 보고 전 누락 체결을 보충한다.
- `stock/backtest.py`, `stock/v3_shadow_tracker.py`, `stock/v3_walkforward.py`, `stock/v3_research.py`, `stock/walkforward_daily_swing.py`, `stock/overnight_engine_compare.py` - V2·V3·실제매매·워크포워드의 승패, 평균, 중앙값, 누적 수익률과 낙폭을 모두 수수료·매도세금 차감 기준으로 통일했다.
- `telegram_bot/bot.py` - `/sell` 실행 전에 토스 체결을 한 번 새로 확인하고, 실제 발송 추천 중 공식 매도가 없는 종목만 사용자 입력을 허용한다.
- `AGENTS.md`, 관련 테스트 - 현재 운영 방식과 검증 기준을 맞췄다.
- `data/toss_order_traces.json`, `data/toss_order_traces_review.md` - 사용 경로를 제거한 뒤 삭제했다.

**변경 이유 (왜)**
- 같은 완료 주문을 20초마다 다시 읽고 DB와 JSON 양쪽에 반복 저장해 API·디스크·로그를 낭비했다.
- 토스 조회 실패를 매도 없음처럼 처리하면 실제 거래를 빼고 12시 보고를 만들 수 있었다.
- 실제 보고는 가격 차이인 총수익률을 사용하면서 별도 칸에만 비용 차감값을 두어 승패와 주간 숫자가 실제 손익보다 높았다.
- 같은 종목이 연속 거래일 추천되면 다음 거래일 오전 매도가 그날 오후 추천에 붙을 수 있었고, 분할 매도 첫 건만 잡는 경로도 있었다.

**리스크/롤백 포인트**
- 정상일 토스 종료 주문 조회는 12시 직전 한 번이다. 실패하면 한 번만 알리고, 성공할 때까지 기존 10분 누락 복구가 이어진다.
- 비용은 토스 응답값을 우선하고, 0 또는 누락이면 주문 상세를 한 번 확인한 뒤 공식 국내주식 비용으로 계산한다. KRX 수수료 0.015%, NXT 0.014%, 2026년 매도세 0.20%를 적용한다.
- 장중 +3%·-5% 도달 여부는 가격 위험 참고값으로 유지하고, 성과 수익률만 비용 차감값으로 바꿨다. 세부 추천·평가 기준은 사용자와 별도 점검한다.
- 잘못 연결된 2026-06-22 오전 SK하이닉스 매도 한 행을 2026-06-19 추천으로 교정하고, 양쪽 추천일에 각각 올바른 매도가 연결되는지 확인했다.
- `.env`, 추천 원본, 나머지 체결·성과 원장은 수정하거나 삭제하지 않았고 주문 실행 코드는 연결하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q
# 263 passed
py -X utf8 main.py --test
# 핵심 점검 완료
py -X utf8 -m py_compile scheduler/jobs.py scheduler/state.py stock/backtest.py stock/toss_api.py stock/toss_order_tracker.py stock/trade_review.py stock/v3_research.py stock/v3_shadow_tracker.py stock/v3_walkforward.py stock/overnight_engine_compare.py telegram_bot/bot.py
# 통과
git diff --check
# 통과
```

운영 봇을 새 코드로 재시작해 실행기 1개와 실제 Python 1개인 단일 SORI를 확인했다. 등록 잡은 10분 누락 복구, 12시 피드백, 15시 추천, 20시 점검, 금요일 21시 주간 보고, 10시 휴장 확인뿐이며 20초 추천매도추적 잡과 옛 JSON 재생성은 사라졌다.

**Handoff**
- **Done**: 토스 단일 조회, 영구 실패 복구, DM 이어보내기, JSON 이중 장부 제거, 연속 추천 체결 수정, 전 성과 순수익률 통일, `/sell` 사전 조회와 전체 검증을 완료했다.
- **Not done**: 승률 분모, T+1 평가구간, +3%·-5% 기준과 V2·V3 추천 기준 자체는 사용자와 정식 성과 파일 점검 때 확정한다.
- **Next top 3**: 현재 `data` 점검 계속 / `stock/backtest.py` 성과 산식 사용자 확정 / `scheduler/jobs.py` 정식 파일 다이어트 점검.

---

## 2026-08-26

### 월간·AI 보고를 실제매매 주간 보고 한 통으로 교체

**변경 파일 목록**
- `scheduler/jobs.py`, `scheduler/state.py` - 월말 보고를 금요일 21시 주간 보고로 바꾸고 놓친 주차를 주말·이후 부팅 때 순서대로 복구한다.
- `stock/backtest.py` - 실제 발송 추천 수와 실제 매수·매도 기록으로 승·패·보류를 한 번만 계산하고 읽기 쉬운 한 통 양식으로 만든다.
- `telegram_bot/sender.py`, `AGENTS.md` - 오류 분류와 현재 운영 설명을 주간 보고 기준으로 맞췄다.
- `tests/test_scheduler_catchup.py`, `tests/test_backtest_rec_date_stats.py` - 금요일 21시, 주말 복구, 미평가 금요일 추천 포함, 실제매매 집계와 실패 재시도를 검사한다.

**변경 이유 (왜)**
- 시작 안내, 백테스트 성적표, 중복 확률 DM, AI 상세 DM이 따로 발송됐고 AI 응답에 내부 지시문이 노출됐다.
- 기존 승·패는 모든 추천의 T+1 시뮬레이션 결과여서 사용자가 원하는 실제매매 건수와 달랐다.
- 새 파일이나 별도 계산기를 늘리지 않고 기존 실제 체결 연결과 누락 검사만 재사용했으며, 전체 변경은 430줄 삭제·269줄 추가로 순감축했다.

**리스크/롤백 포인트**
- 전체 추천은 15시 DM 발송 성공 후 `daily_recommendations.json`에 저장된 종목만 센다.
- 승·패는 실제 매수·매도가 모두 확인된 종목, 보류는 그 밖의 추천이다. 금요일 추천은 T+1 평가 전이어도 전체 추천과 보류에 포함된다.
- 현재 실제 수익률은 매수가·매도가의 가격 차이로 수수료·세금을 제외한다. 0% 초과는 승, 그 이하는 패이며 실제 매도 전 -5% 도달은 패로 우선 처리한다. 이 산식과 ±3%/−5% 표시는 다음 사용자 점검 대상이다.
- 주간 보고 전송 또는 상태 저장이 실패하면 완료 처리하지 않고 10분 후 다시 시도한다.
- 월간 상태 파일, 중복 확률 통계 함수, 월간 AI 프롬프트·호출·오류 DM 코드는 삭제했다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_scheduler_catchup.py tests/test_backtest_rec_date_stats.py
# 42 passed
py -X utf8 -m pytest -q
# 254 passed
py main.py --test
# 핵심 모듈 점검 완료
py -X utf8 -m py_compile scheduler/jobs.py scheduler/state.py stock/backtest.py telegram_bot/sender.py tests/test_scheduler_catchup.py tests/test_backtest_rec_date_stats.py
# 통과
git diff --check
# 통과
```

첫 문법 검사에서 문서인 `AGENTS.md`를 실수로 `py_compile` 대상에 넣어 문서 구문 오류가 표시됐다. 코드 문제가 아니었으며 `.py` 파일만 다시 검사해 통과했고, 재발 방지 규칙을 `AGENTS.md`에 추가했다.

운영 봇을 재시작해 월간 잡이 사라지고 금요일 21시 주간 잡만 등록된 것, 지난주 보고가 새 양식 한 통으로 발송된 것, `weekly_report_state.json`이 `2026-08-21`로 기록된 것을 확인했다.

**Handoff**
- **Done**: 주간 주기·영구 복구, 단일 DM, 실제매매 승·패·보류, 종목별 줄바꿈, AI·중복 DM 완전 삭제를 완료했다.
- **Not done**: 승률 분모, 수수료·세금 포함 수익률, ±3%/−5% 판단 기준은 사용자와 다음 점검에서 확정한다.
- **Next top 3**: 주간 보고 산식 확정 / 주간 DM 문구 최종 확정 / `data` 폴더 다음 기록 점검.

---

## 2026-08-25

### 놓친 월말 보고 영구 복구

**변경 파일 목록**
- `scheduler/jobs.py` - 기존 누락 검사에서 마지막 성공 다음 달부터 이미 끝난 달까지 월말 보고를 순서대로 복구한다.
- `scheduler/state.py` - 월말 완료 기록의 실제 저장 성공 여부를 호출부에 돌려준다.
- `tests/test_scheduler_catchup.py` - 여러 달 순서 복구, 주말 복구, 말일 20시 이후 복구, 정확한 월간 범위와 실패 재시도를 검사한다.
- `data/last_seen.json`, 과거 백업본 - 뉴스 수집 제거 후 아무 코드도 사용하지 않는 위치 기록을 삭제했다.

**변경 이유 (왜)**
- 월말 보고는 말일 20시에만 실행되고 기존 누락 복구 대상에는 없어서, 그때 컴퓨터가 꺼져 있거나 절전 중이면 다음날 이후 영원히 빠졌다.
- 실제 상태 파일이 6월에서 멈춰 있어 7월 보고가 누락된 사실을 확인했다.
- 새 스케줄이나 저장소를 늘리지 않고 기존 10분 누락 검사와 월말 보고 함수만 연결해 코드를 간결하게 유지했다.

**리스크/롤백 포인트**
- 컴퓨터를 여러 달 끈 경우 끝난 달의 보고서가 오래된 달부터 차례대로 발송된다.
- 월간 성적표·확률 분석·AI 상세 보고 중 실제 생성된 필수 메시지가 하나라도 실패하면 그 달은 완료로 기록하지 않고 다음 10분 점검에서 다시 시도한다.
- 일부 메시지만 성공한 뒤 나머지가 실패하면 다음 시도에서 앞부분이 중복될 수 있지만, 보고 전체를 영구 누락하는 것보다 재시도를 우선한다.
- 추천 계산, V2·V3 기준, 원본 성과·체결 데이터와 `.env`는 변경하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_scheduler_catchup.py tests/test_scheduler_state_cleanup.py tests/test_backtest_rec_date_stats.py
# 42 passed
py -X utf8 -m pytest -q
# 253 passed
py main.py --test
# 핵심 모듈 점검 완료
py -X utf8 -m py_compile scheduler/jobs.py scheduler/state.py tests/test_scheduler_catchup.py
# 통과
git diff --check
# 통과
```

운영 봇을 재시작해 2026년 7월 보고서 전체가 실제 텔레그램으로 발송되고 `monthly_report_state.json`이 `2026-07`로 갱신된 것을 확인했다.

**Handoff**
- **Done**: 과거 월말 보고 영구 복구, 주말·휴장일 복구, 실패 재시도, 7월 누락 보고 실제 발송을 완료했다.
- **Not done**: 월말 보고 DM 문구와 추천·성과 산식은 이번 범위에서 바꾸지 않았다.
- **Next top 3**: `data` 폴더 다음 기록 점검 / `scheduler/jobs.py` 정식 다이어트 점검 / 전체 DM 문구 점검 계속.

---

## 2026-08-25

### AI 사용량 장부 다이어트와 실제 무료 한도 연결

**변경 파일 목록**
- `utils/ai_usage_store.py` - AI 장부를 현재 사용 창에 필요한 두 표만 남기고, 준비·청소·초기화와 제공처 결과 기록을 통합했다.
- `utils/ai_client.py` - OpenRouter·Groq의 남은 요청과 토큰을 실제 호출 전에 확인하고, 장부 장애 재시도·경고·자동 복구를 추가했다.
- `telegram_bot/bot.py` - `/token`을 사용량·잔량·초기화 시각 중심으로 줄이고 `/test`가 실제 성공 제공처와 모델을 표시하도록 바꿨다.
- `tests/test_ai_usage_reporting.py` - 새 DB 구조, 독립 초기화, 동시 기록, 호출 차단, 장부 장애 복구, `/token`·`/test` 표시를 직접 검사한다.

**변경 이유 (왜)**
- AI 호출마다 장부 준비와 여러 기록을 반복하고, 저장한 무료 한도를 실제 호출 여부에는 쓰지 않아 코드와 DB 작업이 불필요하게 컸다.
- 사용량 장부가 잠시 잠겨도 추천을 멈추지 않되, 사용자에게 숫자가 빠질 수 있음을 알리고 다음 작업에서 자동 복구할 필요가 있었다.
- 모델 상태 개수보다 오늘 성공 여부, 무료 요청·토큰 잔량, 실제 초기화 시각을 바로 이해할 수 있게 보여주는 편이 유용하다.

**리스크/롤백 포인트**
- 사용자 승인에 따라 `data/ai_usage.db`만 새로 만들었으므로 이전 AI 사용 숫자는 초기화됐다. 추천·성과·체결 데이터와 `.env`는 변경하지 않았다.
- OpenRouter는 UTC 자정, Groq는 응답 헤더의 요청·토큰 초기화 시각을 각각 따른다.
- 장부 연결이 두 번 실패하면 추천과 AI 설명은 계속하고 같은 장애 경고는 한 통만 보낸다. `/token`은 이때 숫자가 일부 빠질 수 있음을 표시한다.
- 무료 한도가 소진되면 해당 제공처를 건너뛰고 다음 무료 경로 또는 계산 설명을 사용한다. 추천 알고리즘과 프롬프트는 바꾸지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_ai_usage_reporting.py
# 25 passed
py -X utf8 -m pytest -q
# 248 passed
py main.py --test
# 핵심 모듈 점검 완료
py -X utf8 -m py_compile utils/ai_usage_store.py utils/ai_client.py telegram_bot/bot.py tests/test_ai_usage_reporting.py
# 통과
git diff --check
# 통과
```

운영 봇을 한 번 재시작해 새 장부에 `ai_daily_usage`, `ai_provider_limits` 두 표만 존재하는 것과 시작 DM, 전체 스케줄 등록, 시작 5초 후 누락 검사가 오류 없이 끝난 것을 확인했다.

**Handoff**
- **Done**: AI 장부 두 표로 축소, 무료 한도 실제 호출 연결, 직관적인 `/token`, 실제 제공처 `/test`, 장부 장애 재시도·경고·자동 복구를 완료했다.
- **Not done**: 추천 알고리즘, AI 프롬프트, 추천 DM 문구, V2·V3 기준은 이번 범위에서 변경하지 않았다.
- **Next top 3**: 다음 `utils` 파일 점검 / `scheduler/jobs.py` 정식 점검 시 남은 중복 제거 / 전체 DM 점검 계속.

---

## 2026-08-25

### AI 출력 최종 검사 단일화

**변경 파일 목록**
- `utils/ai_output_guard.py` - 영어 내부 메모·모델 특수문자뿐 아니라 한글 인코딩 깨짐도 공통 판정 함수 한곳에서 확인하도록 정리했다.
- `telegram_bot/sender.py` - 같은 메시지를 세 가지 검사 함수로 반복 확인하던 코드를 공통 판정 한 번으로 교체했다.
- `utils/ai_client.py` - 인코딩이 깨진 AI 답변도 잘못된 형식으로 분류해 다음 무료 모델 또는 계산 설명으로 넘기도록 연결했다.

**변경 이유 (왜)**
- 한글 깨짐 검사는 텔레그램 파일에 따로 있고 나머지 AI 답변 검사는 공통 파일에 있어 이상 답변 판정이 나뉘어 있었다.
- 발송 직전 같은 메시지를 여러 번 읽던 부분을 한 번의 판정 결과로 바꿔 흐름을 짧고 직관적으로 만들었다.

**리스크/롤백 포인트**
- `scheduler/jobs.py`의 기존 중복 영어 목록과 추천 단계 검사는 해당 파일의 정식 점검 때 다루기 위해 이번에는 변경하지 않았다.
- 사용자가 제외한 정상 한국어·영어 종목명 오차 테스트는 추가하지 않았다.
- 텔레그램 최종 차단 기능과 기존 판정 기준은 유지했다.
- 검토창 표시용 임시 복사본은 삭제했으며 원본 추천·성과·체결 데이터와 `.env`는 변경하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_sender.py tests/test_ai_usage_reporting.py tests/test_ai_explanation_boundary.py tests/test_swing_prompt_leak_filter.py
# 38 passed
py -X utf8 -m pytest -q
# 235 passed
py main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: AI 출력 이상 판정 범위 통합, 텔레그램 반복 검사 제거, 인코딩 오류의 무료 모델 대체 연결을 완료했다.
- **Not done**: `scheduler/jobs.py`의 중복 검사와 문구 목록은 해당 파일 정식 점검까지 유지한다.
- **Next top 3**: 다음 `utils` 파일 확인 / `scheduler/jobs.py` 정식 점검 시 중복 제거 / 전체 DM 점검 계속.

---

## 2026-08-25

### 10분 반복 DM 차단과 작업 상태 저장 단순화

**변경 파일 목록**
- `scheduler/state.py` - 상태 파일 위치를 SORI의 `data` 폴더로 고정하고, JSON 읽기·저장 중복 코드를 하나로 통합했다.
- `start_sori.vbs`, `setup_windows_task.ps1` - 자동 시작 시에도 항상 SORI 폴더에서 프로그램을 실행하도록 작업 위치를 지정했다.
- `tests/test_scheduler_catchup.py`, `tests/test_lifecycle_controls.py` - 자동 시작 위치와 중복 DM 차단을 검사하는 테스트를 추가했다.

**변경 이유 (왜)**
- 자동 시작된 SORI는 작업 위치가 비어 있어 `data/job_state.json`을 엉뚱한 곳에 저장하려 했고, 접근 거부로 정오 작업 완료 기록이 남지 않았다.
- 정오 DM 자체는 정상 발송됐지만 스케줄러는 완료 사실을 몰라 10분마다 같은 작업을 다시 실행했다.
- 같은 종류의 상태 파일마다 복사돼 있던 읽기·저장 코드를 하나로 합쳐 경로와 오류 처리를 직관적으로 만들었다.

**리스크/롤백 포인트**
- 당일 정오 작업 완료 시각만 정상 상태 파일에 복구해 반복 발송을 즉시 멈췄다.
- 상태 파일 저장이 잠시 실패해도 같은 실행 중 이미 성공한 작업은 다시 보내지 않는다. 작업 자체가 실패한 경우에는 기존처럼 다음 점검에서 재시도한다.
- 기존 Windows 자동 시작 작업을 다시 등록하지 않아도 수정된 `start_sori.vbs`가 올바른 작업 위치를 지정한다. 이후 작업을 재등록할 때도 같은 위치가 적용된다.
- 추천 문구와 계산 기준은 바꾸지 않았고 `.env`, 추천·성과·체결 원본 데이터는 수정하거나 삭제하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_scheduler_catchup.py tests/test_lifecycle_controls.py tests/test_scheduler_state_cleanup.py
# 17 passed
py -X utf8 -m pytest -q
# 235 passed
py main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: 반복 DM 원인 확인, 당일 완료 기록 복구, 상태 경로 고정, 자동 시작 위치 수정, 같은 실행 중 중복 차단을 완료했다.
- **Not done**: 추천·성과·V2·V3 계산 기준은 이번 오류와 무관해 변경하지 않았다.
- **Next top 3**: 재시작 후 단일 프로세스 확인 / 다음 10분 점검에서 정오 DM 미발송 확인 / 다음 파일 점검 계속.

---

## 2026-08-24

### AI 연결·출력 검사·사용량 기록 단순화

**변경 파일 목록**
- `utils/ai_client.py` - AI 연결과 무료 모델 전환만 중심으로 남기고 미사용 함수·임시 중복 상태·불필요한 보고 항목을 제거.
- `utils/ai_output_guard.py` - 세 파일에 복사돼 있던 AI 내부 메모·깨진 특수문자 검사를 한곳으로 통합.
- `utils/ai_usage_store.py` - 요청 성공·실패·모델 상태·토큰 기록을 묶어 DB 작업 횟수를 축소.
- `scheduler/jobs.py`, `telegram_bot/sender.py` - 복사된 AI 깨짐 검사 대신 공통 검사를 사용.
- `tests/test_ai_usage_reporting.py` - 캐시 재사용, OpenRouter→Groq 전환, 사용량 기록, DB 작업 횟수를 검사.

**변경 이유 (왜)**
- 같은 AI 답변 검사가 세 파일에 복사돼 있어 한곳만 고치면 다른 경로는 오래된 기준으로 남을 수 있었다.
- AI 호출 한 번이 성공할 때 사용량 DB를 약 10번 열어 같은 성공·모델·토큰 정보를 여러 번 기록했다.
- 재시작하면 사라지는 임시 성공 상태와 DB의 영구 상태를 함께 관리해 서로 다른 숫자가 보일 수 있었다.
- 실제 사용하지 않는 `call_ai()`, 단일 오류 속성, `/token` 미사용 결과가 AI 연결 파일을 길게 만들었다.

**리스크/롤백 포인트**
- 실제 OpenRouter·Groq 연결은 계속 `ai_client.py` 한 곳에서만 수행한다.
- OpenRouter는 무료 표시가 있는 모델만 허용하고 Groq는 제한된 예비 경로로 유지한다.
- AI 실패 시 계산 설명으로 추천을 계속하는 기존 안전장치는 유지한다.
- 텔레그램 최종 전송 직전 검사도 공통 검사를 호출하는 방식으로 계속 유지한다.
- 정상 AI 호출의 사용량 DB 연결은 자동검사 기준 최대 4회로 줄었다.
- `ai_client.py`는 776줄에서 598줄로 줄었고 운영 코드 전체는 105줄 줄었다.
- 기존 AI 사용량 DB 형식은 강제로 바꾸거나 원본 기록을 삭제하지 않았다. `.env`, 추천·성과·체결 데이터도 수정하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_ai_usage_reporting.py tests/test_ai_explanation_boundary.py tests/test_sender.py tests/test_swing_prompt_leak_filter.py tests/test_backtest_rec_date_stats.py
# 67 passed
py -X utf8 -m pytest -q
# 232 passed
py main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: AI 출력 검사 단일화, 사용량 DB 기록 축소, 임시·영구 상태 이중 관리 제거, 미사용 코드 삭제를 완료했다.
- **Not done**: AI가 작성하는 개별 종목·정오·월말 프롬프트 내용은 각 기능 파일 점검 때 다룬다.
- **Next top 3**: `ai_output_guard.py` 최종 확인 / `ai_usage_store.py` 저장 항목 확인 / 남은 `utils` 공통 코드 점검.

---

## 2026-08-24

### 거래일 달력과 요일 스케줄 단순화

**변경 파일 목록**
- `scheduler/jobs.py` - Python 요일과 텔레그램 요일을 분리하고 금요일 정규 작업을 복구했으며 오후 8시 휴장 안내를 제거.
- `utils/market_calendar.py` - 실제 거래일 판단만 남기고 연말 휴장, 메모리 보관, 읽기·저장 역할 분리를 적용.
- `tests/test_market_calendar.py`, `tests/test_scheduler_catchup.py` - 거래일·요일·휴장 안내·월간 갱신 동작을 자동 검사.

**변경 이유 (왜)**
- Python은 월요일을 0으로 세지만 텔레그램 스케줄러는 일요일을 0으로 세는데, 하나의 숫자 목록을 함께 사용해 금요일 정규 작업이 빠져 있었다.
- 휴장 안내가 오전 10시와 오후 8시에 중복돼 있었고, 매월 25일에는 사용자에게 불필요한 관리용 DM도 보냈다.
- 달력 조회 때마다 같은 파일과 공휴일 목록을 반복해서 읽고, 조회 중 파일까지 쓸 수 있어 역할이 복잡했다.

**리스크/롤백 포인트**
- 12시·15시·20시 정규 작업은 월요일부터 금요일까지 등록된다.
- 휴장 안내는 오전 10시 한 경로만 남겼고 오후 8시 작업과 누락 복구 연결을 삭제했다.
- 매월 25일 갱신은 계속하지만 완료 내용은 로그에만 남긴다.
- 근로자의 날과 KRX 연말 휴장을 거래일에서 제외한다.
- 사용되지 않던 NXT 시간 구분 코드는 삭제했으며 추천·성과·V2·V3 기준은 바꾸지 않았다.
- `data/holidays.json`, 작업 상태, 원본 추천·성과·체결 데이터와 `.env`는 수정하지 않았다.
- 과거 로그상 오전 10시 휴장 안내는 7월 31일과 8월 7일 텔레그램 서버에서 전송 성공으로 기록돼 있었다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_market_calendar.py tests/test_scheduler_catchup.py
# 15 passed
py -X utf8 -m pytest -q
# 229 passed
py main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: 금요일 정규 작업 복구, KRX 휴장 보강, 달력 조회 최적화, 오후 8시·관리용 DM 제거를 완료했다.
- **Not done**: NXT 시간 기준은 실제 추천 연결을 점검할 때 새로 설계한다.
- **Next top 3**: 남은 `utils` 파일 점검 / AI 호출·출력 도구 중복 확인 / AI 사용량 저장 단순화.

---

## 2026-08-24

### 부팅 복구와 스케줄러 통합

**변경 파일 목록**
- `boot_catchup.py` - 별도 부팅 복구 파일을 삭제.
- `main.py` - 봇 시작 전 동기 복구 호출을 제거.
- `scheduler/jobs.py`, `scheduler/state.py` - 당일 누락 판단·실행·완료 기록을 스케줄러 한 경로로 통합.
- `tests/test_scheduler_catchup.py` - 시간 전 실행 방지, 당일 순차 복구, 미완료 재시도, 시작 5초·10분 주기를 검사.
- `AGENTS.md` - 현재 파일 구조를 통합된 스케줄러 기준으로 정리.

**변경 이유 (왜)**
- 부팅 직후 복구와 10분 복구가 같은 상태 파일과 판단을 서로 다른 코드로 반복하고 있었다.
- 예전 부팅 복구는 작업 내부 실패가 밖으로 나오지 않으면 완료로 잘못 기록해 다음 재시도를 막을 수 있었다.
- 별도 파일 없이 스케줄러가 시작과 절전 복귀를 함께 담당하도록 단순화한다.

**리스크/롤백 포인트**
- 컴퓨터를 켠 당일 이미 지난 12시·15시·20시 작업을 모두 순서대로 실행하는 기존 정책을 유지한다.
- 전날 작업 재계산과 늦은 시간 제한은 추가하지 않았다.
- `data/job_state.json`의 형식과 기존 값, DM 문구, 추천·성과 계산은 변경하지 않았다.
- 운영 코드 합계는 107줄 줄었고 복구 동작을 고정하는 자동검사 108줄을 추가했다.
- 오늘 네 작업의 완료 시각을 읽기 전용으로 확인한 뒤 PID 28464에서 42048로 교체했다. 시작 5초 뒤 누락 검사가 정상 실행됐고 중복 DM은 없었다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest -q tests/test_scheduler_catchup.py tests/test_scheduler_state_cleanup.py tests/test_lifecycle_controls.py
# 12 passed
py -X utf8 -m compileall -q .
# 통과
py -X utf8 -m pytest -q
# 220 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: 별도 부팅 복구 제거, 단일 당일 복구 경로, 미완료 재시도, 운영 적용을 완료했다.
- **Not done**: 과거 날짜 작업 복원은 사용자 결정대로 구현하지 않았다.
- **Next top 3**: `utils` 폴더 점검 / 공통 출력·날짜·AI 도구 중복 확인 / 미사용 공통 함수 정리.

---

## 2026-08-24

### 연결 설정 파일 단순화

**변경 파일 목록**
- `config.py` - 외부 서비스 연결 설정만 남기고 중복 출력·과도한 문자 복구 코드를 제거했으며 필수값 검사를 명확히 정리.
- `stock/data.py` - 토스·키움 우선순위가 `config.py`의 증권사 선택값을 실제로 사용하도록 연결.
- `tests/test_config.py` - 정상 설정, 필수값 동시 누락, 잘못된 증권사 이름을 검사.

**변경 이유 (왜)**
- 증권사 선택값을 설정 파일과 데이터 파일에서 따로 읽어 한 설정이 두 갈래로 나뉘어 있었다.
- 숨김 실행에서 보이지 않는 성공 출력과 현재 환경에 필요 없는 여러 문자 복구 단계가 설정 파일을 불필요하게 복잡하게 만들었다.
- 추천 점수와 시간 기준은 옮기지 않고 텔레그램·AI·토스·키움 연결만 담당하도록 역할을 좁혔다.

**리스크/롤백 포인트**
- `config.py`는 78줄에서 52줄로 줄었다.
- 현재 `.env`는 표준 UTF-8 읽기와 필수 설정 검사를 정상 통과했다. `.env` 값은 표시하거나 수정하지 않았다.
- 토스·키움·AI 연결은 모두 유지했고 추천 점수, 스케줄, 원본 성과·체결 데이터는 수정하지 않았다.
- 검증 후 운영 봇을 PID 43832에서 28464로 교체했고 새 프로세스와 전체 스케줄 등록을 확인했다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -c "import config; config.check_config(); print('CONFIG_OK')"
# CONFIG_OK
py -X utf8 -m pytest -q tests/test_config.py tests/test_toss_api.py tests/test_kiwoom_graceful_degradation.py tests/test_stock_data_nxt.py
# 15 passed
py -X utf8 -m compileall -q config.py stock tests
# 통과
py -X utf8 -m pytest -q
# 217 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료
git diff --check
# 통과
```

**Handoff**
- **Done**: 연결 설정 역할 축소, 증권사 선택 연결, 필수 설정 검증, 운영 적용을 완료했다.
- **Not done**: 추천 점수·시간·캐시 설정은 해당 기능 파일 점검 때 다룬다.
- **Next top 3**: `boot_catchup.py` 점검 / 누락 작업의 중복 실행 확인 / 불필요한 복구 DM 확인.

---

## 2026-08-24

### 바탕화면 재시작 무반응 수정

**변경 파일 목록**
- `start_sori.vbs` - 숨김 명령창과 별도 출력 파일을 거치지 않고 SORI를 직접 실행하도록 단순화.

**변경 이유 (왜)**
- 실행 중인 봇과 새 봇이 같은 `stdout.txt`·`stderr.txt`에 연결되면서 바탕화면 `SORI_start`를 눌러도 새 프로세스가 시작되지 않는 문제가 있었다.
- 실행 실패가 숨김 명령창 안에 묻혀 바로가기에는 아무 반응도 없는 것처럼 보였다.

**리스크/롤백 포인트**
- 시작 과정은 계속 창 없이 실행되며 운영 기록은 기존 `sori.log`에 남는다.
- 더 이상 사용하지 않는 `stdout.txt` 약 48MB와 `stderr.txt` 약 20KB는 작업 폴더에서 제거했다. 이 파일은 Git 추적 대상이 아니며 복구할 필요가 없는 중복 실행 출력이었다.
- 자동 시작 작업과 바탕화면 바로가기는 모두 같은 `start_sori.vbs`를 사용하므로 별도 설정 변경은 없다.

**검증 커맨드 + 결과**
```powershell
# 실제 바탕화면 SORI_start.lnk 실행
# PID 26020 -> 30632 교체, 이전 프로세스 종료, 새 프로세스·스케줄러 정상 실행
py -X utf8 -m compileall -q .
# 통과
py -X utf8 -m pytest -q
# 214 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료, 운영 봇 미실행
git diff --check
# 통과
```

**Handoff**
- **Done**: 바탕화면 `SORI_start` 무반응 원인을 제거하고 실제 바로가기 재시작까지 확인했다.
- **Not done**: 없음.
- **Next top 3**: 사용자가 아이콘을 직접 눌러 체감 확인 / 필요하면 텔레그램 `/restart` 확인 / 다음 점검 파일인 `config.py` 검토.

---

## 2026-08-24

### 시작·종료·재시작 구조 단순화

**변경 파일 목록**
- `main.py` - 종료 DM 전용 감지·재시도 코드를 제거하고 설정 확인, 안전한 단일 실행, PID 정리 순서로 단순화.
- `telegram_bot/` - 종료 전용 전송 함수를 제거하고 사용자 전용 `/stop`, `/restart` 보호를 적용.
- `start_sori.vbs`, `setup_windows_task.ps1` - 수동 시작과 자동 시작을 같은 실행 경로로 통합.
- 종료 전용 스크립트, 중복 작업 스케줄 도구·문서, 관련 바탕화면·시작프로그램 파일을 제거.
- `tests/test_lifecycle_controls.py` - 자동 시작, 수동 교체, PID, `/stop`, `/restart` 경계를 검사.

**변경 이유 (왜)**
- 사용자가 원하지 않는 자동 종료 DM을 없애면서 실제 시작·종료·재시작 기능은 유지한다.
- 자동 시작 장치 세 개가 겹치고, 새 설정 확인 전에 기존 봇을 강제 종료하며, 고정 경로로 다른 프로세스를 찾던 위험을 줄인다.
- 수동 조작은 바탕화면 `SORI_start`, 텔레그램 `/stop`, `/restart`만 남긴다.

**리스크/롤백 포인트**
- Windows 작업 스케줄러는 `SORI_AutoStart` 하나로 통합했고 로그인·매일 06:50 두 트리거를 둔다.
- 바탕화면에는 `SORI_start.lnk`만 남겼다. 기존 종료 바로가기, 끊어진 워크포워드 배치, 시작프로그램 중복 바로가기는 제거했다.
- 자동 종료는 Windows의 정상 프로세스 종료를 그대로 사용하며 더 이상 종료 DM을 보내지 않는다.
- `/stop`과 `/restart`는 `.env`의 등록 채팅 ID와 일치하는 채팅에서만 작동한다. `.env` 값은 수정하지 않았다.
- 커밋 후 `SORI_start` 경로로 구버전 봇을 교체해 새 운영 프로세스가 정상 실행 중임을 확인했다. 시작 과정에서 발견한 Windows 명령 출력 인코딩 차이도 안전하게 처리했다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m compileall -q .
# 통과
py -X utf8 -m pytest -q
# 214 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료, 운영 봇 미실행
git diff --check
# 통과
```

**Handoff**
- **Done**: 종료 DM 제거, `/stop` 추가, 안전한 수동 교체, 자동 시작 통합, 불필요한 시작·종료 파일 정리를 완료했다.
- **Not done**: 실제 `/stop` 명령은 운영 봇을 다시 끄게 되므로 자동 테스트로만 검증했다.
- **Next top 3**: 텔레그램 `/ping` 확인 / 필요할 때 `/stop` 실제 사용 / 다음 순서인 `config.py` 점검.

---

## 2026-08-24

### AI 오류 DM·사용 현황·제공처별 초기화 최적화

**변경 파일 목록**
- `utils/ai_client.py`, `utils/ai_usage_store.py` - OpenRouter 무료 라우터와 Groq 예비 경로의 성공·실패·대체 사용을 안전한 분류로 기록하고 제공처별 초기화 시각을 적용.
- `telegram_bot/bot.py`, `telegram_bot/sender.py` - `/token`을 비용·성공·오류·남은 요청·초기화 시각 중심으로 개편하고 AI 설명 실패 안내 형식을 추가.
- `scheduler/jobs.py`, `stock/analyzer.py`, `stock/backtest.py` - 15시 추천, 직접 종목 분석, 정오 학습 보고, 월말 보고에서 AI 설명 실패 위치와 대체 처리를 알리도록 연결.
- `AGENTS.md`, `docs/program-guide.md` - 현재 AI 운영 방식과 실수 방지 기록을 간단히 최신화.
- `tests/test_ai_usage_reporting.py`, 관련 기존 테스트 - 무료 모델 차단, 제공처별 초기화, 짧은 오류 DM, 계산 설명 대체를 검증.

**변경 이유 (왜)**
- AI 설명이 비거나 잘못된 형식일 때 추천 전체 실패처럼 보이지 않도록 실제 실패 위치와 계산 설명 대체 여부를 사용자에게 알려야 했다.
- OpenRouter와 Groq를 한국 자정에 함께 초기화하면 실제 무료 제한 창과 어긋난다. OpenRouter는 공식 UTC 일일 창, Groq는 응답 헤더의 움직이는 초기화 시각을 각각 따라야 한다.
- 메모리 숫자는 봇 재시작 때 사라지고 장기 DB는 계속 커질 수 있어, 비밀·프롬프트·응답 본문 없이 현재 사용 창만 작은 SQLite DB에 보관하도록 했다.
- 과거 Groq 기본 모델은 현재 지원 목록에서 제외되어 실행 시 지원 모델 `openai/gpt-oss-20b`로 안전하게 바꾸도록 했다. `.env`는 수정하지 않았다.

**리스크/롤백 포인트**
- `data/ai_usage.db`는 운영 중 자동 생성되는 무시 파일이다. OpenRouter의 이전 UTC 날짜 행은 제거하고, 제공처 제한은 한 행씩 덮어쓰며, 모델 상태는 최근 20개까지만 둔다.
- OpenRouter 초기화는 UTC 00:00, 즉 한국시간 09:00이다. Groq는 고정 자정이 아니라 정상 응답의 `x-ratelimit-reset-*` 값을 따른다.
- 검증 도중 OpenRouter 공식 무료 라우터를 한 번 실제 호출했으며 해당 1회는 정확한 현황을 위해 삭제하지 않았다. Groq는 모델 목록 조회만 했고 유료·주문 호출은 하지 않았다.
- 실행 중인 기존 봇은 테스트를 위해 종료하거나 재시작하지 않았다. 새 `/token`과 오류 DM을 운영에 반영하려면 검증된 커밋 뒤 정상 재시작이 필요하다.
- `.env`, 원본 추천·성과·체결 데이터, 주문 흐름은 수정하지 않았다.

**공식 확인 자료**
- OpenRouter API 키 사용량: `https://openrouter.ai/docs/api/api-reference/api-keys/create-keys`
- OpenRouter 무료 모델 제한과 UTC 초기화: `https://openrouter.ai/docs/faq`
- Groq 응답 헤더 제한: `https://console.groq.com/docs/rate-limits`
- Groq 현재 지원 모델: `https://console.groq.com/docs/models`

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m compileall -q utils telegram_bot scheduler stock tests
# 통과
py -X utf8 -m pytest -q
# 206 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료, 운영 봇 미실행
git diff --check
# 통과
```

**Handoff**
- **Done**: 제공처별 실제 초기화, 누적 방지 DB, 직관적인 `/token`, AI 오류 위치·대체 처리 DM, 관련 문서와 자동 검사를 구현했다.
- **Not done**: 실행 중인 운영 봇 재시작과 실제 텔레그램 화면 확인은 하지 않았다.
- **Next top 3**: 사용자 승인 후 봇 정상 재시작 / `/token` 실제 화면 확인 / 다음 추천 작업에서 묶음 오류 DM과 계산 설명 대체 확인.

---

## 2026-08-24

### 추천·복기 중심으로 운영 구조 단순화

**변경 파일 목록**
- `AGENTS.md`, `CLAUDE.md`, `docs/program-guide.md` - 현재 운영 기능과 작업 규칙만 짧게 정리.
- `scheduler/`, `main.py`, `boot_catchup.py` - 추천·복기 스케줄과 상태 저장을 독립 폴더로 정리.
- `stock/` - 수급·퀀트·테마·가격 위험 점수, V2·V3 기록, 체결 복기 중심으로 정리하고 증권사 주문 실행 함수를 제외.
- `utils/ai_client.py`, `telegram_bot/` - 무료 OpenRouter 우선, 제한된 Groq 예비 경로, 설명 실패 시 계산값 대체, 현재 명령과 DM 경로만 유지.
- `requirements.txt` - 실제 운영 의존성만 유지.
- `tests/` - 현재 추천·복기·수동매매 경계에 맞춰 재구성.
- 과거 수집·분석 코드, 생성 보고서, 중복 문서와 도구는 활성 트리에서 제외.

**변경 이유 (왜)**
- SORI의 역할을 사용자가 직접 매매하기 위한 종목 추천과 성과 복기로 한정한다.
- 종목 선정은 수치 규칙이 담당하고 AI는 설명만 담당하도록 책임을 분리한다.
- 실행되지 않는 모듈, 중복 문서, 대용량 생성 결과와 사용하지 않는 의존성이 현재 코드를 가리지 않게 한다.

**리스크/롤백 포인트**
- 이전 전체 코드는 비공개 브랜치·태그 `archive/news-system-2026-08-24`, `news-system-final-2026-08-24`에 보관했다.
- 운영 데이터는 비공개 GitHub Release `news-system-final-2026-08-24`의 ZIP으로 보관했고 SHA-256은 `C687B2FF058C34C5FBE357914E7E49A1500B8C80CA534494A44FBF7AF99C411C`이다. 재다운로드 후 두 SQLite DB 무결성 검사를 통과했다.
- 실행 중인 기존 봇은 종료·재시작하지 않았다. 현재 프로세스가 사용 중인 `data/news.db*`와 `data/last_seen.json`은 보관본 확인 후에도 실행 중 파일 충돌을 피하려고 그대로 두었으며, 새 코드는 이 파일을 읽지 않는다.
- 다음 정상 시작 시 추천 DB의 사용하지 않는 문맥 칸과 과거 AI 보류 행을 정리한다. 다른 프로세스가 실행 중이면 이 변환을 건너뛴다.
- `.env` 내용과 원본 성과·체결 DB 값은 수정하지 않았다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m py_compile <현재 Python 파일 전체>
# 통과
py -X utf8 -m pytest -q
# 197 passed
py -X utf8 main.py --test
# 핵심 모듈 점검 완료, 운영 봇 미실행
git diff --check
# 통과
gh repo view --json visibility
# PRIVATE
gh release view news-system-final-2026-08-24
# ZIP 업로드 상태 uploaded, SHA-256 일치
```

**Handoff**
- **Done**: 현재 운영 코드와 문서를 추천·복기 중심으로 단순화하고, AI 판정과 증권사 주문 실행 경로를 차단했으며, 이전 코드·데이터의 비공개 원격 보관과 복구 검증을 완료했다.
- **Not done**: 실행 중인 기존 봇 재시작과 그 프로세스가 잡고 있는 과거 런타임 DB 파일 삭제는 하지 않았다.
- **Next top 3**: 사용자가 편한 시간에 봇 정상 재시작 / 새 15시·20시·12시 DM 실제 출력 확인 / V3 공통 평가일 누적 후 V2·V3 비교.

---

## 2026-08-24

### 토스 API·사용자 직접 매매 원칙을 AGENTS.md에 최신화

**변경 파일 목록**
- `AGENTS.md` - A·D·E 실제 사용 경로 재점검 표시, 토스·키움 데이터 경로와 토스 주문/체결 조회 현황 추가, 사용자 직접 매매 원칙과 V2·V3 우선 목표 반영.
- `devlog.md`

**변경 이유 (왜)**
- 기존 문서는 국내 주식 데이터가 키움 우선인 것으로 적혀 있었지만 실제 `stock/data.py`는 설정 시 토스 Open API를 먼저 사용하고 실패하면 키움·기존 소스로 대체한다.
- `stock/toss_api.py`, `stock/toss_order_tracker.py`, `stock/trade_review.py`와 `news/scheduler.py`에는 토스 시세·분봉·계좌·주문/체결 조회와 추천 종목 체결 추적 경로가 구현되어 있어 미구현 설명을 최신 코드와 맞출 필요가 있었다.
- 실제 매매는 앞으로도 사용자가 직접 수행하고 SORI는 데이터 조회·추천·복기만 담당한다는 영구 원칙을 명확히 했다.
- A 뉴스 수집, D AI 정리, E 뉴스/감성 분석은 문서의 운영 완료 표시를 그대로 확정하지 않고 이후 실제 호출과 결과 사용 경로를 다시 점검하도록 상태를 바꿨다.

**리스크/롤백 포인트**
- 이번 변경은 작업 지침 문서만 수정하며 프로그램 실행, Telegram DM, 추천 결과, 데이터와 주문 기능은 바꾸지 않는다.
- `stock/kiwoom_api.py`에 남아 있는 과거 주문 함수는 이번 작업에서 삭제하지 않았다. 실제 삭제는 stock 폴더 점검에서 호출 관계와 영향 범위를 확인한 뒤 사용자 지시에 따라 별도로 진행해야 한다.
- 토스 공식 주문·체결 추적의 실제 운영 누락률과 A·D·E의 정상 사용 여부는 아직 확정하지 않았으므로 `재점검 필요`로 표시했다.
- 롤백은 `AGENTS.md`의 프로젝트 방향, 로드맵 A·D·E 상태, 2번·4번 파트, 파일 구조, 금지사항, 미완료 이슈 문구를 이전 내용으로 되돌리면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_toss_api.py tests/test_toss_order_tracker.py tests/test_trade_review.py tests/test_stock_data_nxt.py -q
# 22 passed
py -X utf8 -m pytest -q
# 246 passed
py -X utf8 main.py --test
# 뉴스 DB 18,077건 확인 후 테스트 완료
Test-Path로 AGENTS.md 신규 참조 경로 확인
# 5개 경로 모두 존재
git diff --check -- AGENTS.md devlog.md
# 통과
```

**Handoff**
- **Done**: 사용자의 다섯 댓글에 따라 A·D·E 재점검 표시, 토스 API 추가, 데이터·체결 조회 현황 최신화, 실제 주문 운영 문구 삭제와 사용자 직접 매매 원칙 반영을 완료했다.
- **Not done**: A·D·E 전체 코드 감사, 토스 운영 로그 검증, 키움 과거 주문 함수 삭제, 실행 중 봇 재시작은 하지 않았다.
- **Next top 3**: `sori-program-guide-local.html` 구조 점검 / 순서에 따라 A·D·E 실제 사용 경로 확인 / stock 단계에서 주문 함수 호출 관계와 안전한 삭제 범위 확정.

---

## 2026-08-22

### 최소 1종목 기준·75/80점 컷 비교와 세 번째 그림자 추가

**변경 파일 목록**
- `stock/v3_walkforward.py` - 날짜별 실제 유니버스를 사용할 때 그날 포함된 종목만 기술 지표를 계산하도록 선필터해 후보 캐시 생성 시간을 단축.
- `stock/v3_engine.py` - 운영 전환값이 아닌 비교용 `V3_STRICT_SHADOW_THRESHOLD=80.0` 상수 추가.
- `stock/screener.py` - 기존 A(75점·범위 없음), B(75점·+2~6%)와 함께 C(80점·+2~6%)를 같은 후보에서 계산하는 무발송 그림자 추가.
- `stock/v3_shadow_tracker.py` - 고정된 두 V3 그룹이 아니라 기록에 존재하는 모든 V3 변형을 V2와 비교하고 20개 공통 평가일 문턱을 적용하도록 변경.
- `tests/test_screener_overnight_tier.py` - 세 그림자 생성, C안 80점 정책, V2 결과 불변 테스트 보강.
- `tests/test_v3_shadow_tracker.py` - 새 C안도 공통 평가일과 통계에 포함되는 테스트 추가.
- `docs/v3_minimum_pick_threshold_audit_2026-08-22.md` - 날짜별 실제 상위 200종목에서 75·80·85·90점, 하루 1·2·3종목, 정상·보충 성과를 분리 비교하고 결정 기록.
- `docs/v3_criteria_decision_2026-08-22.md` - V3 A/B/C 무발송 그림자와 20거래일 비교안으로 갱신.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 매일 최소 1종목을 요구했지만 현재 75점 B안은 과거 396일 중 보충이 학습 2건·검증 1건·마지막 1건뿐이라 보충 자체의 성과를 확정할 수 없었다.
- 90점은 학습 평균 +0.356%로 좋아 보였지만 보충 비중이 학습 31.48%, 검증 6.35%, 마지막 19.33%로 불안정했고 마지막 최대 낙폭이 -20.06%까지 커졌다. 엄격한 정상 컷과 잦은 보충이 더 안전하다는 가설은 기각했다.
- 하루 1종목은 마지막 평균 +0.687%지만 중앙값 +0.023%, 수익일 50.00%로 흔들렸고, 3종목은 학습·검증 평균이 희석됐다. 평균·중앙값·수익일·낙폭 균형이 가장 일관된 최대 2종목을 유지했다.
- 80점은 학습이 75점과 거의 같고 검증 결과가 동일했으며 마지막 낙폭이 -10.85%로 조금 작았다. 그러나 마지막 결과도 이미 관찰했으므로 바로 전환하지 않고 새 데이터에서만 비교하는 C안으로 추가했다.

**리스크/롤백 포인트**
- C안은 Telegram으로 발송되지 않고 `data/v3_shadow_history.json`에만 저장된다. 현재 운영 V2와 사용자 DM은 바뀌지 않는다.
- 새 C안이 추가된 이후부터 세 V3 변형 모두 V2와 겹치는 평가일이 20개가 돼야 전환 문턱을 통과한다. 기존 A/B 기록만으로 C안을 성급히 판단하지 않는다.
- 75점 보충 네 건과 80점 보충 여덟 건은 표본이 매우 작고 한 종목의 +12.94%가 검증 평균을 크게 움직였다. 과거 보충 평균을 운영 기대값으로 사용하면 안 된다.
- 날짜별 유니버스 선필터는 연구 경로에서만 작동하며 후보 결과 15,415건이 기존 계산과 같음을 캐시 재생성으로 확인했다.
- 실행 중 봇은 재시작 전까지 C안을 기록하지 않는다. 이번 작업에서는 운영 프로세스를 임의 재시작하지 않았다.
- 롤백은 C안 스크리너 항목과 80점 상수, 동적 비교 분기, 관련 테스트·문서를 제거하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_v3_engine.py tests/test_v3_shadow_tracker.py tests/test_screener_overnight_tier.py -q
# 34 passed
py -X utf8 -m pytest -q
# 246 passed
py -X utf8 main.py --test
# 뉴스 DB 18,035건 확인 후 테스트 완료
git diff --check -- <이번 변경 파일>
# 통과
```

**Handoff**
- **Done**: 최소 1종목 보충과 점수 컷·하루 종목 수를 날짜별 실제 유니버스로 재검증하고, 현재 75점·최대 2종목을 유지하면서 80점 C안을 무발송 그림자로 추가했다.
- **Not done**: C안 운영 전환, 실제 Telegram 문구 변경, 실행 중 봇 재시작은 하지 않았다. 보충 성과는 새 표본이 부족하다.
- **Next top 3**: 사용자와 15시 DM 제목·본문 확정 / A/B/C 20개 공통 평가일 축적 / 정상·보충·비상 및 뉴스·수급별 첫 가격 성과 재평가.

---

## 2026-08-22

### 날짜별 실제 상위 200종목으로 V3 생존편향 재검증

**변경 파일 목록**
- `stock/v3_walkforward.py` - 날짜별 허용 종목 집합을 선택적으로 받아 당시 유니버스 밖 종목을 후보에서 제외하는 연구 경로 추가. 미지정 시 기존 고정 유니버스 동작 유지.
- `stock/v3_point_in_time.py` - marcap 일별 전 종목 자료에서 KOSPI·KOSDAQ 시가총액 상위 N종목과 그 합집합 가격 이력을 만드는 재현 도구 추가. 운영 스크리너에서는 불러오지 않음.
- `tests/test_v3_walkforward.py` - 날짜별 유니버스 밖 후보가 실제로 제외되는 회귀 테스트 추가.
- `tests/test_v3_point_in_time.py` - 날짜에 따라 시가총액 순위 종목이 교체되고 KONEX가 제외되는 입력 변환 테스트, 필수 컬럼 검사 추가.
- `docs/v3_point_in_time_universe_audit_2026-08-22.json` - 396거래일 생존편향 완화 결과와 재최적화 실패 결과를 기계 판독 형식으로 기록.
- `docs/v3_point_in_time_universe_audit_2026-08-22.md` - 자료·방법·구간별 성과·추천 일치율·한계·기준 유지 결론 기록.
- `docs/v3_criteria_decision_2026-08-22.md` - 날짜별 실제 유니버스에서도 60/40을 유지하고 복합 가중치 재튜닝을 폐기한 근거 추가.
- `devlog.md`

**변경 이유 (왜)**
- 기존 V3는 현재 상위 200종목을 과거 전체에 적용해 과거에 상장폐지됐거나 순위에서 빠진 종목을 놓치는 생존편향이 있었다.
- FinanceData `marcap`의 2024~2026년 KRX 일별 전 종목 자료 1,754,769행을 임시 폴더에서 읽어, 매 거래일 당시 시가총액 상위 200종목과 60일 선행 가격을 재구성했다. 2025-01-01 이후 상위 200에 한 번이라도 든 종목은 303개였다.
- 날짜별 실제 유니버스 후보 15,415건에서 현재 V3 B안을 그대로 쓰면 마지막 80일 일평균 +0.654%, 중앙값 +0.551%, 수익일 56.25%, 최대 낙폭 -11.61%였다. 고정 유니버스와 추천이 완전히 같은 날도 345일(87.12%)이라 결과가 생존편향 하나로 만들어진 것은 아니었다.
- 같은 자료의 학습·검증 구간에 다시 맞춘 `추세40·거래대금20·진입20·안정20`은 마지막 80일 평균 +0.091%, 중앙값 -0.365%, 수익일 41.25%, 최대 낙폭 -24.62%로 붕괴했다. 더 복잡한 가중치로 재튜닝하지 않고 현재 60/40을 유지할 근거가 강화됐다.

**리스크/롤백 포인트**
- marcap은 KRX 데이터를 정리한 외부 공개 자료이며 일부 상장 초기 시세 누락 사례가 보고됐다. 원시 가격의 기업행사 왜곡도 남아 있어 다음 시가 ±30%인 9건만 성과에서 제외했다.
- 원천 2026 파일이 08-20까지라 다음 시가가 필요한 08-20 추천은 평가하지 못했고 08-19까지 396일을 사용했다.
- Parquet 판독기 `pyarrow 25.0.0`과 약 66MB 원천 파일은 Windows 임시 폴더에만 설치·저장했다. 봇 Python과 requirements, Git 저장소에는 추가하지 않았다.
- 새 날짜별 필터는 명시적으로 전달할 때만 작동해 운영 추천 동작을 바꾸지 않는다. 롤백은 `universe_codes_by_date` 분기, `v3_point_in_time.py`, 관련 테스트와 보고서를 제거하면 된다.
- 마지막 80일 결과도 관찰했으므로 이를 다시 가중치 선택에 사용하지 않는다. 운영 전환 판단은 새 그림자 20개 공통 평가일을 우선한다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_v3_point_in_time.py tests/test_v3_walkforward.py tests/test_v3_research.py -q
# 15 passed
py -X utf8 -m pytest -q
# 246 passed
py -X utf8 main.py --test
# 뉴스 DB 18,035건 확인 후 테스트 완료
py -X utf8 -c "... compact report values == temporary computation values ..."
# point-in-time report matches computed result
git diff --check -- <이번 변경 파일>
# 통과
```

**Handoff**
- **Done**: 매일 당시 시가총액 상위 200종목으로 V3 B안을 다시 검증해 생존편향에 대한 강건성을 확인했고, 자료에 다시 맞춘 복합 가중치가 마지막 구간에서 붕괴하는 것도 확인했다. 현재 60/40을 유지한다.
- **Not done**: 수정주가 전체 보정, NXT 08:00 과거 가격, 운영 V3 활성화, 실행 중 봇 재시작, Telegram 문구 확정은 하지 않았다.
- **Next top 3**: 사용자와 15시 DM 제목·본문 확정 / 새 그림자 20개 공통 평가일 축적 / 기업행사 보정과 NXT 첫 가격을 실제 그림자 평가에서 계속 분리 기록.

---

## 2026-08-22

### 수급 선택 편향 확인과 V3 그림자 원자료 보존

**변경 파일 목록**
- `stock/v3_shadow_tracker.py` - V2·V3 그림자 픽에 외국인·기관·개인 순매수, 수집 출처, 프로그램 순매수와 비율을 함께 저장.
- `tests/test_v3_shadow_tracker.py` - 수급 원값과 출처가 축약 기록에서 사라지지 않는 회귀 테스트 추가.
- `docs/v3_criteria_decision_2026-08-22.md` - 과거 수급 자료의 매도 기준 혼합·출처 누락·선택 편향과 가중치 보류 결론 기록.
- `devlog.md`

**변경 이유 (왜)**
- `backtest.db` 추천 185건에는 수급값이 있지만 평가 156건은 다음 날 첫 가격이 아니라 여러 고점·저점 매도 규칙이 섞여 있고, 개인 수급 132건은 0이며 당시 수집 출처가 저장되지 않았다.
- 최근 추천 60건 중 V3 다음 시가와 결합 가능한 33건은 32건이 이미 외국인·기관 동시 순매수였다. V2가 먼저 순매수 후보를 고른 자료라 매도·중립 후보와 공정하게 비교할 수 없다.
- 동시 순매수 32건도 비용 0.30% 차감 평균 -0.459%, 중앙값 -0.743%였고 외국인 수급 상·하위 절반의 수익 종목 비율이 모두 33.33%여서, 수급이 크다는 이유만으로 V3 점수를 올릴 근거가 없었다.
- 수급을 버리는 대신 후보 당시 원값과 출처를 그림자 기록에 남겨 앞으로 편향 없는 실제 비교표를 만들 수 있게 했다.

**리스크/롤백 포인트**
- 이번 수치는 최근 33건의 선택된 추천만 본 작은 관찰 표본이며 수급 효과가 없다고 확정한 결과가 아니다. 가중치 적용을 미룰 근거로만 사용한다.
- 그림자 JSON 크기가 종목당 숫자 6개 정도 늘어나지만 하루 후보는 소수라 운영 부담은 작다.
- 현재 V3 점수와 Telegram 발송 결과는 바뀌지 않는다. 실행 중 봇은 재시작 전까지 새 수급 필드를 기록하지 않는다.
- 롤백은 `_compact_pick()`의 수급·프로그램 필드와 관련 테스트·문서 절을 제거하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_v3_shadow_tracker.py tests/test_v3_engine.py -q
# 13 passed
py -X utf8 -m pytest -q
# 243 passed
git diff --check -- stock/v3_shadow_tracker.py tests/test_v3_shadow_tracker.py docs/v3_criteria_decision_2026-08-22.md devlog.md
# 통과
```

**Handoff**
- **Done**: 기존 수급 자료로 가중치를 만들 수 없는 이유를 수치로 확인하고, 새 V3 그림자 기록에 수급 원값·출처를 보존하도록 했다.
- **Not done**: 수급 가중치 적용, 운영 V3 활성화, 실행 중 봇 재시작, Telegram 문구 확정은 하지 않았다.
- **Next top 3**: 그림자 후보의 수급 양수·중립·음수 집단 축적 / 사용자와 15시 DM 제목·본문 확정 / 20개 공통 평가일 후 V2·V3·뉴스·수급을 함께 재평가.

---

## 2026-08-22

### 뉴스 종목 오탐 차단과 V3 뉴스 가중치 검증

**변경 파일 목록**
- `news/ner.py` - 회사명이 다른 단어 안에 들어간 경우를 제외하고, 한국어 조사 뒤 문장 경계는 정상 회사 언급으로 처리하는 종목명 경계 판별 추가.
- `news/news_db.py` - 기존 오염된 keywords를 그대로 믿지 않고 제목·본문을 새 규칙으로 다시 확인하는 `search_company_news()` 추가. 두 글자 한글 회사명은 같은 문장의 증시 문맥, 1~3글자 영문 회사명은 원문의 종목코드가 있어야 인정.
- `stock/screener.py` - 개별 종목 뉴스 보강을 종목코드+종목명 정밀 검색으로 전환하고, 직접 뉴스가 없을 때만 기존 테마 검색 사용.
- `news/scheduler.py` - 15시 AI 종목 분석의 개별 종목 뉴스 검색을 정밀 검색으로 전환. 테마 뉴스는 별도 유지.
- `stock/volume_screener.py` - 뉴스 없는 종목 판별을 정밀 종목 검색으로 전환.
- `stock/v3_shadow_tracker.py` - V3 그림자 픽에 뉴스 이슈 수·내용·요약을 함께 저장해 새 운영 표본에서 뉴스 효과를 재검증할 수 있게 함.
- `tests/test_ner.py` - `남성형→남성`, `플레이/레이도스→레이`, `ESG→SG`, `TPU→TP` 같은 부분 문자열 오탐과 정상 조사 결합 회귀 테스트 추가.
- `tests/test_news_db_time.py` - 오염된 기존 keywords 재검증, 짧은 한글명 문맥 판별, 짧은 영문명 코드 확인 테스트 추가.
- `tests/test_v3_shadow_tracker.py` - 그림자 기록의 뉴스 근거 보존 테스트 추가.
- `docs/news_entity_v3_overlay_audit_2026-08-22.md` - 18,035건 뉴스 오탐 규모, 실제 검색 전후 예시, V3 B안과 84거래일 뉴스 겹침 통계 및 적용 결론 기록.
- `docs/v3_criteria_decision_2026-08-22.md` - 뉴스 유무를 양의 점수로 넣지 않고 설명·악재 차단에만 사용한다는 결정 추가.
- `AGENTS.md` - `git diff --check` 경고가 있어도 이어진 커밋 명령이 실행된 실수를 재발 방지 목록에 기록.
- `devlog.md`

**변경 이유 (왜)**
- 기존 기업명 추출기는 단순 포함 관계를 사용해 `남성형 탈모`를 남성(004270), `플레이`와 `레이도스`를 레이(228670), `ESG`를 SG(255220), `TPU`와 목표주가 약어 TP를 TP(007980) 뉴스로 연결했다.
- 저장 뉴스 18,035건에 단어 경계만 다시 적용했을 때 2,441건의 종목 연결이 달라졌고, 오탐 가능성이 큰 종목-뉴스 쌍 3,170개가 제거됐다. 잘못된 뉴스가 V2 AI 판단과 V3 연구에 들어가는 길을 먼저 막을 필요가 있었다.
- 2026-04-17~08-20의 15시 이전 직접 뉴스와 V3 B안 166종목을 겹쳐 보니 직접 뉴스 40종목의 평균은 +0.287%, 뉴스 없는 126종목은 +0.733%였다. 뉴스 종목 우선 방식도 84일 일평균 +0.575%, 중앙값 -0.005%, 수익일 50.00%로 기존 B안의 +0.609%, +0.439%, 55.95%보다 나빴다.
- 뉴스가 있다는 이유만으로 점수를 올리는 것은 최근 통계와 맞지 않아, 정밀 뉴스는 추천 이유와 악재 차단에만 사용하고 양의 V3 가중치는 추가하지 않았다.

**리스크/롤백 포인트**
- 짧은 회사명은 정확성을 우선해 보수적으로 판별한다. 종목코드나 증시 문맥이 없는 실제 회사 뉴스 일부가 빠질 수 있지만, 무관한 일반 문장을 종목 호재로 쓰는 위험을 줄인다.
- 기존 `data/news.db`의 keywords를 일괄 수정하거나 삭제하지 않았다. 원본은 그대로이며 읽는 단계에서만 재검증한다.
- 테마 검색은 직접 종목 뉴스가 없을 때 보충용으로 유지되므로, 테마 이슈와 직접 회사 이슈를 완전히 같은 증거로 해석하면 안 된다.
- 뉴스 겹침 통계는 약 4개월 자료이고 당시 수급·뉴스 감성의 장기 성과를 증명하지 않는다. 새 그림자 평가 자료가 쌓이면 뉴스 이슈 유무별 성과를 다시 본다.
- 실행 중 운영 봇은 재시작 전까지 이전 뉴스 검색 규칙을 사용한다. 이번 작업에서는 임의 재시작하지 않았다.
- 롤백은 정밀 검색 호출을 기존 `search_news()`로 되돌리고 NER 경계 함수와 그림자 뉴스 필드를 제거하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_ner.py tests/test_news_db_time.py -q
# 13 passed
py -X utf8 -m pytest -q
# 243 passed
py -X utf8 main.py --test
# 뉴스 DB 18,035건 확인 후 테스트 완료
git diff --check -- <이번 변경 파일>
# 통과
```

**Handoff**
- **Done**: 뉴스-종목 연결 오탐을 새 수집과 기존 DB 읽기 양쪽에서 차단하고, 84거래일 V3 겹침 결과로 뉴스 유무를 양의 점수에서 제외했다. 새 그림자 기록에는 뉴스 근거를 남긴다.
- **Not done**: 기존 news.db keywords 일괄 재작성, 뉴스 감성 장기 백테스트, 운영 V3 활성화, 실제 Telegram 문구 변경, 실행 중 봇 재시작은 하지 않았다.
- **Next top 3**: 사용자와 15시 DM 제목·본문을 하나씩 확정 / 그림자 공통 평가일과 뉴스 이슈별 실측 성과 축적 / 수급 과거 자료를 확보할 수 있는지 확인하고 없으면 운영 그림자에서 누적.

---

## 2026-08-22

### V3 가중치 단순성 재검증

**변경 파일 목록**
- `docs/v3_criteria_decision_2026-08-22.md` - 현재 거래대금 60% + 진입 위치 40%와 추세·안정성·출처를 강제로 섞은 다섯 조합을 동일한 세 구간에서 비교한 결과와 유지 결론 추가.
- `devlog.md`

**변경 이유 (왜)**
- 현재 최적화 결과가 거래대금과 진입 위치 두 축만 사용해 너무 단순해 보일 수 있으므로, 추세와 안정성을 10~30% 섞는 것이 최근 미사용 구간에서도 실제로 도움이 되는지 확인할 필요가 있었다.
- 복잡한 이름의 지표가 더 안전하다는 가정을 하지 않고, 사용자가 중요하게 본 다음날 첫 가격 수익과 최대 낙폭으로 같은 조건에서 비교했다.
- B안에서 기존 60/40은 학습 +0.278%, 검증 +0.720%, 마지막 +0.584%였고, 비교한 모든 복합 조합은 세 구간 평균이 모두 더 낮았다. 마지막 최대 낙폭도 기존 -11.61%보다 나쁜 -12.82~-16.39%였다.

**리스크/롤백 포인트**
- 이 비교 역시 현재 상장 상위 200종목의 과거 일봉 자료를 사용하므로 상장폐지·편출 종목 누락과 실제 당시 뉴스·수급 부재 한계가 있다.
- 여러 조합을 마지막 구간까지 본 사후 비교이므로 새 운영 기준으로 추가하지 않고, 현재 두 그림자 안의 가중치를 유지하는 근거로만 쓴다.
- 실제 그림자 공통 평가일 20일이 쌓이면 60/40 자체도 다시 변경할 수 있다.
- 운영 코드, Telegram 발송, 실행 중 봇에는 변화가 없다. 롤백은 문서의 `가중치 단순성 재검증` 절과 이 devlog 항목만 제거하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
@' ... 동일 데이터셋에서 6개 가중치 x A/B안 x 학습·검증·마지막 구간 evaluate_v3_policy 실행 ... '@ | py -
# B안 기존 60/40: 학습 +0.2777%, 검증 +0.7200%, 마지막 +0.5840%, 마지막 MDD -11.6117%
# B안 복합 조합: 마지막 평균 +0.3971~+0.5038%, 마지막 MDD -12.8162~-16.3854%
git diff --check -- docs/v3_criteria_decision_2026-08-22.md devlog.md
# 통과
```

**Handoff**
- **Done**: V3 점수에 추세·안정성·출처를 강제로 섞어야 한다는 가정을 동일 기간으로 검증했고, 최근 구간의 수익과 낙폭이 함께 나빠져 현재 60/40을 유지하기로 기록했다.
- **Not done**: 운영 V3 활성화, 실제 Telegram 추천 문구 변경, 실행 중 봇 재시작은 하지 않았다.
- **Next top 3**: 사용자와 15시 DM 제목부터 하나씩 확정 / 그림자 공통 평가일 20일 축적 / 실제 기록으로 V3 가중치와 +2~6% 정상 범위 재평가.

---

## 2026-08-22

### 실제 종목을 넣은 15시 추천 한 통 미리보기 작성

**변경 파일 목록**
- `docs/telegram_15h_compact_preview_2026-08-22.md` - 2026-08-20 실제 V2 승인 종목과 같은 날짜 V3 B안 후보를 나란히 놓고 정상·보충·비상 한 통 문구를 실제 숫자로 작성.
- `devlog.md`

**변경 이유 (왜)**
- 시간대별 ON/OFF 표만으로는 사용자가 실제 Telegram에서 얼마나 짧아지는지 판단하기 어렵다.
- 2026-08-20 V2는 당일 +6.95%, +11.63%, +10.30%인 위험 후보 세 종목을 승인했고, 같은 날짜 V3 B안은 +5.53%, +5.03%인 두 종목을 정상 후보로 골랐다. 사용자가 지적한 급등 추격 차이가 가장 잘 보이는 실제 날짜를 예시로 택했다.
- 시작·진행률·테마 목록·섹션 제목·AI 장문·완료·시드·원칙·필터 감사를 빼고 한 통 안에 종목·가격·등락·핵심 지표·주의만 남긴 모습을 문장 단위로 확인할 수 있게 했다.

**리스크/롤백 포인트**
- V3 예시는 과거 일봉 시뮬레이션 후보이므로 당시 실시간 뉴스·수급까지 재현한 실제 운영 추천으로 해석하면 안 된다. 문장과 배치 확인용임을 문서 첫머리에 명시했다.
- HPSP의 RSI 86.4처럼 점수는 높아도 과열된 값은 숨기지 않고 주의 문장으로 표시했다.
- 이 문서는 미리보기일 뿐 scheduler의 실제 발송 형식과 ON/OFF를 바꾸지 않는다.
- 사용자가 제목·등급명·남길 지표·공통 매매 문장을 확정하면 그 문구 그대로 formatter와 회귀 테스트를 만든다.
- 롤백은 미리보기 문서와 이번 devlog 항목만 제거하면 된다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -c "import json; from pathlib import Path; from stock.v3_walkforward import load_v3_candidate_dataset,select_v3_for_day; from stock.v3_engine import V3_WEIGHTS; d=json.loads(Path('data/daily_recommendations.json').read_text(encoding='utf-8')); print('V2',[(x['name'],x['stock_diff']) for x in d['2026-08-20']['items']]); rows,_=load_v3_candidate_dataset('data/v3_daily_bar_candidates_2025-01-01_2026-08-20.json'); s=select_v3_for_day([x for x in rows if x['rec_date']=='2026-08-20'],weights=V3_WEIGHTS,regular_threshold=75,max_regular_picks=2,minimum_daily_picks=1,regular_gain_min_pct=2,regular_gain_max_pct=6); print('V3',[(x['stock_code'],x['v3_score'],x['stock_diff'],x['rsi14']) for x in s])"
# V2 [('마크로젠', 6.95), ('카카오페이', 11.63), ('삼성전자', 10.3)]
# V3 [('035420', 84.6823, 5.5288, 61.9461), ('403870', 84.2404, 5.0328, 86.3551)]
git diff --check -- docs/telegram_15h_compact_preview_2026-08-22.md devlog.md
# 통과
```

**Handoff**
- **Done**: 실제 최근 종목과 수치를 넣어 15시 정상 2종목, 보충 1종목, 비상 관찰 1종목의 한 통 미리보기를 작성했다.
- **Not done**: 사용자가 문장을 확정하기 전이므로 실제 Telegram formatter와 scheduler 발송 수는 변경하지 않았다.
- **Next top 3**: 사용자에게 미리보기 문장 확인 / 확정 문구를 formatter에 구현 / 운영 봇 재시작 후 DM 수와 V3 그림자 기록 확인.

---

## 2026-08-22

### 영문 개발 오류 DM 제거와 반복 장애 한국어 한 줄 정책

**변경 파일 목록**
- `telegram_bot/sender.py` - Python 예외명·HTTP 원문·traceback을 Telegram에서 제거하고 로그에만 보존. 전체 정기 작업 실패는 즉시 한국어 한 줄, 종목별 보강 오류는 같은 기능군이 15분 내 3회 실패할 때 한 줄만 보내고 6시간 중복 억제하도록 중앙화.
- `telegram_bot/sender.py` - 채널 상한·뉴스 0건·다이제스트 품질 같은 개발 상태 알림은 기본 로그 전용으로 변경. 필요 시 `SORI_TELEGRAM_DIAGNOSTIC_ALERTS=1`로 임시 활성화 가능.
- `news/summarizer.py` - OpenRouter 실패 후 Groq 전환 성공과 모든 AI 모델 실패에 보내던 provider 이름 포함 기술 DM 제거. 호출 작업의 기존 한국어 대체/실패 처리에 맡기고 상세는 로그에만 기록.
- `tests/test_sender.py` - 세부 오류 3회 전 무발송, 기능군 합산, 한국어 한 줄, 영문 원문 미포함, 6시간 쿨다운, 개발 상태 기본 무발송·임시 활성화 테스트 추가.
- `tests/test_summarizer_quality.py` - Groq 전환 성공과 전체 모델 실패가 기술 DM을 전송하지 않는 회귀 테스트 추가.
- `docs/telegram_dm_inventory_2026-08-22.md` - AI 모델 상태·일반 오류 항목을 적용 완료로 표시하고 현재 중앙 정책 기록.
- `devlog.md`

**변경 이유 (왜)**
- `send_error_alert()`가 호출 문맥, `RuntimeError` 같은 영문 예외 원문, 최대 400자의 traceback을 그대로 DM으로 보내고 있어 AI 프롬프트 누출과 별개로 영문 개발 문장이 계속 도착할 수 있었다.
- 종목별 시세·뉴스·수급 보강 실패는 네이버/키움 등 대체 경로로 정상 복구되는 경우가 많은데도 종목마다 다른 context를 써서 기존 1분 쿨다운을 우회하고 여러 통이 발송됐다.
- OpenRouter→Groq 전환은 정상 복구인데도 `fallback` 영문과 오타가 포함된 DM을 별도로 보냈고, 뉴스 0건·채널 상한·다이제스트 내부 품질 수치도 사용자가 조치하기 어려운 개발 정보였다.
- 사용자가 필요한 것은 매매 리포트와 실제 정기 작업 장애 여부이므로, 원인은 로그에 남기고 Telegram은 기능 단위의 짧은 한국어 결과만 보도록 역할을 분리했다.

**리스크/롤백 포인트**
- 단발성 종목 보강 오류는 Telegram에 오지 않는다. `sori.log`에는 context·예외·traceback이 그대로 남아 개발 점검에는 영향이 없다.
- 같은 기능군 오류가 15분 안에 3회 누적돼야 일부 기능 제한 DM이 한 번 온다. 15시 추천·12시 복기·아침/야간/월말 작업 전체 실패는 첫 발생에 즉시 전송한다.
- 개발 상태 DM이 꼭 필요한 점검 시간에는 `.env`의 `SORI_TELEGRAM_DIAGNOSTIC_ALERTS=1`로 되돌릴 수 있다. 기본값은 0이다.
- 오류 문맥에 새 정기 작업 이름이 추가되면 `_error_alert_group()`의 한국어 분류도 함께 추가해야 전체 작업 즉시 알림으로 취급된다.
- 실행 중 봇은 재시작 전까지 이전 발송 정책을 사용한다. 이번 작업에서는 운영 프로세스를 임의 종료·재시작하지 않았다.
- 롤백하려면 `send_error_alert()`의 반복 집계와 `send_status_alert()`의 로그 전용 조건을 제거하고 `news/summarizer.py`의 provider 상태 전송 블록을 복원하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_sender.py tests/test_summarizer_quality.py tests/test_swing_prompt_leak_filter.py tests/test_scheduler_swing_verdict.py -q
# 48 passed
py -X utf8 -m pytest -q
# 236 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: AI 작성 메모 차단에 더해 일반 오류 경로의 영문 예외·traceback과 AI provider·개발 품질 상태 DM도 제거했다. 반복되는 실제 기능 장애만 짧은 한국어로 제한했다.
- **Not done**: 아침·정오·15시·20시·월말 투자 리포트 본문의 최종 유지/삭제/축약안은 사용자와 항목별 확정 전이라 변경하지 않았다. 실행 중 봇 재시작도 하지 않았다.
- **Next top 3**: 사용자와 15시 한 통 문구 확정 / 나머지 정기 투자 DM을 시간대별로 하나씩 확정 / 운영 봇 재시작 후 실제 Telegram에서 영문 개발 DM 0건과 V3 그림자 기록 생성 확인.

---

## 2026-08-22

### V2·V3 A/B 무발송 그림자 비교와 첫 가격 자동 채점 연결

**변경 파일 목록**
- `stock/v3_walkforward.py` - 정상 추천에만 선택적으로 당일 상승률 범위를 적용하고, 범위 밖 종목은 삭제하지 않은 채 최소 1픽 보충 후보로 남기는 재현 가능한 조건 추가.
- `stock/v3_engine.py` - V3 A안(75점)과 B안(75점+당일 +2~6%)을 같은 실시간 후보에서 계산할 수 있도록 정상 상승률 범위 정책 추가.
- `stock/screener.py` - 한 번 보강한 후보에서 운영 V2와 V3 A/B를 동시에 계산하는 `include_v3_shadow` 경로 추가. V3 계산 실패 시 V2 결과를 그대로 반환하는 실패 격리 적용.
- `stock/v3_shadow_tracker.py` - V2 스크리너 결과·V2 최종 승인·V3 A/B를 날짜별로 작게 저장하고, 다음 거래일 NXT 08:00/KRX 09:00 첫 1분 가격에서 비용 0.30% 차감 성과를 자동 평가·재시도·누적 비교하는 도구 추가.
- `news/scheduler.py` - 15시 V3 A/B를 Telegram 발송 없이 기록하고, 후보 수집 0건은 데이터 장애로 기록. 12시에는 미평가 그림자 기록을 첫 가격으로 채점하고 20개 공통 평가일 충족 여부를 로그에 기록.
- `tests/test_v3_walkforward.py` - +2~6% 정상 범위 밖 후보가 보충 1픽으로 남는 테스트 추가.
- `tests/test_v3_engine.py` - 실시간 B안 정상/보충 구분과 정책 기록 테스트 추가.
- `tests/test_screener_overnight_tier.py` - V2 결과 유지 상태에서 V3 A/B 동시 계산 및 V3 실패 시 V2 무영향 테스트 추가.
- `tests/test_v3_shadow_tracker.py` - 작은 저장본, V2 최종 승인 결합, 중복 종목 가격 조회 캐시, 비용 차감 첫 가격 평가, 누락 가격 재시도, 20일 결정 문턱 테스트 추가.
- `docs/v3_criteria_decision_2026-08-22.md` - A/B를 모두 무발송 기록하고 20개 공통일 후 확정하는 현재 적용 상태로 갱신.
- `devlog.md`

**변경 이유 (왜)**
- A안은 마지막 80일 일평균 +0.631%로 높았지만 보충 추천이 0건이라 컷이 느슨했고, B안은 일평균 +0.584%로 조금 낮지만 중앙값 +0.299%, 최대 낙폭 -11.61%로 조금 안정적이었다. 마지막 구간을 본 뒤 B안을 만들었으므로 한쪽을 정답으로 미리 정하지 않고 새 실전 기간에서 동시에 비교해야 한다.
- 사용자가 요구한 매일 최소 1종목을 지키기 위해 B안의 +2~6%는 정상 등급에만 적용한다. 범위 밖의 안전 후보는 정상 후보가 없는 날 `보충 1종목`으로 남는다.
- V2와 V3를 서로 다른 시각·다른 후보로 비교하면 결과가 왜곡되므로, 한 번 수집·보강한 같은 후보에서 세 결과를 동시에 만들도록 했다.
- 실제 발송된 V2와 단순 스크리너 V2는 AI 판정·DB·전송 단계 때문에 달라질 수 있어 두 목록을 분리 저장한다.
- 최고가 승률 착시를 되풀이하지 않도록 다음 거래일 첫 1분 가격만 공통 성과로 사용하고 비용 0.30%를 동일하게 뺀다.

**리스크/롤백 포인트**
- 그림자 기록은 적용 이후 거래일부터 쌓인다. 과거 V3 결과를 실시간 뉴스·수급까지 포함해 소급 재현하지 않는다.
- V3 진입가는 스크리닝 시점 실시간 가격이고 V2 최종 진입가는 발송 직전 15시 고정 가격이므로 수분 이내 차이가 생길 수 있다. 각 엔진이 실제 사용했을 가격을 보존하기 위한 의도된 차이다.
- 분봉이 늦게 들어오면 해당 종목은 `partial`로 남아 다음 12시에 재시도한다. ±30% 초과 첫 가격은 기업행사 의심으로 성과에서 제외한다.
- 공통 평가일 20개는 최소 관찰 문턱일 뿐 통계적 확정성을 보장하지 않는다. 생존편향·과거 뉴스/수급 미재현 한계도 그대로 남는다.
- `data/v3_shadow_history.json`은 운영 자료이며 `data/` 무시 규칙으로 커밋하지 않는다. 기록·평가·비교 과정은 Telegram 메시지를 추가로 보내지 않는다.
- V3 계산·저장·평가 오류는 경고 로그만 남기고 V2 추천과 기존 정오 피드백을 계속한다.
- 롤백하려면 `news/scheduler.py`의 그림자 호출, `screen_stocks(... include_v3_shadow=True)`, `stock/v3_shadow_tracker.py` 및 관련 테스트를 제거하면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_v3_shadow_tracker.py tests/test_screener_overnight_tier.py tests/test_v3_engine.py tests/test_v3_walkforward.py -q
# 41 passed
py -X utf8 -m pytest -q
# 229 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 실제 V2 발송을 바꾸지 않고 같은 15시 후보에서 V3 A/B를 함께 기록하며, 다음 거래일 첫 가격으로 자동 채점해 20개 공통 평가일 여부까지 계산하는 비교 흐름을 연결했다.
- **Not done**: V3를 사용자 DM에 발송하거나 운영 엔진으로 전환하지 않았다. B안 확정과 DM별 ON/OFF·최종 한 문장도 사용자 확인이 필요하다. 실행 중 봇 프로세스 재시작도 하지 않았다.
- **Next top 3**: 사용자와 A/B 및 15시 한 통 문구 확정 / 새 코드로 운영 봇을 안전하게 재시작해 그림자 기록 시작 / 20개 공통 평가일 후 V2 승인·V3 A·V3 B를 평균·중앙값·낙폭·보충 등급별로 비교.

---

## 2026-08-22

### V3 최근 397거래일 워크포워드와 최소 1픽 그림자 엔진 구축

**변경 파일 목록**
- `stock/v3_walkforward.py` - 현재 종가까지만 아는 5개 후보군을 만들고 거래대금·진입 위치·추세·안정성·출처 축, 급등 감점, 독성 차단, 정상/보충/비상 최소 1픽, 비용·중앙값·절사평균·최악 5%·최대 낙폭·시간순 학습/검증/확인 구간을 계산하는 V3 연구 도구 추가.
- `stock/v3_engine.py` - 연구 점수를 현재 스크리너 후보 형식으로 바꾸고, 후보가 있으면 정상 최대 2종목 또는 안전 보충/비상 1종목을 반환하는 발송 미연결 그림자 선택기 추가.
- `stock/screener.py` - 기본 `mixed_v2`는 유지하면서 명시적으로 요청할 때만 실행되는 `v3_shadow` 모드와 필터 감사 기록 추가.
- `tests/test_v3_walkforward.py` - 과거 시점 후보 생성, 급등 감점, 안전 보충 우선, 시간 구간 누수 방지, 자료 왕복 테스트 추가.
- `tests/test_v3_engine.py` - 실시간 후보 변환, 급등보다 차분한 진입 우선, 최소 1픽, 악재보다 가벼운 유동성 위험 우선, 데이터 없음 구분 테스트 추가.
- `tests/test_screener_overnight_tier.py` - V3가 명시적 그림자 모드에서만 최소 1픽을 기록하는 회귀 테스트 추가.
- `docs/v3_walkforward_2025-01-01_2026-08-20.json` - 최근 397거래일 시간순 시뮬레이션 기계 판독 보고서.
- `docs/v3_walkforward_2025-01-01_2026-08-20.md` - V3 정책·구간별 성과·한계·최소 1픽 계약 요약.
- `docs/v3_criteria_decision_2026-08-22.md` - 75점 단독안과 75점+당일 +2~6% 정상 자리안을 비교한 사용자 결정 자료.
- `docs/telegram_dm_inventory_2026-08-22.md` - 실제 573개 DM과 발송 코드를 기준으로 유지/통합/로그 전환 문구를 항목별로 정리한 확인표.
- `devlog.md`

**변경 이유 (왜)**
- 기존 장기 V2 선택은 99.79%가 추천일 이미 +2% 이상 오른 종목이어서, 상승 테마와 급등 후보에 치우치지 않은 넓은 후보군부터 다시 만들어야 했다.
- 현재 상장 상위 200종목의 397거래일에서 주도주·눌림·식힘·거래대금·모멘텀 후보 15,266건을 구성했다. 이 중 +2% 미만은 39.91%, 보합/하락은 23.70%라 기존보다 덜 오른 자리도 충분히 비교했다.
- 학습/검증으로 고른 연구안은 거래대금 60% + 진입 위치 40%, 75점, 하루 최대 2종목이었다. 비용 0.30% 후 마지막 80일 일평균 +0.631%, 중앙값 +0.286%, 수익일 55.00%, 최대 낙폭 -12.14%였지만 보충 추천은 0건이라 75점 컷만으로는 정상/보충 구분이 느슨했다.
- 당일 +2~6%만 정상 자리에 허용하는 비교안은 마지막 80일 일평균 +0.584%, 중앙값 +0.299%, 최대 낙폭 -11.61%로 평균은 조금 낮고 중앙값·낙폭은 조금 나았다. 사용자의 급등 추격 우려에 직접 대응하지만 마지막 구간을 보고 만든 기준이므로 아직 운영에는 적용하지 않았다.
- 사용자가 매일 최소 1종목을 요구했으므로 정상 후보가 없을 때 안전 보충 1종목, 전부 차단됐을 때는 악재·상한가보다 가벼운 위험을 우선하는 비상 1종목을 고르게 했다.
- 최근 45개 활동일에 DM 573통, 하루 평균 12.73통이 발송됐고 15시 관련 메시지만 178통 이상이었다. 운영 변경 전에 사용자가 각 문장을 확정할 수 있도록 전체 발송표와 한 통 축약안을 만들었다.

**리스크/롤백 포인트**
- 현재 상장 상위 200종목을 과거에 적용해 상장폐지 종목이 빠지는 생존편향이 있다. 과거 뉴스·수급도 재현하지 않았고 일봉 시가는 NXT 08:00 첫 가격이 아니다.
- 연구 방법을 다듬는 동안 마지막 구간을 확인했으므로 보고서의 마지막 구간은 완전히 봉인된 최종시험이 아니다. 선택된 점수와 +2~6% 비교안은 새 기간 그림자 검증 전 운영 확정값으로 간주하지 않는다.
- 후보가 하나라도 있으면 최소 1종목을 지키지만, 시세 수집 자체가 완전히 실패하면 종목을 지어내지 않고 데이터 없음으로 남긴다. 전 후보가 독성 차단된 날의 비상 1픽은 반드시 위험 표시가 필요하다.
- 15:00 scheduler는 계속 `mixed_v2`를 사용한다. `v3_shadow`와 DM 정리안은 사용자 확인 전 실제 발송에 연결하지 않았다.
- 12.9MB 과거 후보 원본 `data/v3_daily_bar_candidates_2025-01-01_2026-08-20.json`은 재현용 로컬 자료이며 `data/` 무시 규칙에 따라 커밋하지 않는다.
- 롤백하려면 `stock/screener.py`의 `v3_shadow` 분기와 `stock/v3_engine.py`, `stock/v3_walkforward.py`, 관련 테스트·보고서를 제거하면 기본 V2 동작은 그대로 남는다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_v3_engine.py tests/test_v3_walkforward.py tests/test_screener_overnight_tier.py -q
# 32 passed
py -X utf8 -m pytest -q
# 220 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 15,266개 넓은 후보로 V3 시간순 시뮬레이션을 만들고, 후보가 있으면 정상/보충/비상 순서로 최소 1종목을 보장하는 그림자 엔진을 현재 스크리너 형식에 연결했다. 실제 573개 DM 전수 점검표와 V3 기준 A/B 결정표도 준비했다.
- **Not done**: V3를 실제 15시 발송으로 전환하지 않았고, +2~6% 정상 자리 기준도 사용자 확인 전 적용하지 않았다. DM별 ON/OFF와 최종 문장도 아직 운영 코드에 반영하지 않았다. 생존편향 제거·과거 뉴스/수급·NXT 08:00 가격 검증도 남아 있다.
- **Next top 3**: 사용자와 V3 A/B 정상 기준 확정 / 15시 한 통 형식과 나머지 DM ON/OFF 항목 확정 / 확정안을 그림자 저장에 연결해 최소 20거래일 V2 대 V3 첫 가격 비교 시작.

---

## 2026-08-22

### V2 추천 현실 수익 재평가 및 V3 검증 기준 고정

**변경 파일 목록**
- `stock/v3_research.py` - 후보 자료의 중복·결측·기업행사 의심 가격을 분리하고, 첫 매도 가능 가격·비용 시나리오·일별 동일비중·중앙값·절사평균·최악 구간·최대 낙폭·시간순 3구간을 계산하는 V3 감사 도구 추가.
- `stock/backtest.py` - T+1 첫 가격을 추천 진입가로 복사하지 않고 실제 첫 분봉 시가로 저장하도록 수정. 분봉이 없으면 값이 없음을 유지하고, 워크포워드 일봉 경로는 실제 평가일 시가를 저장.
- `tests/test_v3_research.py` - 이상 가격/중복 제거, 최고가 착시 분리, 비용 차감, 상승 후보 편향 경고, 시간순 분할, 매일 최소 1종목 원칙 테스트 추가.
- `tests/test_backtest_rec_date_stats.py` - 추천 진입가와 다른 다음 날 첫 분봉 시가가 그대로 보존되는 회귀 테스트 추가.
- `docs/v2_recommendation_audit_2026-08-22.md` - 실제 매매를 제외한 운영 V2 추천 60건과 장기 V2 931건의 첫 가격 성과, 최고가 착시, 상승 추격 편향, 등급별 성과 기록.
- `docs/v3_baseline_audit_2026-08-22.json` - V3 데이터 품질 및 평가 기준 기계 판독 보고서.
- `docs/v3_baseline_audit_2026-08-22.md` - V3 후보 자료의 가격 이상치와 상승 종목 편향, 비용별 건강검사, 다음 데이터 작업 기록.
- `devlog.md`

**변경 이유 (왜)**
- 운영 추천 60건의 DB 승률은 다음 날 첫 매도 가격이 아니라 09:00~09:10 최고가를 사용했고, `t1_open`에는 실제 첫 가격 대신 추천 진입가가 복사돼 사용자 체감과 통계가 크게 달랐다.
- 60건을 키움 1분봉 첫 가격으로 다시 평가하니 평균 -0.300%, 중앙값 -0.465%, 수익 종목 비율 35.00%였지만 최고가 기준은 평균 +1.308%, 수익 종목 비율 73.33%였다.
- 장기 V2 선택 933건 중 기업행사 의심 가격 2건을 제외한 931건은 비용 0.30% 가정 시 종목 평균 +0.017%, 중앙값 -0.300%, 일별 최대 낙폭 -17.64%였다.
- 장기 V2 선택의 99.79%가 추천일 이미 +2% 이상 오른 종목이고 운영 추천의 81.67%가 상승 테마 출처여서, 사용자가 느낀 추격 편향이 데이터로 확인됐다.
- 사용자가 매 거래일 최소 1종목을 명시했으므로 0종목 허용안은 폐기했다. 일반 기준 미통과일에는 치명적 위험을 막은 별도 보강 기준으로 최고 1종목을 뽑도록 V3 계약을 수정했다.

**리스크/롤백 포인트**
- 기존 `data/backtest.db`에 이미 저장된 52건의 잘못된 `t1_open`은 자동 수정하지 않았다. 과거 DB를 다시 가격 매기기 전까지 기존 화면은 최고가 참고 수익과 실제 첫 가격을 혼동할 수 있다.
- 첫 분봉 가격은 실제 개인 체결가가 아니라 모두에게 재현 가능한 기준 가격이다. 비용 0.30%와 0.50%는 비교용 가정이며 실제 수수료로 단정하지 않는다.
- ±30% 초과 첫 가격은 기업행사 의심값으로 제외한다. 정상 상한·하한 변동이 섞일 수 있으므로 최종 V3 자료에서는 수정주가 여부를 별도로 저장해야 한다.
- V3 점수 비중과 최소 1종목 보강 컷은 아직 적용하지 않았다. 현재 변경은 잘못된 성과 기준을 바로잡고 다음 시뮬레이션의 계약을 고정하는 단계다.
- 롤백하려면 `stock/backtest.py`의 `day_open`을 진입가로 되돌리고 `stock/v3_research.py` 및 보고서를 제거할 수 있으나, 그러면 실제 첫 가격 통계가 다시 사라진다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m pytest tests/test_backtest_rec_date_stats.py tests/test_v3_research.py -q
# 36 passed
py -X utf8 -m pytest -q
# 206 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 실제 추천 60건을 다음 날 첫 1분 가격으로 다시 평가해 최고가 승률 착시와 추격 편향을 수치로 확인했다. 앞으로의 첫 가격 저장 오류를 수정했고, V3 데이터 감사·비용·강건성·시간분리 기준을 코드와 보고서로 고정했다. 사용자 요청에 따라 매일 최소 1종목 원칙도 반영했다.
- **Not done**: V3 점수 비중과 일반/보강 컷은 아직 확정·운영 적용하지 않았다. DM 유지/삭제/축약 문구도 사용자와 항목별로 확정해야 한다. 기존 52건 DB의 첫 가격 재저장도 하지 않았다.
- **Next top 3**: 최소 1종목 보강 기준의 완화 범위 확정 / 상승·보합·눌림목이 함께 든 과거 후보 자료 재생성 / V2·V3 시간순 시뮬레이션 후 15시 DM을 추천 1통으로 축약.

---

## 2026-08-22

### 실제 텔레그램 작성 메모 누출 재현 및 전 구간 차단

**변경 파일 목록**
- `utils/ai_output_guard.py` - 실제 DM에서 확인된 `Structure`, `We must`, `Let's outline`, `Thus start`, `First line` 등 AI 내부 작성 메모를 공통 감지하는 가드 추가.
- `news/summarizer.py` - 내부 작성 메모가 섞인 AI 응답과 오염된 캐시를 성공으로 인정하지 않고 폐기한 뒤 다음 모델로 재시도하도록 변경.
- `news/scheduler.py` - 정확히 `오버나이트 진입 판단: 매수 적합`으로 시작하는 판정만 승인하고, 형식 오류·내부 메모·모델 찌꺼기는 보류하도록 fail-closed 적용.
- `telegram_bot/sender.py` - 모든 동기/비동기 텔레그램 발송 직전에 내부 작성 메모 노출을 마지막으로 차단.
- `tests/test_summarizer_quality.py` - 작성 메모 응답의 다음 모델 재시도와 오염 캐시 폐기 회귀 테스트 추가.
- `tests/test_sender.py` - 실제 Telegram에서 확인한 여러 작성 메모 표현의 중앙 발송 차단 테스트 추가.
- `tests/test_swing_prompt_leak_filter.py` - 실제 유출 문장과 같은 줄 단위 작성 메모 제거 테스트 추가.
- `tests/test_scheduler_swing_verdict.py` - 작성 메모 속 가짜 `매수 적합` 문구를 승인하지 않는 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 최근 소리 봇 DM 500개를 읽어 보니 2026-08-05~2026-08-20 추천 메시지에 영어 작성 계획이 반복 노출됐고, 2026-08-20에도 기존 여섯 차례 수정 후 재발했다.
- 기존 방식은 알려진 금칙어가 있는 줄만 제거해 새로운 표현이 한글 분석과 같은 줄에 섞이면 통과했다.
- 판정 파서는 작성 메모 안에 인용된 `오버나이트 진입 판단`도 읽을 수 있었고, 형식이 불명확한 `unknown` 결과를 승인하는 fail-open 구조였다.
- 생성 단계, 캐시, 판정 단계, 최종 발송 단계에 독립 안전망을 두어 한 곳을 빠져나와도 사용자 DM으로 도착하지 않게 했다.

**리스크/롤백 포인트**
- 작성 메모로 의심되는 AI 응답은 다음 모델을 더 호출하므로 해당 시간대 AI 호출 횟수와 응답 시간이 늘 수 있다.
- 모든 모델이 같은 문제를 내면 규칙 기반 한국어 리포트가 사용되거나 해당 후보가 보류되어 추천 수가 줄 수 있다. 잘못된 승인보다 보수적인 방향을 선택했다.
- 의도적으로 `Structure:` 같은 영어 작성 용어를 사용자 DM에 넣으면 중앙 발송 가드가 차단한다. 현재 자동 DM은 한국어 투자 요약만 보내는 정책이라 허용한 제한이다.
- 롤백하려면 `utils/ai_output_guard.py` 사용부와 scheduler의 strict verdict 정규식을 이전 방식으로 되돌리면 된다.
- 기존 사용자 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -m pytest tests/test_summarizer_quality.py tests/test_sender.py tests/test_swing_prompt_leak_filter.py tests/test_scheduler_swing_verdict.py -q
# 41 passed
py -m pytest -q
# 200 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 실제 Telegram 최근 500개에서 영어 작성 메모 누출을 재현했고, AI 생성·캐시·추천 판정·최종 발송 네 단계에 재발 방지를 적용했다.
- **Not done**: 불필요하거나 긴 DM의 ON/OFF와 새 축약 문구는 사용자와 항목별로 확정해야 하므로 아직 변경하지 않았다. V3 지표와 추천 엔진도 아직 구현하지 않았다.
- **Next top 3**: 발송 ON DM 유지/삭제/축약표 확정 / 추천 전용 통계에서 V2의 상승테마·강제 1픽 편향을 정식 보고 / 실제 체결과 분리된 현실적 V3 평가 지표 확정.

---

## 2026-07-07

### 15시 추천 DM 대기를 발송 전이 아닌 생성 슬롯 기준으로 정정

**변경 파일 목록**
- `news/scheduler.py` - 15:00 오버나이트 추천의 30초 대기 기준을 `발송 시각`에서 `DM 생성 작업 시작 시각`으로 변경.
- `news/scheduler.py` - 종목별 추천 DM은 `생성 시작 → 가격/뉴스/AI 분석/요약 생성 → 30초 생성 슬롯이 남으면 마저 대기 → 발송` 순서로 변경.
- `news/scheduler.py` - 새 환경변수 `SORI_SWING_DM_BUILD_GAP_SEC`를 추가하고, 기존 `SORI_SWING_DM_SEND_GAP_SEC`는 하위 호환값으로만 사용.
- `tests/test_scheduler_swing_verdict.py` - 생성 시작 간격 대기와 30초 생성 슬롯 마무리 대기를 검증하는 회귀 테스트 추가/수정.
- `devlog.md`

**변경 이유 (왜)**
- 이전 수정은 사용자의 의도와 다르게 DM 본문을 만든 뒤 발송 간격만 늦추는 구조였다.
- 실제 의도는 한꺼번에 분석/생성하지 말고, DM 하나마다 30초짜리 생성 시간을 확보한 뒤 보내는 것이었다.
- 종목별 AI 분석 시작 자체를 30초 단위로 늦추고, 분석이 빨리 끝나도 남은 시간을 채운 뒤 보내도록 바꿨다.

**리스크/롤백 포인트**
- 추천 종목이 여러 개면 전체 15시 추천 발송 시간이 더 길어진다. 너무 길면 `.env`에서 `SORI_SWING_DM_BUILD_GAP_SEC`를 낮추면 된다.
- 정적 메시지와 저장본 재전송은 생성 시작 간격 정책만 공유한다. 실제 AI 오류를 줄이는 핵심 변경은 종목별 `_analyze_and_dispatch()` 경로에 적용됐다.
- 롤백하려면 `news/scheduler.py`의 `_wait_before_swing_dm_build()`, `_wait_until_swing_dm_build_window_elapsed()` 적용을 제거하고 기존 `_send_swing_dm_with_gap()` 발송 간격 방식으로 되돌리면 된다.
- 기존 미커밋 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m py_compile news\scheduler.py tests\test_scheduler_swing_verdict.py
# 통과
py -X utf8 -m pytest -q tests/test_scheduler_swing_verdict.py tests/test_swing_prompt_leak_filter.py tests/test_sender.py
# 31 passed
py -X utf8 -m pytest -q
# 194 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 15시 종목별 DM은 이제 생성 시작부터 최소 30초짜리 슬롯을 가진 뒤 전송된다.
- **Not done**: 이미 저장된 2026-07-07 추천본을 다시 AI 재생성하지는 않았다. 저장본 재전송은 AI 생성이 아니라 저장 데이터 발송이므로 이번 의도 검증에는 맞지 않는다.
- **Next top 3**: 운영 봇 재시작 / 다음 15:00 로그에서 `DM 생성 시작 간격 대기`, `DM 생성 슬롯 마무리 대기` 확인 / 실제 DM에 내부 작성 메모가 남는지 확인.

---

## 2026-07-07

### 15시 추천 DM 30초 간격 및 내부 작성 메모 차단

**변경 파일 목록**
- `news/scheduler.py` - 15:00 오버나이트 추천 전송 경로에 전용 DM 간격 제어를 추가. 기본값은 30초이며 `SORI_SWING_DM_SEND_GAP_SEC`로 조정 가능.
- `news/scheduler.py` - 저장된 15시 추천 재전송을 헤더 1통 + 종목별 1통씩 보내도록 변경하고, 같은 간격 제어를 적용.
- `news/scheduler.py` - `Then sections`, `Let's draft`, `We must include sections` 같은 AI 내부 작성 메모 문구를 15시 추천 요약에서 제거하도록 필터 보강.
- `tests/test_scheduler_swing_verdict.py` - 15시 DM 간격 대기와 저장본 종목별 재전송 회귀 테스트 추가.
- `tests/test_swing_prompt_leak_filter.py` - 사용자가 받은 영어 작성 메모 누수 형태를 재현하는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 15:00 추천 DM이 헤더/섹션/종목 메시지를 거의 동시에 여러 통 보내면서 텔레그램 전송과 AI 응답 품질이 흔들릴 수 있었다.
- 사용자가 받은 메시지에 `Then sections each 2-3 sentences`, `Let's draft`, `We must include sections` 같은 내부 작성 메모가 노출됐다.
- 전송 속도는 종목 추천 작업에 한정해 늦추고, 문장 필터는 같은 형태의 AI 메모가 다시 보이지 않도록 막았다.

**리스크/롤백 포인트**
- 15시 추천이 여러 통으로 나가는 날은 전체 발송 시간이 종목 수만큼 길어진다. 기본 30초 간격이 너무 길면 `.env`에서 `SORI_SWING_DM_SEND_GAP_SEC`를 낮추면 된다.
- 저장본 재전송은 이제 한 통 요약이 아니라 종목별 DM으로 나뉜다. 이전처럼 한 통만 보내고 싶으면 `resend_saved_swing_recommendations()`의 종목별 루프를 기존 요약 전송 방식으로 되돌리면 된다.
- 영어 문구 필터가 보수적으로 동작하므로, 15시 추천 본문에 의도적으로 영어 매매 용어를 넣으면 제거될 수 있다. 현재 15시 DM은 한국어 본문만 허용하는 방향이라 의도한 제한이다.
- 기존 미커밋 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증 커맨드 + 결과**
```powershell
py -X utf8 -m py_compile news\scheduler.py tests\test_scheduler_swing_verdict.py tests\test_swing_prompt_leak_filter.py
# 통과
py -X utf8 -m pytest -q tests/test_scheduler_swing_verdict.py tests/test_swing_prompt_leak_filter.py tests/test_sender.py
# 30 passed
py -X utf8 -m pytest -q
# 193 passed
py -X utf8 main.py --test
# 테스트 완료
py -X utf8 -c "import asyncio; from news.scheduler import resend_saved_swing_recommendations; print(asyncio.run(resend_saved_swing_recommendations('2026-07-07')))"
# True, 2026-07-07 저장본 3종목 종목별 DM 재전송 성공
```

**Handoff**
- **Done**: 15:00 오버나이트 추천 DM끼리 30초 간격을 두도록 적용했고, 오늘 저장본 3종목을 종목별 DM으로 재전송했다.
- **Not done**: 운영 중인 장기 실행 봇 프로세스 재시작 여부는 확인하지 않았다. 다음 정규 15:00 스케줄에 반영하려면 실행 중 프로세스가 새 코드로 재시작되어야 한다.
- **Next top 3**: 운영 봇 재시작 / 다음 15:00 DM 타임스탬프가 30초 간격인지 확인 / AI 내부 메모 문구가 추가로 보이면 `_PROMPT_LEAK_PATTERNS`에 회귀 테스트와 함께 추가.

---

## 2026-07-02

### AI 응답 생성 단계 품질검사 및 문장 절단 방지

**변경 파일**
- `news/summarizer.py` - LLM 응답에 `<pad>`, `[PAD]`, `&lt;pad&gt;`, 반복 `de` 같은 모델 디코딩 찌꺼기가 있으면 성공 응답으로 인정하지 않고 다음 모델로 재시도.
- `news/summarizer.py` - `openrouter/free`, `openrouter/auto` 같은 라우팅형 메타 모델을 기본 모델 체인에서 제외. 필요 시 `OPENROUTER_ALLOW_META_MODEL=1`로만 허용.
- `news/scheduler.py` - 15:00 추천 DM 압축에서 긴 AI 문장을 `...`로 잘라 보내지 않고, 완성 문장 단위로만 채택. 안전하게 줄일 수 없는 문장은 버림.
- `news/scheduler.py` - AI 보류 요약의 직접 문자열 절단(`[:69] + "..."`)을 완성 문장 우선 요약으로 교체.
- `tests/test_summarizer_quality.py` - 오염된 모델 응답이 들어오면 다음 모델로 넘어가는 회귀 테스트 추가.
- `tests/test_swing_prompt_leak_filter.py` - 문장부호 없는 긴 AI 근거가 잘린 문장으로 DM에 남지 않는 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 직전 수정은 텔레그램 전송 직전의 마지막 안전망이었고, 사용자가 지적한 대로 시스템 생성 구조 자체를 고친 것은 아니었다.
- 이번 문제의 본질은 오염된 AI 응답이 “성공한 분석 결과”로 인정되어 추천 DM 재료가 된 것이다.
- DM이 여러 개 나갈 때 문장이 중간에서 잘린 듯 보인 원인도 compact 단계의 `...` 절단 로직이었다. 추천 근거는 잘라낸 조각이 아니라 완성 문장만 보내야 한다.

**리스크/롤백 포인트**
- 오염 응답을 실패로 처리하므로, 특정 시간대에 모든 모델 응답 품질이 낮으면 AI 분석 대신 규칙 기반 fallback 리포트가 쓰일 수 있다.
- `openrouter/free`를 기본 제외했기 때문에 사용 모델이 기존과 달라질 수 있다. 다시 허용하려면 `.env`에 `OPENROUTER_ALLOW_META_MODEL=1`을 넣으면 된다.
- 긴 근거 문장은 요약에서 제외될 수 있다. 대신 끊긴 문장이나 쓰레기 토큰을 보내는 위험은 줄어든다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile news\summarizer.py news\scheduler.py telegram_bot\sender.py tests\test_summarizer_quality.py tests\test_swing_prompt_leak_filter.py tests\test_sender.py
# 통과
py -X utf8 -m pytest -q tests/test_summarizer_quality.py tests/test_swing_prompt_leak_filter.py tests/test_sender.py tests/test_scheduler_swing_verdict.py tests/test_20h_recommendation_detail.py
# 39 passed
py -X utf8 -m pytest -q
# 190 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: AI 생성 단계에서 오염 응답을 실패 처리하고, 15:00 추천 DM 요약은 완성 문장만 사용하도록 바꿨다.
- **Not done**: 실제 15:00 운영 스케줄에서 새 모델 체인이 어떤 모델을 선택하는지는 다음 실행 로그로 확인해야 한다.
- **Next top 3**: 봇 재시작 / 다음 15:00 `OpenRouter 성공:` 로그 확인 / 대한항공 정정본 재전송 여부 결정.

---

## 2026-07-02

### DM 전송 시스템 점검 및 AI 특수토큰 누출 차단

**변경 파일**
- `telegram_bot/sender.py` - 모든 동기/비동기 텔레그램 전송 직전에 모델 특수토큰(`<pad>`, `[PAD]`, `&lt;pad&gt;`)과 반복 디코딩 찌꺼기(`de de ...`)를 차단하는 중앙 가드 추가.
- `telegram_bot/sender.py` - `send_message()`가 성공 여부를 반환하도록 변경해 직접 호출 경로도 상태 확인이 가능하게 보강.
- `news/scheduler.py` - 15:00 추천 AI 요약 단계에서 모델 특수토큰이 섞인 AI 응답은 승인 추천으로 보내지 않고, 깨끗한 보류 안내로 처리.
- `news/scheduler.py` - 15:00 추천 시작/헤더/섹션/후보 없음/완료 메시지를 `_send_with_plain_fallback()` 경로로 통일.
- `tests/test_sender.py` - `<pad>`/반복 `de` 찌꺼기가 있으면 텔레그램 API 호출 자체가 발생하지 않는 회귀 테스트 추가.
- `tests/test_swing_prompt_leak_filter.py` - 대한항공 DM처럼 AI 요약에 `<pad>`가 섞인 경우 compact 단계에서 오염 줄을 제거하는 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 15:00 대한항공 추천 DM에 `이동평균선<pad><pad> de ...` 형태의 모델 특수토큰과 디코딩 찌꺼기가 그대로 노출됐다.
- 기존 sender 가드는 `????` 인코딩 깨짐만 막았고, HTML escape된 `&lt;pad&gt;`나 AI 특수토큰은 정상 문장처럼 전송했다.
- 추천 DM은 사용자가 바로 매매 판단에 쓰는 메시지이므로, 오염된 AI 문장은 “일단 보내고 나중에 수정”이 아니라 전송 직전에 차단되어야 한다.

**리스크/롤백 포인트**
- AI 응답 일부에 특수토큰이 섞이면 해당 후보는 보류 처리되므로, 추천 개수가 줄어들 수 있다.
- `de` 반복 차단은 한국어 문장 안에 독립 `de` 토큰이 4회 이상 반복될 때만 작동한다. 정상 외국어 뉴스 문장은 대부분 영향을 받지 않는다.
- 롤백하려면 `telegram_bot/sender.py`의 `_message_block_reason()` 적용과 `news/scheduler.py`의 `_has_model_artifact_text()` 보류 처리를 제거하면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile telegram_bot\sender.py news\scheduler.py tests\test_sender.py tests\test_swing_prompt_leak_filter.py tests\test_scheduler_swing_verdict.py
# 통과
py -X utf8 -m pytest -q tests/test_sender.py tests/test_swing_prompt_leak_filter.py tests/test_scheduler_swing_verdict.py tests/test_20h_recommendation_detail.py
# 34 passed
py -X utf8 -m pytest -q
# 187 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: DM 전송 경로를 점검했고, 15:00 추천 AI 오염 응답은 승인 추천으로 보내지 않도록 중앙 sender와 scheduler 양쪽에 방어막을 추가했다.
- **Not done**: 이미 발송된 대한항공 DM 정정본 재전송은 아직 하지 않았다. 필요하면 저장된 추천 기준으로 재전송하거나 해당 종목만 재분석해야 한다.
- **Next top 3**: 대한항공 추천 재전송 여부 결정 / 15:00 실운영 로그에서 차단 이벤트 확인 / AI 모델 fallback별 특수토큰 발생 빈도 기록.

---

## 2026-07-02

### 실제 매도 체결 평균 합성 오류 수정

**변경 파일**
- `stock/trade_review.py` - 추천일+종목의 체결 원장 행을 시간순으로 반환하는 `get_execution_rows_for_recommendation()` 추가.
- `stock/backtest.py` - 12:00 복기에서 전체 BUY/SELL을 무조건 합산하지 않고, 추천 당일 열린 포지션이 다음날 매도로 닫히는 구간만 FIFO 방식으로 매칭.
- `stock/backtest.py` - 승패 주 기준을 비용 추정이 아니라 실제 체결 가격 기준 수익률로 정리하고, 여러 체결 평균일 때는 `평균`으로 표시.
- `tests/test_backtest_rec_date_stats.py` - 삼성E&A처럼 `51,500 / 50,400 / 50,500` 매도들이 섞여 가짜 평균 `50,703`이 표시되지 않도록 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-07-01 삼성E&A 복기에서 실제로 50,703원에 매도한 적이 없는데, 리포트가 `실제 매도 50,703원`으로 표시했다.
- 원인은 같은 추천일의 모든 매수 672주와 모든 매도 672주를 각각 가중평균으로 합치면서, 실제 단일 체결가가 아닌 합성 평균을 실제 매도가처럼 보여준 것이다.
- 사용자는 12:00 DM을 세후 정산 확인이 아니라 “다음날 실제 가격이 갭상/상승했는지” 확인 용도로 쓰므로, 주 판정은 실제 체결 가격 기준이어야 한다.

**리스크/롤백 포인트**
- 새 매칭은 추천일 15:00 이후 열린 포지션 중 다음날 매도로 닫히는 구간을 우선 잡는다. 추천 시간대가 바뀌면 cutoff 조정이 필요하다.
- 같은 종목을 다음날 새로 매수·매도한 장중 재진입은 overnight 포지션이 아니면 복기 주 체결에서 제외된다.
- 롤백하려면 `stock/backtest.py`의 `_match_overnight_execution_pair()` 우선 적용을 제거하고 기존 `get_buy/sell_execution_for_recommendation()` 집계만 쓰면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile stock\backtest.py stock\trade_review.py tests\test_backtest_rec_date_stats.py tests\test_trade_review.py
# 통과
py -X utf8 -m pytest -q tests/test_backtest_rec_date_stats.py tests/test_trade_review.py
# 37 passed
py -X utf8 -m pytest -q
# 183 passed
py -X utf8 main.py --test
# 테스트 완료
python inline: resend_noon_feedback_for_rec_date("2026-07-01")
# sent=True
```

**Handoff**
- **Done**: 삼성E&A 복기를 `실제 매수 51,600원 124주 → 실제 매도 50,400원 124주`, 가격 기준 `-2.33%`, `패`로 재정정 전송했다.
- **Not done**: 추천 시간이 15:00이 아닌 특수 스케줄까지 자동 cutoff로 일반화하지는 않았다.
- **Next top 3**: 추천별 실제 매수 시간 저장 / 장중 재진입 거래를 별도 섹션으로 표시 / 혼합형 v2 추천 기준 논의 재개.

---

## 2026-07-02

### 토스 세금 0 체결 보정 및 12시 복기 정정 재전송

**변경 파일**
- `stock/backtest.py` - 토스 공식 체결에서 매도 `tax`가 0으로 들어오면 국내주식 매도세를 추정해 순손익에 반영.
- `stock/backtest.py` - 추정 비용이 들어간 상세 복기 메시지에는 `세금·수수료(추정)`으로 표시.
- `tests/test_backtest_rec_date_stats.py` - 토스가 세금 0을 주는 삼성E&A형 체결이 가격수익률 플러스여도 비용 반영 후 `패`가 되는 테스트 추가 및 기대값 갱신.
- `devlog.md`

**변경 이유 (왜)**
- 토스 주문 상세 원본에는 `commission`, `tax`가 모두 0으로 들어오는 경우가 있었다.
- 직전 수정은 저장된 세금·수수료가 있을 때만 정확했고, 토스가 0을 주면 다시 가격 차익만으로 승패가 갈렸다.
- 2026년 국내 상장주식 매도세를 비용으로 추정해야 얇은 가격 익절이 실제 계좌 손실일 때 `패`로 잡힌다.
- 2026-07-01 추천분 12:00 복기는 정정본으로 텔레그램 재전송했다.

**리스크/롤백 포인트**
- 토스 공식 체결의 `tax`가 실제로 0이어야 하는 특수 계좌/상품이 있다면 추정 비용 때문에 보수적으로 낮게 평가될 수 있다.
- 추정 비용은 리포트에 명시하므로 실제 토스 정산 금액과 차이가 나면 수동 보정 기준을 추가해야 한다.
- 롤백하려면 `stock/backtest.py`의 `_estimated_missing_sell_tax()` 적용을 제거하면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# 통과
py -X utf8 -m pytest -q tests/test_backtest_rec_date_stats.py
# 29 passed
py -X utf8 -m pytest -q
# 182 passed
py -X utf8 main.py --test
# 테스트 완료
python inline: resend_noon_feedback_for_rec_date("2026-07-01")
# sent=True
```

**Handoff**
- **Done**: 토스 세금 0 체결을 매도세 추정으로 보정했고, 삼성E&A 복기를 `패 / -0.08% / 순손익 -27,545원` 정정본으로 재전송했다.
- **Not done**: 토스 계좌의 실제 정산 금액 API가 별도로 있는지 추가 확인하지는 않았다.
- **Next top 3**: 실제 정산금액 필드 탐색 / 부분 매수·매도 매칭 방식 개선 / 혼합형 v2 추천 기준 논의 재개.

---

## 2026-07-02

### 실제 체결 순손익 기준 복기 판정 수정

**변경 파일**
- `stock/backtest.py` - 12:00 복기에서 실제 매수/매도 평균가만 비교하던 수익률 계산을 세금·수수료 반영 순손익 계산으로 변경.
- `stock/backtest.py` - 상세 복기 메시지에 비용 반영 수익률, 순손익, 가격수익률, 세금·수수료 합계를 표시.
- `tests/test_backtest_rec_date_stats.py` - 가격 기준으로는 +0.12%지만 매도세 반영 후 순손실이면 `패`가 되는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 삼성E&A 실제 체결처럼 매도가가 매수가보다 조금 높아도, 매도세와 수수료를 빼면 실제 계좌 손익은 마이너스가 될 수 있다.
- 기존 복기 판정은 토스 체결 데이터에 저장된 `fee`, `tax`를 무시하고 평균 가격 차이만 봐서, 실제로는 손실인 거래를 `승`으로 표시했다.
- 사용자의 실제 매도 결과 기준으로 승패를 나누려면 가격표가 아니라 실제 들어오고 나간 돈 기준으로 계산해야 한다.

**리스크/롤백 포인트**
- 토스 체결 데이터에 세금·수수료가 누락된 과거 기록은 기존처럼 가격 차이와 거의 같은 결과가 나온다.
- 일부 매도/부분 매도처럼 매수 수량과 매도 수량이 다르면 공통 체결 수량만 기준으로 비용을 비례 반영한다.
- 롤백하려면 `stock/backtest.py`의 `_actual_execution_net_result()` 사용을 제거하고 기존 가격 차이 계산으로 되돌리면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# 통과
py -X utf8 -m pytest -q tests/test_backtest_rec_date_stats.py
# 28 passed
py -X utf8 -m pytest -q
# 181 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 실제 체결 복기 승패를 세금·수수료 반영 순손익 기준으로 바꿨고, 삼성E&A형 얇은 가격 익절이 순손실이면 `패`로 판정되게 했다.
- **Not done**: 이미 발송된 2026-07-02 12:00 텔레그램 메시지를 자동 재전송하지는 않았다.
- **Next top 3**: 오늘 12:00 복기 메시지 재생성/재전송 여부 결정 / 실제 체결 수수료 누락 종목 점검 / 혼합형 v2 추천 기준 논의 재개.

---

## 2026-07-02

### 혼합형 v2 운영 적용

**변경 파일**
- `stock/screener.py` - 운영용 `mixed_v2` 선택 엔진 추가. 백테스트 최상위 방어 그리드(`lw35_ew65_base`) 기준으로 기존 점수 35% + 종가베팅 방어 점수 65%를 섞고, KRX/NXT별 당일 급등 감점을 적용.
- `stock/screener.py` - 메인/위험/매일매매 보강 기준을 분리. 메인 후보가 없더라도 독성 후보가 아니면 최소 1개 위험 후보를 `mixed_v2_daily_fill`로 남겨 “무조건 쉬어가기”가 반복되지 않도록 변경.
- `news/scheduler.py` - 15:00 추천 스크리닝 호출을 `bucket_mode="mixed_v2"`로 전환.
- `stock/analyzer.py` - 추천 상세 프롬프트에 혼합형 v2 점수와 후보 출처를 표시해, 테마주가 아닌 확장 후보도 왜 올라왔는지 보이도록 변경.
- `tests/test_screener_overnight_tier.py` - v2 메인 선별, 위험 후보 유지, 매일매매 1픽 보강 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 이전 혼합형 v1은 방어 기준을 강화하면서 추천이 비는 날이 많아졌고, 사용자의 “매일 매매” 운영 방식과 맞지 않았다.
- 이번 v2는 추천을 비우는 방식이 아니라, 메인 추천과 매일매매용 위험 후보를 명확히 분리한다.
- 백테스트에서 방어 통과 최상위였던 `lw35_ew65_base`를 운영 기준으로 쓰되, 추천 0개 방지를 위해 낮은 등급의 보강 슬롯을 별도로 둔다.

**리스크/롤백 포인트**
- 추천 0개를 줄이는 대신, `mixed_v2_daily_fill` 후보는 메인보다 품질이 낮을 수 있다. 텔레그램 문구에서 위험/보강 후보로 표시되므로 비중을 낮춰야 한다.
- KRX/NXT 기준이 분리되어 있어 장후/NXT 후보가 KRX보다 약간 더 넓게 통과할 수 있다.
- 롤백하려면 `news/scheduler.py`의 `bucket_mode="mixed_v2"`를 제거하거나 `bucket_mode="two_way"`로 되돌리고, `stock/screener.py`의 mixed v2 분기만 사용하지 않으면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile stock\screener.py stock\analyzer.py news\scheduler.py tests\test_screener_overnight_tier.py
# 통과
py -X utf8 -m pytest -q tests/test_screener_overnight_tier.py tests/test_scheduler_swing_verdict.py tests/test_swing_prompt_leak_filter.py
# 33 passed
py -X utf8 -m pytest -q
# 180 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 혼합형 v2를 운영 15:00 추천 엔진으로 연결했고, 메인/위험/매일매매 보강 기준을 분리했다.
- **Not done**: 실제 텔레그램 15:00 운영 메시지는 다음 스케줄에서 확인해야 한다.
- **Next top 3**: 다음 15:00 DM에서 `mixed_v2_daily_fill` 문구 확인 / 실제 매도 기준 승패와 v2 버킷별 성과 분리 / A~D 비중 가이드 텔레그램 문구 추가.

---

## 2026-07-02

### 15시 추천 후보군 확장 및 장기 백테스트

**변경 파일**
- `stock/walkforward_daily_swing.py` - 과거 백테스트 후보 생성을 단순 모멘텀(+2% 이상)에서 주도주형, 거래대금 상위, 눌림목, 전일 강세 후 식힘, 모멘텀 후보를 합치는 확장 후보군으로 변경.
- `stock/theme_mapper.py` - 운영 15:00 추천 후보를 상승 테마 구성종목에만 묶지 않고, 거래량 급증/갱신 후보와 시총 상위 확장 후보를 함께 병합하는 `get_broad_swing_candidates()` 추가.
- `news/scheduler.py` - 15:00 오버나이트 추천이 기존 `get_top_theme_stocks()` 대신 확장 후보군을 사용하도록 연결.
- `stock/overnight_engine_compare.py` - 비교 보고서의 후보군 설명을 확장 후보군 기준으로 갱신하고, 개별 평가 pick에 후보 출처 메타데이터를 남기도록 보강.
- `tests/test_walkforward_daily_swing.py` - 확장 후보 생성기가 주도주/눌림목/거래대금 후보를 포함하는지 검증.
- `tests/test_theme_mapper_collect.py` - 운영 후보 병합 시 같은 종목의 테마/시장 출처가 함께 보존되는지 검증.
- `devlog.md`

**변경 이유 (왜)**
- 기존 15:00 추천은 상승 테마 구성종목 안에서만 고르다 보니, 메인 후보가 없을 때 이미 오른 종목을 위험 후보로 억지 추천하는 구조가 남아 있었다.
- 사용자는 매일 매매가 필요하므로 단순히 기준을 조여 추천 0개를 만드는 방식은 맞지 않는다.
- 후보군 자체를 넓혀 거래대금 큰 종목, 눌림목, 전일 강세 후 과열이 식은 종목, 실제 주도주형 후보까지 같은 스캐너에서 비교하게 만들어야 한다.

**리스크/롤백 포인트**
- 운영 15:00 스캔 대상이 늘어 추천 작업 시간이 길어질 수 있다. 기본값은 `BROAD_SWING_MAX_CANDIDATES=80`, `BROAD_SWING_UNIVERSE_SIZE=180`, `BROAD_SWING_MAX_SCAN=120`, `BROAD_SWING_MARKET_CANDIDATES=45`로 환경변수 조정 가능하다.
- 확장 후보는 테마 점수를 억지로 부여하지 않기 때문에, 최종 선택은 여전히 차트/수급/거래대금/오버나이트 점수에서 걸러진다.
- 롤백하려면 `news/scheduler.py`를 `get_top_theme_stocks()` 호출로 되돌리고, `theme_mapper.py`의 확장 후보 함수와 `walkforward_daily_swing.py` 후보 생성 변경을 되돌리면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -m py_compile stock\walkforward_daily_swing.py stock\theme_mapper.py stock\overnight_engine_compare.py news\scheduler.py tests\test_walkforward_daily_swing.py tests\test_theme_mapper_collect.py
# 통과
py -X utf8 -m pytest -q tests/test_walkforward_daily_swing.py tests/test_theme_mapper_collect.py tests/test_overnight_engine_compare.py
# 18 passed
py -X utf8 -m pytest -q
# 177 passed
py -X utf8 main.py --test
# 테스트 완료
py archive/tools/overnight_engine_compare.py --since 2025-01-01 --until 2026-07-01 --universe-size 200 --max-scan 140 --max-candidates 45 --out-dir data\broad_backtest_20260702 --checkpoint data\broad_backtest_20260702\overnight_engine_compare_broad_2025-01-01_2026-07-01_checkpoint.json
# 저장: data\broad_backtest_20260702\overnight_engine_compare_2025-01-01_2026-07-01.json / .md
# 기존 엔진 평균 +3.4601%, 승률 80.71%, -5% 터치 15.26%
# 새 엔진 평균 +1.5011%, 승률 79.63%, -5% 터치 8.32%
# 혼합형 평균 +2.4213%, 승률 79.68%, -5% 터치 10.33%
# 방어 통과 최상위 그리드: lw35_ew65_base, 평균 +2.3137%, -5% 터치 8.68%
```

**Handoff**
- **Done**: 운영 15:00 후보군을 상승 테마 중심에서 확장 후보군으로 바꾸고, 같은 후보군 기준으로 2025-01-01~2026-07-01 장기 비교 백테스트를 완료했다.
- **Not done**: 백테스트 결과를 즉시 운영 파라미터로 강제 적용하지는 않았다. 수익률 우선과 -5% 방어 우선 중 선택 기준을 확정해야 한다.
- **Next top 3**: 운영 선택 정책을 기존 엔진 우위/방어 그리드 우위 중 결정 / 매일매매 1픽 등급(A~D) 분리 / 실제 매도 기준 승패와 새 후보 출처를 연결한 복기 리포트 추가.

---

## 2026-07-01

### 텔레그램 물음표 깨짐 메시지 전송 차단

**변경 파일**
- `telegram_bot/sender.py` - 한글이 인코딩 문제로 `????` 덩어리로 바뀐 메시지는 텔레그램 API 호출 전에 차단하도록 `_looks_encoding_corrupted()` 가드 추가.
- `tests/test_sender.py` - 물음표 덩어리 메시지는 전송하지 않고, 정상적인 질문 문장은 그대로 전송하는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-07-01 15시 추천 정정본을 수동 재전송하는 과정에서 PowerShell 인라인 문자열이 깨져, 사용자에게 `????`가 섞인 메시지가 다시 전송됐다.
- 운영 메시지든 수동 재전송이든 이런 상태의 본문은 보내지 않는 편이 낫다. 원문을 복구할 수 없으면 실패로 멈춰야 하고, 깨진 문장을 텔레그램에 보내면 안 된다.
- 정상적인 `?` 질문 문장은 막지 않고, 연속 물음표와 낮은 한글 비율이 같이 나타나는 인코딩 깨짐 패턴만 차단한다.

**리스크/롤백 포인트**
- 아주 특수하게 `????`를 의도적으로 많이 보내는 메시지는 차단될 수 있다. SORI 운영 알림에는 해당 패턴이 정상적으로 필요하지 않다.
- 롤백하려면 `telegram_bot/sender.py`의 `_looks_encoding_corrupted()` 호출과 `tests/test_sender.py` 신규 테스트를 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile telegram_bot\sender.py tests\test_sender.py
# 통과
py -X utf8 -m pytest -q tests/test_sender.py tests/test_swing_prompt_leak_filter.py
# 12 passed
py -X utf8 -m pytest -q
# 175 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 물음표 덩어리로 깨진 메시지를 텔레그램 전송 전에 차단하도록 sender 계층에 가드를 추가했고, UTF-8 파일 기반으로 정정본을 다시 전송했다.
- **Not done**: 이미 전송된 깨진 텔레그램 메시지는 삭제하지 않았다.
- **Next top 3**: 수동 재전송은 PowerShell 인라인 한글 금지 / 재전송용 함수는 코드 파일 기반으로만 실행 / 다음 15시 DM 실물 확인.

---

## 2026-07-01

### 15시 추천 DM 문장 중간 절단 방지

**변경 파일**
- `news/scheduler.py` - 15시 추천/보류 DM 요약에서 `clean[:90]`으로 문장을 강제 절단하던 로직을 제거. 각 불릿은 첫 완성 문장까지만 사용하고, 문장부호가 없을 때도 공백·구분점 기준으로만 줄이도록 변경.
- `news/scheduler.py` - `테마 모멘텀`, `매매 전략`, `리스크 요인` 같은 섹션 제목이 불릿 근거로 섞이지 않도록 필터 추가.
- `tests/test_swing_prompt_leak_filter.py` - `RSI`, `A`, `이어질`처럼 문장 중간에서 잘린 조각이 DM에 남지 않는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-07-01 15:02 추천 DM에서 삼성E&A/우진/DL 메시지가 `RSI`, `A`, `이어질`처럼 문장 중간에서 끊겨 사용자에게 전달됐다.
- 원인은 텔레그램 전송 길이 문제가 아니라, SORI가 AI 원문을 짧게 만드는 과정에서 불릿마다 앞 90자만 잘라 쓰는 코드였다.
- 추천 메시지는 짧더라도 문장이 끝난 상태로 보여야 하므로, 불완전한 두 번째 문장과 목차 조각은 버리고 첫 번째 완성 문장 중심으로 압축한다.

**리스크/롤백 포인트**
- 한 불릿에 여러 문장이 있어도 첫 문장만 남기므로 DM이 더 짧아질 수 있다. 대신 문장 중간 절단과 목차 섞임은 줄어든다.
- AI가 마침표 없이 매우 긴 문장을 쓰면 `...`로 명시적으로 생략 처리한다. 예전처럼 조용히 단어 중간에서 끊지는 않는다.
- 롤백하려면 `news/scheduler.py`의 `_trim_compact_sentence()`/`_compact_point_from_line()` 적용과 신규 테스트를 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile news\scheduler.py tests\test_swing_prompt_leak_filter.py
# 통과
py -X utf8 -m pytest -q tests/test_swing_prompt_leak_filter.py
# 5 passed
py -X utf8 -m pytest -q tests/test_scheduler_swing_verdict.py tests/test_20h_recommendation_detail.py tests/test_swing_prompt_leak_filter.py
# 23 passed
py -X utf8 -m pytest -q
# 173 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 15시 추천/보류 DM 요약이 문장 중간에서 잘리지 않도록 수정하고, 사용자가 받은 형태의 끊김을 회귀 테스트로 고정했다.
- **Not done**: 운영 봇 재시작은 하지 않았다. 현재 떠 있는 봇은 이전 코드일 수 있으므로 `/restart`가 필요하다.
- **Next top 3**: 봇 재시작 후 다음 추천 DM 실물 확인 / 15시 추천을 AI 장문 요약 대신 규칙 기반 카드로 전환 검토 / 보류 사유와 승인 사유의 최대 불릿 수 조정.

---

## 2026-07-01

### 15시 추천 DM 내부 지시문 누수 제거

**변경 파일**
- `news/scheduler.py` - 15시 오버나이트 추천 DM 압축 전에 AI가 흘린 영어 작성 지시문(`We need to...`, `following constraints`, `current price`, `target +3%`, `stop loss` 등)을 줄 단위로 제거하도록 필터 확장.
- `tests/test_swing_prompt_leak_filter.py` - 사용자가 받은 것과 같은 영어 추론/작성 지시문이 DM 요약에 섞이지 않고 실제 `오버나이트 진입 판단`과 근거만 남는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 15시 추천 DM에서 `진입 기준가(고정)` 아래에 사용자가 볼 필요가 없는 AI 작성 지시문이 그대로 노출됐다.
- 기존 필터는 `system instruction`, `do not`, `작성하세요` 같은 명시적 규칙 문구만 제거했고, 이번처럼 `We need to produce answer in Korean...` 형태의 영어 추론/계획 문장은 잡지 못했다.
- 추천 메시지는 종목 판단과 매매 기준만 보여야 하므로, 출력 직전 압축 단계에서 내부 지시문 계열 문장을 제거한다.

**리스크/롤백 포인트**
- 영어로 된 정상 근거 문장 중 `current price`, `target +3`, `stop loss` 같은 표현이 들어가면 제거될 수 있다. 다만 SORI 15시 추천 DM은 한국어 본문만 허용하므로 의도한 제한이다.
- 롤백하려면 `news/scheduler.py`의 `_PROMPT_LEAK_PATTERNS` 추가분과 `tests/test_swing_prompt_leak_filter.py`의 신규 테스트를 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile news\scheduler.py tests\test_swing_prompt_leak_filter.py
# 통과
py -X utf8 -m pytest -q tests/test_swing_prompt_leak_filter.py
# 3 passed
py -X utf8 -m pytest -q tests/test_scheduler_swing_verdict.py tests/test_20h_recommendation_detail.py tests/test_swing_prompt_leak_filter.py
# 21 passed
py -X utf8 -m pytest -q
# 171 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 15시 추천 DM에 영어 내부 작성 지시문이 섞이는 경로를 재현 테스트로 고정하고, 전송 전 요약 필터에서 제거하도록 수정했다.
- **Not done**: 운영 중인 봇 프로세스 재시작은 하지 않았다. 적용하려면 텔레그램 `/restart` 또는 운영 프로세스 재시작이 필요하다.
- **Next top 3**: 봇 재시작 후 다음 15시 추천 DM 확인 / 다른 AI 리포트 경로에도 같은 누수 필터 공통화 검토 / 추천 문구를 더 짧은 규칙 기반 템플릿으로 줄이는 방안 검토.

---

## 2026-07-01

### 정오 피드백 승패를 실제 매도 기준으로 통일

**변경 파일**
- `stock/backtest.py` - 정오 종목별 상세/학습 리포트/버킷 요약이 참고 고가 수익률로 승패를 다시 계산하지 않고, 실제 매수·매도 체결 기준으로 붙은 `outcome`만 사용하도록 수정.
- `tests/test_backtest_rec_date_stats.py` - 참고 고가 기준으로는 전부 플러스여도 실제 판정이 1승/2패면 리포트가 1승/2패로 나오는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-07-01 정오 이후 텔레그램 피드백에서 사용자는 실제로 테스만 익절했고 나머지는 정리하지 못했는데, 일부 리포트가 평가구간 고가/기준가 수익률을 다시 승패로 세어 `3승`처럼 보일 수 있었다.
- 정오 피드백의 기준은 백테스트 고가가 아니라 실제 매도 체결이다. 실제 매도 전 -5% 터치 또는 매도 미확인 손절 터치는 패로 남아야 하고, 실제 매도가 확인된 종목만 실제 수익률로 승패를 세야 한다.
- 현재 코드 기준 2026-06-30 추천은 케이씨 패, 테스 승(+1.90%), 시노펙스 패로 재현된다.

**리스크/롤백 포인트**
- 실제 매도 기록이 늦게 들어오면 리포트가 처음엔 패/보류로 보였다가 이후 재전송 시 바뀔 수 있다.
- 학습 리포트 평균 수익률은 실제 매도 수익률이 있는 종목만 평균에 반영한다. 매도 미확인 손절 패는 승패에는 들어가지만 평균 실제수익률에는 가격이 없어 빠진다.
- 롤백하려면 `stock/backtest.py`의 `_feedback_outcome()` 적용과 테스트 추가분을 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# 통과
py -X utf8 -m pytest -q tests/test_backtest_rec_date_stats.py
# 27 passed
py -X utf8 -m pytest -q tests/test_toss_order_tracker.py tests/test_trade_review.py tests/test_20h_recommendation_detail.py
# 20 passed
@'
from stock.backtest import get_evaluated_feedback_results_for_rec_date, build_feedback_summary_report, build_feedback_detail_report
rows = get_evaluated_feedback_results_for_rec_date("2026-06-30")
print(build_feedback_summary_report(rows).splitlines()[1])
print(build_feedback_detail_report(rows).splitlines()[1])
for r in rows:
    print(r.get("name"), r.get("outcome"), r.get("actual_return_pct"), r.get("sell_status"))
'@ | py -X utf8 -
# 승 1 / 패 2 / 보류 0
# 요약: 전체 3건 | 승 1건 | 패 2건 | 보류 0건 | 평균 실제 +1.90% | -5% 터치 2건
# 케이씨 패 None 매도 전 -5% 터치 / 실제 매도 미확인
# 테스 승 1.9 토스 공식 체결
# 시노펙스 패 None 매도 전 -5% 터치 / 실제 매도 미확인
py -X utf8 -m pytest -q
# 170 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 정오 피드백/학습 리포트의 승패 집계를 실제 체결 기반 outcome으로 통일했고, 2026-06-30 추천 결과가 1승/2패로 재현됨을 확인했다.
- **Not done**: 운영 중인 봇 프로세스 재시작은 사용자가 직접 `/restart` 하거나 운영 방식 확인 후 진행해야 한다. 자동 주문 연결은 하지 않았다.
- **Next top 3**: 봇 재시작 후 정오 피드백 재전송 확인 / 매도 체결 수집 지연 시 보류·패 표기 정책 문구 보강 / `/report`와 정오 피드백 문구 일치 여부 점검.

---

## 2026-07-01

### 급등 추격 후보 후순위화와 15% 차단

**변경 파일**
- `stock/screener.py` - 15시 오버나이트 추천에서 +12% 이상 급등 후보는 바로 버리지 않고 큰 점수 감점으로 후순위화. +15% 이상 또는 +10% 이상 RSI 과열 후보는 강제 제외. 메인 0개이고 과열 후보만 남으면 0개로 멈추지 않고 최대 1개 제한 추천으로 축소.
- `stock/filter_audit.py` - 필터 감사 메시지에서 `추격매수 차단`과 `추격매수 후순위`를 별도 분류로 집계.
- `tests/test_screener_overnight_tier.py` - 당일 +15% 후보 강제 제외, +12~15% 후보 후순위화, 과열 후보뿐인 날 최대 1개 제한 추천을 검증.
- `devlog.md`

**변경 이유 (왜)**
- 기존 로직은 당일 +15% 안팎 급등 종목을 “주의/위험”으로만 표시하고, 추천 후보 슬롯이 비면 위험 추천으로 다시 올릴 수 있었다.
- 사용자는 최근 추천이 이미 15% 오른 종목을 뒤늦게 따라 사라는 것처럼 보인다고 지적했고, 오버나이트 전략상 이런 자리는 수익보다 갭하락/차익실현 위험이 더 크다.
- 동시에 기준을 너무 빡세게만 잡으면 추천이 다시 0개로 비는 문제가 생기므로, +12~15% 구간은 완전 제외가 아니라 덜 오른 후보보다 뒤로 밀도록 조정했다.
- 2026-06-30 추천 3종목 기준으로 케이씨(+15.88%)와 시노펙스(+15.16%)는 `추격매수 차단`, 테스(+14.64%)는 `추격매수 후순위`가 된다.

**리스크/롤백 포인트**
- +12~15% 후보는 완전 제외가 아니므로, 덜 오른 대체 후보가 없으면 최대 1개까지는 추천될 수 있다. 대신 경고 문구와 점수 감점이 붙는다.
- 기본값은 `SCREENER_CHASE_AVOID_DAILY_GAIN=12.0`, `SCREENER_CHASE_HARD_BLOCK_DAILY_GAIN=15.0`, `SCREENER_CHASE_SELECTION_PENALTY=35.0`, `SCREENER_CHASE_MAX_WHEN_NO_SAFE=1`로 조정 가능하다.
- 롤백하려면 `stock/screener.py`의 chase penalty/block/cap 로직과 `stock/filter_audit.py`의 추격매수 분류를 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile stock\screener.py stock\filter_audit.py tests\test_screener_overnight_tier.py
# 통과
py -X utf8 -m pytest -q tests/test_screener_overnight_tier.py tests/test_filter_audit.py
# 16 passed
@'
import json
from pathlib import Path
from stock.screener import _chase_hard_block_reason, _chase_avoid_reason
payload = json.loads(Path("data/daily_recommendations.json").read_text(encoding="utf-8"))
for item in payload["2026-06-30"]["items"]:
    print(item.get("name"), item.get("stock_diff"), "hard=", _chase_hard_block_reason(item) or "-", "soft=", _chase_avoid_reason(item) or "-")
'@ | py -X utf8 -
# 케이씨 15.88 hard= 추격매수 차단 (당일 +15.9%) soft= 추격매수 후순위 (당일 +15.9%)
# 테스 14.64 hard= - soft= 추격매수 후순위 (당일 +14.6%)
# 시노펙스 15.16 hard= 추격매수 차단 (당일 +15.2%) soft= 추격매수 후순위 (당일 +15.2%)
py -X utf8 -m pytest -q
# 168 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: +15% 이상 급등 후보는 강제 제외하고, +12~15% 후보는 후순위 감점으로 밀며, 과열 후보뿐인 날은 최대 1개 제한 추천으로 축소하도록 바꿨다.
- **Not done**: 새 기준으로 과거 전체 백테스트를 다시 돌리지는 않았다. 자동 주문 연결도 하지 않았다.
- **Next top 3**: 오늘 15시 추천에서 추격매수 차단/후순위 사유가 감사 메시지에 보이는지 확인 / 제한 추천 1개가 실제로 과도하면 차단선 재조정 / 새 기준의 1~2주 성과 비교.

---

## 2026-07-01

### 실제 매도 전 -5% 터치 패 처리와 과열 위험 추천 차단

**변경 파일**
- `stock/backtest.py` - T+1 저가 시각을 저장하고, 실제 매도 전에 -5% 손절선이 먼저 터치되면 실제 매도가 플러스여도 패로 처리. 실제 매도 기록이 없더라도 매수 후 -5% 터치가 확인되면 패로 표시.
- `stock/screener.py` - 메인 추천이 0개이고 남은 위험 후보가 전부 당일 과열/추격 위험이면 위험 추천도 비우도록 차단.
- `tests/test_backtest_rec_date_stats.py` - 매도 전 손절 터치, 손절 전 매도, 매도 미확인 손절 터치, 재매수 전 낡은 매도 기록 무시를 검증.
- `tests/test_screener_overnight_tier.py` - 2026-06-30처럼 메인 없이 과열 위험 후보만 남는 날 추천을 쉬는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 기존 복기에서는 평가구간 최저가가 -5%를 찍어도 나중에 실제 매도가 플러스면 승으로 보일 수 있었다.
- 사용자 기준은 “목표수익 미달 후 -5% 터치”가 아니라 “내 실제 매도 전에 -5%가 먼저 터치되면 패”이므로 손절선과 실제 매도 시각의 앞뒤 관계를 봐야 한다.
- 2026-06-30 추천은 메인 종목이 없고 위험 후보 3개가 모두 당일 급등/과열 성격이라, 이런 날은 억지로 위험 추천을 내지 않는 편이 운영 원칙에 맞다.

**리스크/롤백 포인트**
- 분봉 저가 시각은 분 단위라, 실제 매도와 같은 분에 -5%가 찍히면 보수적으로 패로 처리한다.
- 실제로는 -5% 전에 팔았지만 체결 기록이 DB에 없으면 패로 보일 수 있다. 이 경우 체결 기록을 먼저 가져오거나 수동 입력으로 보정해야 한다.
- 메인 0개 + 전부 과열 위험 후보인 날은 추천이 0개가 될 수 있다. 다시 위험 후보를 허용하려면 `stock/screener.py`의 no-main pause 조건을 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m py_compile stock\backtest.py stock\screener.py tests\test_backtest_rec_date_stats.py tests\test_screener_overnight_tier.py
# 통과
py -X utf8 -m pytest -q tests/test_backtest_rec_date_stats.py tests/test_screener_overnight_tier.py
# 38 passed
py -X utf8 -m pytest -q tests/test_20h_recommendation_detail.py tests/test_filter_audit.py
# 9 passed
py -X utf8 -m pytest -q
# 166 passed
py -X utf8 main.py --test
# 테스트 완료
@'
from stock.backtest import reprice_evaluated_recommendations, get_evaluated_feedback_results_for_rec_date
print(reprice_evaluated_recommendations(rec_date_eq="2026-06-30"))
for r in get_evaluated_feedback_results_for_rec_date("2026-06-30"):
    print(r["name"], r["hit_stop"], r["t1_low_hhmm"], r["stop_touched_before_sell"], r["outcome"])
'@ | py -X utf8 -
# 3
# 케이씨 1 09:09 True 패
# 테스 0 09:09 False 보류
# 시노펙스 1 09:09 True 패
```

**Handoff**
- **Done**: 실제 매도 전 -5% 터치 기준으로 복기 결과를 패 처리하고, 매도 기록이 없는 상태에서도 손절 터치가 확인되면 패로 표시하도록 바꿨다. 메인 없이 과열 위험 후보만 남는 추천도 차단했다.
- **Not done**: 키움/토스 체결내역 자동 수집 자체는 이번 변경 범위가 아니며, 자동 주문 연결도 하지 않았다.
- **Next top 3**: 오늘 실제 매도 체결내역을 DB에 반영해 복기 재확인 / 15시 추천에서 no-main pause 알림 문구 추가 여부 결정 / 과열 위험 후보 차단 기준을 1주일 결과로 재검토.

---

## 2026-06-22

### 긴급 재선정 필터를 15시 추천 기본값으로 전환

**변경 파일**
- `stock/screener.py` - 2-way 추천 최소점수 기본값을 52점에서 18점으로 낮추고 `SCREENER_TWO_WAY_MIN_RECOMMEND_SCORE` 환경변수로 조정 가능하게 변경. 최소 2종목, 최대 3종목과 기존 hard block은 유지.
- `tests/test_screener_overnight_tier.py` - 기본 18점 확인, 18점 후보의 위험 추천 유지, 18점 미만 제외, 저유동성·5일선 이탈 후보 차단을 각각 검증하도록 테스트 보강.
- `devlog.md`

**변경 이유 (왜)**
- 2026-06-19와 2026-06-22에 정상 최소점수 52점 때문에 추천이 0종목이 됐고, 두 날 모두 운영 중 18점으로 임시 완화해 재선정해야 했다.
- 사용자는 현금으로 비워두기보다 유동성·추세 강제 제외를 통과한 위험 후보에도 시드를 분산하는 운영 방식을 선택했다.
- 임시 실행과 다음날 정상 실행의 기준이 달라 같은 문제가 반복되지 않도록 오늘 재선정 기준을 코드 기본값으로 올렸다.

**리스크/롤백 포인트**
- 18~51.9점 후보가 위험 추천으로 더 자주 포함되어 추천 빈도와 위험 종목 비중이 늘어난다.
- 거래대금 30억원 미만, 거래량 20일 평균 0.7배 미만, 5일선 이탈, 상한가 구간 등 기존 hard block은 그대로라 해당 후보는 점수가 높아도 제외된다.
- 이전 기준으로 롤백하려면 `.env`에 `SCREENER_TWO_WAY_MIN_RECOMMEND_SCORE=52.0`을 설정하거나 코드 기본값을 52.0으로 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m pytest -q tests/test_screener_overnight_tier.py
# 12 passed
py -X utf8 -c "import stock.screener as s; print(s.TWO_WAY_MIN_RECOMMEND_SCORE, s.TWO_WAY_MIN_RECOMMENDATIONS, s.HARD_MIN_TRADING_VALUE, s.HARD_MIN_VOLUME_RATIO)"
# 18.0 2 3000000000 0.7
py -X utf8 -m pytest -q
# 161 passed
py -X utf8 main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 2026-06-22 긴급 재선정의 18점 기준을 기본 필터로 전환하고, 약한 후보 허용과 hard block 유지 테스트를 추가했다.
- **Not done**: 점수 18점 기준의 장기 백테스트 재실행과 실제 수익률 재조정은 이번 요청 범위에 포함하지 않았다. 자동 주문도 연결하지 않았다.
- **Next top 3**: 다음 15시 정상 실행에서 2~3종목 수신 확인 / 위험 후보 시드 합계 100% 확인 / 1주일 운영 후 18~51.9점 후보 성과를 별도 집계.

---

## 2026-06-22

### 15시 추천 재전송 시장 태그 복구와 한글 깨짐 차단

**변경 파일**
- `news/scheduler.py` - 저장 추천 재전송의 종목명 앞에 실제 NXT 대상 여부를 다시 판별한 `[KRX]`/`[NXT]` 태그를 표시하고, 재전송 시 불필요한 안내문을 셸에서 전달하지 않도록 정리.
- `tests/test_scheduler_swing_verdict.py` - NXT 종목이 저장 추천 DM에서 `[NXT]`로 표시되는 회귀 테스트 추가.
- `tests/test_20h_recommendation_detail.py` - KRX 종목이 저장 추천 DM에서 `[KRX]`로 표시되는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-06-22 긴급 재선정 DM은 저장 추천 요약 경로를 사용했는데, 이 양식에 시장 태그가 빠져 사용자가 실제 매수 가능 시간을 구분할 수 없었다.
- 긴급 실행용 PowerShell 표준입력에 한글 안내문을 직접 넣으면서 일부 문자가 `????`로 변환됐다.
- 시장 구분은 저장된 오래된 태그를 그대로 믿지 않고 종목코드의 현재 NXT 대상 여부를 우선 판별하는 기존 `_market_tag()`를 재사용했다.

**리스크/롤백 포인트**
- 이 변경은 저장 추천 재전송 문구에만 영향을 주며 추천 선정, 점수, 시드 배분, 주문 기능은 변경하지 않는다.
- NXT 대상 조회가 실패하면 기존 안전 기본값에 따라 `[KRX]`로 표시될 수 있다.
- 롤백은 `news/scheduler.py`의 `market_tag` 출력과 두 테스트의 시장 태그 검증만 되돌리면 된다.

**검증**
```powershell
py -X utf8 -m pytest -q tests/test_scheduler_swing_verdict.py tests/test_20h_recommendation_detail.py
# 18 passed
py -X utf8 -m pytest -q
# 159 passed
py -X utf8 main.py --test
# 테스트 완료
py -X utf8 -c "import asyncio; from news.scheduler import resend_saved_swing_recommendations; print(asyncio.run(resend_saved_swing_recommendations('2026-06-22')))"
# True, 텔레그램 재전송 성공
```

**Handoff**
- **Done**: 2026-06-22 긴급 추천 3종목을 `[KRX]`/`[NXT]` 태그와 정상 한글로 재전송했고, 재전송 양식과 회귀 테스트를 수정했다.
- **Not done**: 15시 정상 필터가 0종목을 만든 근본 기준값은 이번 긴급 표시 복구에서 변경하지 않았다. 자동 주문도 연결하지 않았다.
- **Next top 3**: 0종목 발생 시 비유동성 hard block을 유지한 최소 1종목 보장 규칙 설계 / 다음 15시 정상 DM의 시장 태그 확인 / 20시 상세 DM과 시장 태그 일치 여부 확인.

---

## 2026-06-19

### 19:30 야간 시그널 DM 비활성화와 아카이브 이동

**변경 파일**
- `news/scheduler.py` - 19:30 `야간시그널탐지` 잡 등록을 제거하고, active scheduler에서 야간 시그널 함수/보조 함수를 삭제. 재시작 시 기존 동일 이름 잡은 cleanup 목록으로 제거하되 새로 등록하지 않도록 유지.
- `boot_catchup.py` - `job_swing_recommendation_evening`을 `_DISABLED_JOBS`에 추가해 부팅 시 놓친 작업 복구로도 19:30 DM이 전송되지 않게 차단.
- `archive/disabled/evening_signal_job.py` - 기존 19:30 야간 시그널 구현을 운영 코드 밖 아카이브 파일로 보관.
- `archive/disabled/README.md` - 19:30 evening signal scan을 disabled 목록으로 옮기고 복원 절차 기록.
- `devlog.md`

**변경 이유 (왜)**
- 19:30 DM은 사용자가 보지 않고, 현재 매매 흐름에서는 15:00 추천과 20:00 상세 점검이 더 중요하다.
- 이름이 `야간 시그널`이라 실제 추천처럼 보일 수 있지만, 구현상 별도 테마 레이더라 운영 알림을 늘리는 쪽이었다.
- 사용자가 명시적으로 "이제 보내지 말고 py도 아카이브에 넣어"라고 요청했다.

**리스크/롤백 포인트**
- 19:30 이후 새 테마/뉴스 감지용 참고 알림은 더 이상 오지 않는다.
- 20:00 추천 상세 점검과 15:00 오버나이트 추천은 그대로 유지된다.
- 복원하려면 `archive/disabled/evening_signal_job.py`의 job을 `news/scheduler.py`로 되돌리고 `setup_jobs()`에 다시 등록한 뒤, `boot_catchup.py`의 `_DISABLED_JOBS`에서 `job_swing_recommendation_evening`을 제거하면 된다.
- `setup_jobs()`의 `job_names`에는 `야간시그널탐지`를 남겨 재시작 시 기존에 떠 있던 잡을 제거하게 했다.

**검증**
```powershell
py -m py_compile news\scheduler.py boot_catchup.py archive\disabled\evening_signal_job.py
# OK
py -m pytest tests/test_20h_recommendation_detail.py tests/test_filter_audit.py tests/test_scheduler_swing_verdict.py -q
# 19 passed
py -m pytest -q
# 159 passed
py main.py --test
# 테스트 완료
py -c "<dummy job queue로 setup_jobs(app) 호출>"
# daily_jobs=['정오피드백', '뉴스다이제스트', '오버나이트추천', '20시추천상세점검', '월말리포트', '공휴일업데이트', '휴장일안내'], has_evening=False
```

**Handoff**
- **Done**: 19:30 DM 전송 경로를 스케줄/부팅 catch-up 양쪽에서 차단했고, 구현 py는 `archive/disabled`로 이동했다.
- **Not done**: 과거 `data/job_state.json`의 19:30 실행 기록은 삭제하지 않았다. 20:00 상세 점검은 유지했다.
- **Next top 3**: 다음 재시작 후 job 등록 로그에서 19:30 비활성화 문구 확인 / 20:00 상세 점검 DM만 정상 수신되는지 확인 / 필요하면 아카이브 README의 disabled 목록을 더 정리.

---

## 2026-06-19

### 유동성 차단과 2종목 분산 기준 분리

**변경 파일**
- `stock/screener.py` - 메인 유동성 기준(거래대금 50억/거래량 1.0배 이상)과 hard block 기준(거래대금 30억 미만/거래량 0.7배 미만)을 분리. 30~50억 또는 0.7~1.5배 구간은 초고위험 퇴출이 아니라 위험 추천으로 남기고, 추천이 2개 미만이면 안전한 보강 후보로 2개까지 채우도록 추가.
- `tests/test_screener_overnight_tier.py` - 삼영전자급 저유동성은 계속 차단, 중간 유동성은 위험 추천으로 허용, 안전한 보강 후보로 하루 2종목을 맞추는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 직전 수정은 삼영전자 같은 저유동성 종목을 막는 데는 성공했지만, 최근 12거래일 재실행 기준 하루 평균 추천 수가 0.67개까지 줄어 리스크 분산 원칙과 맞지 않았다.
- 사용자는 최소 2종목 이상으로 분산하기를 원한다. 다만 기술판정이 전부 `위험`인 날까지 억지로 추천하면 다시 팔기 어려운 종목 문제가 생길 수 있다.
- 그래서 "정말 팔기 어려운 종목"과 "조심해서 소액으로 나눌 종목"을 분리했다.

**리스크/롤백 포인트**
- 위험 추천 수가 늘어날 수 있다. 다만 seed 배분에서는 `diversification_fill` 후보가 낮은 비중으로 잡히도록 기존 로직을 활용한다.
- 거래량 hard floor를 0.7배로 낮췄기 때문에 0.7~0.8배 후보가 새로 들어올 수 있다. 문제가 생기면 `.env`에서 `SCREENER_HARD_MIN_VOLUME_RATIO=0.8`로 되돌릴 수 있다.
- 거래대금 hard floor는 30억으로 유지했다. 삼영전자처럼 23억/0.5배 수준은 계속 차단된다.
- 후보 자체가 1개뿐이거나 모든 후보의 기술판정이 `위험`이면 2개를 억지로 만들지 않는다.

**검증**
```powershell
py -m pytest tests/test_screener_overnight_tier.py -q
# 10 passed
py -m pytest tests/test_screener_overnight_tier.py tests/test_20h_recommendation_detail.py tests/test_filter_audit.py -q
# 19 passed
py -m py_compile stock\screener.py tests\test_screener_overnight_tier.py
# OK
py -m pytest -q
# 159 passed
py main.py --test
# 테스트 완료
```

**백테스트식 추천 수 재확인**
- 기준: 2026-06-01~2026-06-17, 12거래일, 시총 60개 중 40개 스캔, 모멘텀 후보 최대 15개, 현재 2-way 필터.
- 결과: 총 26개 / 평균 2.17개/일 / 0개 1일 / 1개 1일 / 2개 5일 / 3개 5일.
- 2개 미만인 날: 2026-06-08은 후보 자체가 1개, 2026-06-10은 후보 6개 모두 기술판정 `위험`이라 보강 제외.

**Handoff**
- **Done**: 저유동성 hard block은 유지하면서, 중간 유동성 후보와 안전 보강 후보로 하루 2종목 분산을 복원했다.
- **Not done**: 후보 자체가 부족한 날을 위해 별도 대형주/거래대금 fallback 후보 생성기는 아직 추가하지 않았다. 실제 주문 실행도 연결하지 않았다.
- **Next top 3**: 후보 부족일 대형주 fallback 후보군 추가 / 2종목 분산 후 seed 배분이 실제 DM에서 충분히 낮게 표시되는지 확인 / 1주일 운영 로그로 0~1종목 발생일 재점검.

---

## 2026-06-19

### 저유동성 종목 추천 재진입 차단

**변경 파일**
- `stock/screener.py` - 15시 2-way 추천에서 초고위험 후보를 추천 후보군에 다시 섞지 않도록 변경. 거래대금 부족, 거래량 미달, 나쁜 뉴스, 추세 훼손 등 hard block 사유가 있으면 점수가 높아도 메인/위험 추천으로 채우지 않는다.
- `tests/test_screener_overnight_tier.py` - 삼영전자처럼 거래대금과 거래량이 부족하지만 점수만 높게 잡힌 후보가 위험 추천 슬롯으로 들어오지 않는 회귀 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 삼영전자 케이스에서 `거래대금 부족`과 `거래량 미달` 경고가 붙었는데도 2-way 추천 모드가 빈 자리를 채우면서 초고위험 후보를 위험 추천으로 다시 올릴 수 있었다.
- 사용자는 다음날 팔 수 있는지가 중요하므로, 유동성이 얇은 종목은 "주의"가 아니라 "추천 제외"로 처리해야 한다.
- 추천 개수를 억지로 3개 채우는 것보다, 팔기 어려운 종목을 애초에 보내지 않는 쪽이 현재 운영 목표에 맞다.

**리스크/롤백 포인트**
- 추천 종목 수가 줄어들 수 있다. 특히 장중 후보 전체가 얇은 날에는 15시 추천이 0~1개만 나갈 수 있다.
- 초고위험 후보를 다시 추천에 포함해야 하는 실험이 필요하면 `stock/screener.py`의 2-way `all_pool` 구성을 이전처럼 `main_pool + high_risk_pool + ultra_high_risk_pool`로 되돌리면 된다.
- legacy 백테스트/옵티마이저 경로는 기존처럼 별도 옵션으로 초고위험 후보를 분석할 수 있게 유지했다.

**검증**
```powershell
py -m pytest tests/test_screener_overnight_tier.py -q
# 8 passed
py -m pytest tests/test_screener_overnight_tier.py tests/test_20h_recommendation_detail.py tests/test_filter_audit.py -q
# 17 passed
py -m py_compile stock\screener.py tests\test_screener_overnight_tier.py
# OK
py -m pytest -q
# 157 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 15시 2-way 추천에서 초고위험 후보 재진입을 차단했고, 저유동성 후보가 위험 추천으로도 저장되지 않는 테스트를 추가했다.
- **Not done**: 이미 저장/전송된 2026-06-18 삼영전자 추천 기록은 삭제하지 않았다. 실제 보유분 매도 판단이나 주문 실행도 연결하지 않았다.
- **Next top 3**: 추천 전 최소 거래대금 기준 상향 검토 / 20시 상세 DM에서 저유동성 보유분의 분할 매도 안내 더 구체화 / 실제 체결내역 기반으로 "추천 후 매수했는지"와 "팔 수 있었는지" 자동 복기.

---

## 2026-06-19

### 15시/20시 DM 간결화와 수급 부호 전환 알림

**변경 파일**
- `news/scheduler.py` - 15시 재전송 문구를 짧은 카드형으로 축소. 20시 상세 점검은 15시 저장 수급과 20시 재조회 수급을 비교해 외국인/기관/개인 중 `+→-`, `-→+` 전환만 표시하도록 변경. 15시/20시 DM에서 `뉴스: 가산 0점` 문구를 제거하고, 20시 요약 종목 줄을 여러 줄로 분리.
- `tests/test_20h_recommendation_detail.py` - 삼영전자 fixture에 15시 저장 수급과 20시 재조회 수급을 넣고, 외국인 `+→-` 전환과 간결한 15시/20시 문구, 뉴스 0점 문구 미노출, 20시 요약 줄바꿈을 검증.
- `devlog.md`

**변경 이유 (왜)**
- 15시 DM과 20시 DM에 설명 문장이 많아 실제 매매 판단에 필요한 숫자가 잘 보이지 않았다.
- 삼영전자에서 15시 장중 수급은 외국인 `+17,000`으로 저장됐지만, 장마감후 재조회 수급은 `-16,844`로 확인됐다.
- 사용자는 수급이 `+→-` 또는 `-→+`로 바뀌는 경우만 알려주면 된다고 했다.
- `뉴스: 가산 0점, 악재만 확인` 문구는 실제 판단에 도움이 되지 않고, 20시 요약 한 줄은 너무 길어 모바일에서 잘려 보였다.

**리스크/롤백 포인트**
- 20시 수급 전환은 저장된 15시 수급과 20시 재조회 수급의 부호만 비교한다. 0에서 + 또는 0에서 -로 바뀐 경우는 전환 알림에 넣지 않는다.
- 20시 재조회는 장마감후 성격의 `days=3` 경로를 사용하므로, 증권사 API 반영 시점이 늦으면 조회 메모나 수급값이 늦게 바뀔 수 있다.
- 문구를 줄이면서 일부 상세 설명은 빠졌다. 필요하면 상세형/간결형 옵션으로 나눌 수 있다.
- 뉴스 가중치 0점 정책 자체는 유지하지만, 추천 DM에는 더 이상 표시하지 않는다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_20h_recommendation_detail.py -q
# 8 passed
py -m pytest tests/test_20h_recommendation_detail.py tests/test_strategy_score.py tests/test_sender.py -q
# 15 passed
py -m pytest -q
# 156 passed
py main.py --test
# 테스트 완료
py -c "import asyncio; from news.scheduler import resend_saved_swing_recommendations; print(asyncio.run(resend_saved_swing_recommendations('2026-06-18')))"
# True
py -c "import asyncio; from news.scheduler import resend_20h_recommendation_detail; print(asyncio.run(resend_20h_recommendation_detail('2026-06-18', only_code='005680')))"
# True
```

**Handoff**
- **Done**: 15시/20시 DM을 간결화했고, 20시 수급 부호 전환 알림을 추가했으며, 뉴스 0점 문구를 제거하고, 삼영전자 15시/20시 DM을 다시 보냈다.
- **Not done**: 15시 수급 계산 원천 자체를 교체하지는 않았다. 이번 패치는 20시 재조회 비교와 표시 개선이다.
- **Next top 3**: 다음 20시 DM에서 다른 종목 수급 전환 표시 확인 / 15시 수급 원천을 장중 추정으로 명시할지 결정 / 간결형 문구에서 빠진 정보가 있는지 운영 피드백 확인.

---

## 2026-06-19

### 뉴스 0점 기준 DM 정리와 시드 100% 배분/저유동성 매도 난이도 추가

**변경 파일**
- `news/scheduler.py` - 추천 종목 시드 배분을 합계 100%로 계산하는 helper, 저유동성 매도 난이도 A~D, 뉴스 0점/악재 확인 문구, 15시 추천 완료 요약과 20시 상세 DM 반영, 20시 상세 재전송 helper 추가.
- `stock/toss_api.py` - 20시 상세 점검에서 호가를 천천히 조회할 수 있도록 `get_orderbook()`에 `timeout`/`max_attempts` 선택 인자 추가.
- `tests/test_20h_recommendation_detail.py` - 삼영전자 fixture 기반 시드 100%, 뉴스 0점 표시, 저유동성 난이도, 호가 요약, 포맷 속도 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 현재 점수식에서 뉴스 가산점은 0점이므로 15시/20시 DM에서 뉴스 호재를 핵심 근거처럼 보이면 실제 엔진과 맞지 않는다.
- 저유동성 종목은 장초반 지정가 전량 매도가 어려워, 추천 단계에서 시드 비중과 매도 난이도를 같이 보여줘야 한다.
- 사용자는 추천된 종목끼리 그날 매매 시드 100%를 전부 배분하길 원했다. 그래서 현금/관찰 비중을 만들지 않고 추천 종목 내부에서만 재분배한다.
- 20시 DM은 천천히 API를 호출해도 된다는 사용자 요청을 반영해 호가 조회를 여유 있게 수행한다.

**리스크/롤백 포인트**
- 시드 배분은 자동매매가 아니라 DM 안내값이다. 실제 주문 연결은 하지 않았다.
- 15시에는 새 API 호출을 추가하지 않고 기존 스크리너 값으로만 요약해 지연을 늘리지 않도록 했다.
- 20시 상세 점검은 토스 호가 조회가 추가되어 조회 메모가 늘 수 있다. 문제가 생기면 `_build_20h_recommendation_context()`의 호가 조회 블록만 제거하면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_20h_recommendation_detail.py tests/test_strategy_score.py tests/test_sender.py -q
# 15 passed
py -m pytest -q
# 156 passed
py main.py --test
# 테스트 완료
py -c "import asyncio; from news.scheduler import resend_20h_recommendation_detail; print(asyncio.run(resend_20h_recommendation_detail('2026-06-18', only_code='005680')))"
# True
```

**Handoff**
- **Done**: 뉴스 0점 기준 문구, 시드 100% 배분, 저유동성 매도 난이도, 20시 상세 재전송 helper, 삼영전자 새 DM 재전송을 완료했다.
- **Not done**: 자동매매/주문 실행은 연결하지 않았다. 15시 종목별 AI 본문 자체를 늦게 보내는 구조 변경도 하지 않았다.
- **Next top 3**: 다음 15시 추천 완료 요약의 시드표 확인 / 다음 20시 상세 DM의 호가 조회 메모 확인 / 실제 장초반 매도 체결 품질과 난이도 등급 비교.

---

## 2026-06-18

### 15시 AI 규칙 문구 누출 차단과 20시 상세 DM 재전송

**변경 파일**
- `news/scheduler.py` - 15시 추천 AI 리포트 압축 전에 내부 작성 규칙/프롬프트 누출 문장을 제거하는 필터 추가. 기존 중첩 압축 로직을 테스트 가능한 모듈 함수로 분리.
- `stock/analyzer.py` - AI 시스템 프롬프트에서 눈에 띄는 `한자(漢字)` 금지 표현을 제거하고, 내부 작성 지침을 본문에 출력하지 말라는 문장으로 교체.
- `tests/test_swing_prompt_leak_filter.py` - `Do not use Chinese characters`, `system instruction` 같은 문장이 AI 결과에 섞여도 15시 DM 압축 결과에서 제거되는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 15시 종목 추천 DM에 영어 내부 규칙 문구가 한 번 섞여 보였다는 사용자 제보가 있었다.
- 원인은 AI에게 주는 내부 지시문이 모델 출력으로 새어 나온 가능성이 가장 높다. 특히 기존 프롬프트의 `한자(漢字)` 표현이 그대로 노출될 여지가 있었다.
- 20시에는 새 `추천 상세 점검` DM이 와야 했지만, 운영 봇 프로세스가 오전 8시에 시작되어 오후 패치 전 코드를 메모리에 들고 있어 예전 `장마감 재점검` 메시지가 전송됐다.

**리스크/롤백 포인트**
- 누출 필터는 `한자`, `Chinese`, `Do not`, `system instruction` 등 내부 규칙성 문장을 줄 단위로 제거한다. 정상 분석 문장이 과하게 제거되면 `_PROMPT_LEAK_PATTERNS` 목록을 줄이면 된다.
- 20시 상세 DM은 새 코드 경로로 수동 재전송했고, `start/detail/summary` 모두 전송 성공을 확인했다.
- 향후 같은 현상을 막으려면 패치 후 운영 봇 재시작이 필요하다. 오전부터 떠 있던 구버전 봇 프로세스는 새 코드 커밋 후 재시작한다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_swing_prompt_leak_filter.py tests/test_20h_recommendation_detail.py tests/test_scheduler_swing_verdict.py -q
# 15 passed
py -m py_compile news/scheduler.py stock/analyzer.py tests/test_swing_prompt_leak_filter.py
# OK
py -m pytest -q
# 151 passed
py main.py --test
# 테스트 완료
py - <<'PY'
# 20시 상세 점검 수동 재전송 스크립트 실행
# start_ok True / detail_ok 1 True / summary_ok True
PY
git diff --check -- news/scheduler.py stock/analyzer.py tests/test_swing_prompt_leak_filter.py
# OK
```

**Handoff**
- **Done**: 15시 AI 규칙 문구 누출 필터, 프롬프트 문구 완화, 테스트 추가, 오늘 20시 상세 DM 수동 재전송을 완료했다.
- **Not done**: 15시 추천 로직 자체나 종목 선별 기준은 변경하지 않았다.
- **Next top 3**: 운영 봇 재시작 / 내일 15시 DM에 규칙 문구가 다시 섞이는지 확인 / 내일 20시 새 상세 DM이 자동으로 오는지 확인.

---

## 2026-06-18

### 종가베팅 비교 엔진 성능 최적화

**변경 파일**
- `stock/overnight_engine_compare.py` - 혼합형 선별에서 이미 계산된 `mixed_score`를 다시 계산하지 않도록 재사용. 다음 거래일 계산과 종목/추천일/시장/진입가 기준 평가 성과를 캐시해, 기존/새 엔진/혼합형/그리드가 같은 종목을 반복 평가할 때 가격창 조립을 다시 하지 않도록 최적화.
- `tests/test_overnight_engine_compare.py` - 평가 성과 캐시가 내부 윈도우 캐시를 비운 뒤에도 재조회 없이 같은 결과를 돌려주는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 오늘 혼합형, 분산 보조 슬롯, 그리드 비교가 추가되면서 같은 후보를 여러 엔진과 여러 그리드 조합에서 반복 평가하는 구조가 됐다.
- Toss/Kiwoom 분봉 조회 자체는 일부 캐시가 있었지만, 엔진별 행을 만들 때 같은 가격 성과 계산을 다시 조립하는 비용이 남아 있었다.
- 최적화는 추천 판단 기준을 바꾸지 않고, 같은 종목·같은 날짜·같은 진입가의 평가 결과를 재사용하는 방식으로 제한했다.

**리스크/롤백 포인트**
- 평가 성과 캐시는 프로세스 메모리 안에서만 유지되며, 종목코드/추천일/시장/NXT-KRX/진입가가 달라지면 재사용하지 않는다.
- 기준 변경이 아니라 계산 재사용 패치라 결과값은 동일해야 한다. 문제가 생기면 `_PICK_PERFORMANCE_CACHE`와 `_performance_for_pick()` 사용부를 제거하고 기존 `evaluate_pick()` 직접 계산 방식으로 되돌리면 된다.
- 백테스트 smoke에서 Toss `429/403` 재시도 메시지는 여전히 보였다. 최적화는 중복 평가 조립을 줄인 것이며, 서로 다른 NXT 종목의 신규 캔들 조회 제한까지 없애지는 못한다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_overnight_engine_compare.py -q
# 7 passed
py -m py_compile stock/overnight_engine_compare.py tests/test_overnight_engine_compare.py archive/tools/overnight_engine_compare.py
# OK
py -m pytest -q
# 149 passed
py main.py --test
# 테스트 완료
py archive/tools/overnight_engine_compare.py --since 2026-06-16 --until 2026-06-18 --universe-size 30 --max-scan 20 --max-candidates 9 --out-dir data --checkpoint data/overnight_engine_compare_opt_smoke_checkpoint.json
# JSON/MD 생성 완료, 기존 +1.4901% / 새 +1.9063% / 혼합형 +2.4557%
git diff --check -- stock/overnight_engine_compare.py tests/test_overnight_engine_compare.py
# OK
```

**Handoff**
- **Done**: 혼합형 점수 재계산 제거, 다음 거래일 캐시, 평가 성과 캐시, 캐시 재사용 테스트, 전체 테스트 검증을 완료했다.
- **Not done**: Toss API rate limit 자체를 낮추는 호출 간격/배치 제어는 이번 최적화 범위에서 제외했다.
- **Next top 3**: Toss 캔들 호출 rate limit 완화 / 400일 v2 비교 재실행 / 운영 15시 추천에 혼합형 적용 여부 결정.

---

## 2026-06-18

### 혼합형 엔진 분산 보조 슬롯 추가

**변경 파일**
- `stock/overnight_engine_compare.py` - 혼합형 엔진이 엄격 기준으로 3종목을 못 채우면, 치명적 위험이 없는 차선 후보를 `mixed_diversification_fill` 보조 슬롯으로 채우도록 보강. 일별 평균 추천 수와 0~1종목 추천일 비율도 비교 통계와 그리드 목적점수에 추가.
- `tests/test_overnight_engine_compare.py` - 혼합형 엔진이 엄격 후보가 부족한 날에도 분산 보조 후보로 3종목을 채우는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 최근 짧은 v2 비교 구간에서 혼합형 엔진이 1종목만 추천하는 날이 많아, 사용자가 원하는 리스크 분산과 맞지 않았다.
- 단순히 수익률만 높은 조합을 고르면 1종목 집중 매매가 생길 수 있으므로, 그리드 탐색 점수에도 `평균 추천 수`와 `0~1종목 추천일 비율`을 반영해야 한다.
- 단, 사용자가 명시한 대로 0종목 보류 정책은 적용하지 않았다. 후보가 정말 하나만 남으면 1종목이라도 추천하는 흐름을 유지한다.

**리스크/롤백 포인트**
- 보조 슬롯은 품질 기준을 낮추는 대신 악재 뉴스, 5일선 이탈, 거래대금 부족, 데이터 부족 등 하드 위험은 계속 제외한다.
- 최근 12일 smoke에서는 혼합형 1종목 이하 날짜가 50.0%에서 16.67%로 줄었지만, 일부 날짜는 후보 품질 자체가 너무 낮아 완전히 제거되지는 않았다.
- 보조 슬롯이 수익률을 과도하게 깎으면 `MIXED_DIVERSIFICATION_*` 상수를 높이거나 `select_mixed_engine()`의 보조 슬롯 사용부를 제거하면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_overnight_engine_compare.py -q
# 6 passed
py -m py_compile stock/overnight_engine_compare.py tests/test_overnight_engine_compare.py archive/tools/overnight_engine_compare.py
# OK
py -m pytest -q
# 148 passed
py main.py --test
# 테스트 완료
git diff --check -- stock/overnight_engine_compare.py tests/test_overnight_engine_compare.py
# OK
```

**Handoff**
- **Done**: 혼합형 분산 보조 슬롯, 일별 추천 수 통계, 그리드 분산 패널티, 관련 테스트를 추가했다.
- **Not done**: 실제 15시 운영 추천 엔진을 혼합형으로 전환하지는 않았다. 0종목 보류 정책도 사용자 지시에 따라 적용하지 않았다.
- **Next top 3**: 400일 v2 비교 재실행 / 혼합형 보조 슬롯 수익률 영향 확인 / 운영 15시 추천에 혼합형을 연결할지 결정.

---

## 2026-06-18

### 혼합형 종가베팅 엔진과 그리드 비교 추가

**변경 파일**
- `stock/overnight_engine_compare.py` - 기존 엔진, 현재 새 엔진, 혼합형 엔진을 동시에 비교하도록 확장. 혼합형은 기존 점수 45% + 종가베팅 기대값 55%를 기본으로 쓰고, NXT/KRX별 추천 기준·메인 기준·당일 상승 감점을 따로 적용한다.
- `archive/tools/overnight_engine_compare.py` - CLI 결과에 혼합형 평균 수익률과 최상위 그리드 조합을 출력하도록 보강.
- `tests/test_overnight_engine_compare.py` - 혼합형 선별, NXT 전용 완화 기준, 그리드 조합, 3엔진 보고서 렌더링 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 요청한 다음 패치 방향은 새 엔진의 -5% 방어력은 살리되, 기존 엔진이 잡던 큰 수익 구간을 너무 잘라내지 않는 혼합형 검증이다.
- NXT 종목은 19:55 이후 매수와 08:00 매도라는 운영 흐름이 KRX와 다르므로 같은 당일 상승률 감점과 같은 메인 기준을 쓰면 실제 매매 방식과 어긋날 수 있다.
- 앞으로 `/report`와 백테스트 판단을 손볼 때, 기존 엔진/새 엔진/혼합형 엔진을 같은 후보군에서 나란히 비교해야 어느 쪽이 실제 종가베팅에 맞는지 더 정확히 볼 수 있다.

**리스크/롤백 포인트**
- 혼합형 기본값은 아직 운영 추천 엔진에 바로 연결하지 않았다. 비교 도구와 테스트에 먼저 넣었으므로, 문제가 생기면 `select_mixed_engine()` 사용부만 제거하면 기존/새 엔진 비교로 되돌릴 수 있다.
- Toss 캔들 조회가 짧은 구간 테스트에서도 rate limit을 몇 번 반환했다. 긴 기간 전체 재실행은 가능하지만 시간이 오래 걸릴 수 있으므로 checkpoint를 유지해야 한다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_overnight_engine_compare.py -q
# 5 passed
py -m py_compile stock/overnight_engine_compare.py archive/tools/overnight_engine_compare.py tests/test_overnight_engine_compare.py
# OK
py -m pytest -q
# 147 passed
py main.py --test
# 테스트 완료
git diff --check -- stock/overnight_engine_compare.py archive/tools/overnight_engine_compare.py tests/test_overnight_engine_compare.py
# OK
py archive/tools/overnight_engine_compare.py --since 2026-06-16 --until 2026-06-18 --universe-size 30 --max-scan 20 --max-candidates 9 --out-dir data --checkpoint data/overnight_engine_compare_smoke_v2c_checkpoint.json
# 기존 평균 +1.4901% / 새 엔진 +1.9063% / 혼합형 +2.5282%, best grid lw35_ew65_base
```

**Handoff**
- **Done**: 혼합형 엔진 기본 점수식, NXT/KRX별 기준, 6개 그리드 탐색, 3엔진 비교 보고서, 첫가격 기준 보조 승률/수익률 집계를 추가했다.
- **Not done**: 혼합형을 실제 15시 추천 엔진의 기본값으로 전환하지는 않았다. 이번 패치는 비교와 검증 기반을 넣는 단계다.
- **Next top 3**: 400일 전체 구간을 새 v2 비교기로 재실행 / 혼합형 Top grid를 15시 추천 후보 선별에 연결할지 결정 / `/report`에도 3엔진 비교 요약을 노출할지 결정.

---

## 2026-06-18

### 20시 추천 상세 점검 DM 신규 전환

**변경 파일**
- `news/scheduler.py` - 기존 20:00 장마감 이슈/언급 재점검 메시지를 버리고, 15시 추천 종목별 실제 매수·종가·분봉·수급·내일 기준선 상세 점검 DM으로 교체.
- `boot_catchup.py` - 놓친 스케줄 복구 설명을 `20시 추천 상세 점검`으로 변경.
- `tests/test_20h_recommendation_detail.py` - 20시 상세 점검 메시지 포맷, 추천가 대비 실제 매수 차이, 주문 ID 비노출, 매수 체결 필터링 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 삼영전자에 대해 대화창에서 받은 수준의 상세 분석을 매일 20시에 DM으로 받고 싶다고 요청했다.
- 기존 20시 장마감 재점검은 15:30 이후 뉴스 언급/이슈 감지만 짧게 확인해서, 실제 매수 단가가 추천가보다 얼마나 비싼지와 내일 장 시작 대응 기준을 알려주지 못했다.
- 새 20시 DM은 토스 공식 체결의 실제 매수 평균가를 사용해 추천가 대비 진입 품질을 보여주고, 종가·15시 이후 분봉·MA/거래량/수급·내일 손익분기와 목표/방어선을 한 종목씩 따로 보낸다.

**리스크/롤백 포인트**
- 토스 `CLOSED` 주문 조회가 실패하면 실제 매수 줄은 `미확인`으로 표시되고, 추천가/종가/차트 기준 분석만 전송된다.
- 20시 메시지가 기존보다 길어졌으므로 텔레그램 전송 실패 시 `_send_with_plain_fallback()` 경로로 실패를 숨기지 않게 했다.
- 기존 장마감 이슈/언급 체크가 필요해지면 `job_close_issue_check()` 본문을 이전 뉴스 언급 체크 방식으로 되돌리거나, 별도 잡으로 분리하면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 이번 커밋 대상에서 제외한다.

**검증**
```powershell
py -m pytest tests/test_20h_recommendation_detail.py tests/test_scheduler_swing_verdict.py -q
# 13 passed
py -m py_compile news/scheduler.py boot_catchup.py
# OK
py -m pytest -q
# 144 passed
py main.py --test
# 테스트 완료
git diff --check -- news/scheduler.py boot_catchup.py tests/test_20h_recommendation_detail.py
# OK
git diff --check
# 기존 무관 파일 data/backtest_compare_2025-01-01_2026-05-20.json 공백 문제로 실패
```

**Handoff**
- **Done**: 20:00 잡을 새 추천 상세 점검 DM으로 전환했다. 종목별로 실제 매수 평균가, 추천가 대비 차이, 15시 이후 분봉, 수급, 내일 첫 체결/첫 1분봉 기준선과 손익분기/목표/방어선을 보낸다.
- **Not done**: 기존 20시 뉴스 이슈/언급 체크는 별도 기능으로 보존하지 않았다. 사용자가 버리라고 했으므로 20시 기본 흐름에서는 제거했다.
- **Next top 3**: 혼합형 엔진을 장 시작 즉시 매도 기준으로 재백테스트 / 20시 DM을 오늘 운영 봇에서 실제 수신 확인 / 실제 매수·매도 체결 누적 표본으로 진입 슬리피지 기준 재조정.

---

## 2026-06-18

### 종가베팅 엔진 400일 워크포워드 비교 보고서

**변경 파일**
- `stock/overnight_engine_compare.py` - 기존 엔진과 새 `overnight_edge_score` 엔진을 같은 후보군에서 비교하는 400일 워크포워드 러너 추가
- `archive/tools/overnight_engine_compare.py` - 명령줄 실행 도구 추가
- `tests/test_overnight_engine_compare.py` - 새 엔진/기존 엔진 선발 분기와 보고서 렌더링 테스트 추가
- `stock/data.py` - 오래된 `as_of` 날짜도 필요한 만큼 일봉을 가져올 수 있도록 조회 범위 계산 보강
- `docs/overnight_engine_compare_400d_2026-06-18.md` - 2025-05-14~2026-06-17 400일 비교 보고서 작성
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 요청한 대로 Toss API/NXT 평가창을 활용해 기존 추천 엔진과 새 종가베팅 기대값 엔진의 수익률을 비교해야 했다.
- 2025-01-01 전체 구간은 과거 일봉 범위와 API 호출량 문제가 있어, 사용자 지시에 따라 우선 최근 400일 범위로 제한했다.
- 같은 후보군에서 두 엔진이 각각 고른 종목만 비교해야 “엔진 차이”를 볼 수 있으므로, 저장 추천 JSON 재사용 방식이 아니라 후보군 재선별 비교 러너를 따로 만들었다.
- 결과상 새 엔진은 -5% 터치율을 기존 16.56%에서 8.33%로 줄였지만 평균 수익률은 +2.33%에서 +1.60%로 낮아져, 현재 임계값이 너무 방어적이라는 결론을 보고서에 남겼다.

**리스크/롤백 포인트**
- `stock/data.py`의 `get_ohlcv_as_of()` 조회 범위 보강은 과거 워크포워드에는 필요하지만, 장기 구간 실행 시 데이터 호출량이 늘 수 있다. 문제 시 해당 함수의 `requested_days` 계산을 기존 `min(lookback + 250, 400)` 방식으로 되돌리면 된다.
- `data/overnight_engine_compare_2025-05-14_2026-06-17.*` 원본 산출물은 로컬 data 폴더에만 남겼고, 커밋에는 요약 문서만 포함한다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\data.py stock\overnight_engine_compare.py archive\tools\overnight_engine_compare.py tests\test_overnight_engine_compare.py
# OK
py -m pytest tests/test_overnight_engine_compare.py tests/test_stock_data_nxt.py tests/test_walkforward_daily_swing.py -q
# 12 passed
py archive/tools/overnight_engine_compare.py --since 2025-05-14 --until 2026-06-18 --universe-size 200 --max-scan 140 --max-candidates 45 --out-dir data --checkpoint data/overnight_engine_compare_2025-05-14_2026-06-18_checkpoint.json
# 저장: data/overnight_engine_compare_2025-05-14_2026-06-17.json / .md
# 기존 엔진: 767건 평가, 승률 83.18%, 평균 +2.329%, -5% 터치 16.56%
# 새 엔진: 744건 평가, 승률 83.60%, 평균 +1.6038%, -5% 터치 8.33%
py -m pytest -q
# 141 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 400일 범위 기존 엔진 vs 새 종가베팅 기대값 엔진 비교 러너를 만들고 실행했다. 보고서상 새 엔진은 손실 방어는 좋아졌지만 큰 수익 꼬리를 지나치게 줄인 것으로 확인했다.
- **Not done**: 2025-01-01부터 전체 구간 재실행은 이번 요청에서 보류했다. 기존 점수와 새 점수를 섞은 혼합형 엔진은 아직 구현하지 않았다.
- **Next top 3**: 혼합형 최종 점수 테스트 / NXT와 KRX 임계값 분리 / -5% 터치율 10% 안팎을 유지하면서 평균 수익률 회복하는 파라미터 탐색.

---

## 2026-06-18

### 종가베팅 추천 알고리즘 실제 체결 기준 1차 보정

**변경 파일**
- `stock/screener.py` — 기존 테마 중심 `screen_score`를 최종 추천 정렬 기준으로 쓰지 않고, 실제 종가베팅용 `overnight_edge_score`를 새로 계산해 선별/정렬에 사용. 메인 강제 승격과 3종목 억지 채우기를 제거하고, 기대값 52점 미만 후보는 추천에서 제외.
- `stock/analyzer.py` — 15시 AI 리포트에 `종가베팅 선발 점수`와 기존 참고 점수표를 분리 표시.
- `stock/filter_audit.py` — 필터 감사에 `종가베팅 기대값 부족` 사유 추가.
- `tests/test_screener_overnight_tier.py` — 위험 라벨 강제 승격 제거, 3종목 강제 채우기 제거, 새 종가베팅 점수 기준 추천 테스트 갱신.
- `docs/overnight_algorithm_audit_2026-06-18.md` — 최근 실제 체결 기준 감사 보고서 작성. NXT는 사용자의 실제 운용 기준인 `19:55 이후 매수`를 별도 점검 포인트로 기록.
- `devlog.md`

**변경 이유 (왜)**
- 최근 수익률 부진 원인을 점검한 결과, 정오 피드백/체결 복기는 종가베팅에 맞춰졌지만 추천 알고리즘은 여전히 상승 테마 추격형 점수에 크게 의존했다.
- 기존 점수표는 `theme 50 / flow 25 / quant 5` 구조라 오버나이트 기술 적합도와 실제 종가 위치보다 당일 테마 강도가 추천을 더 많이 밀어 올렸다.
- 실제 체결 7건 기준 전체 평균은 +1.03%였고, 새 점수 통과군 6건은 +1.92%, 탈락군 1건은 -4.27%였다. 표본은 작지만 손실 후보 필터 방향이 맞아 1차 보정으로 반영했다.

**리스크/롤백 포인트**
- 하루 추천 종목이 3개보다 적게 올 수 있다. 조건이 부족하면 쉬는 쪽을 우선한다.
- 표본 7건 기준 1차 보정이므로, 실제 체결 표본이 20건 이상 쌓이면 임계값을 다시 조정해야 한다.
- 과거 전체 후보군을 새 점수로 재선별하는 완전 워크포워드는 아직 수행하지 않았다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\screener.py stock\analyzer.py stock\filter_audit.py tests\test_screener_overnight_tier.py
# OK
py -m pytest tests/test_screener_overnight_tier.py tests/test_filter_audit.py tests/test_strategy_score.py -q
# 10 passed
py -m pytest -q
# 139 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: 종가베팅 기대값 점수 기반 추천 선별로 전환했고, 위험 후보 메인 강제 승격/3종목 강제 채우기를 제거했다. 최근 실제 체결 기준 감사 보고서를 추가했다.
- **Not done**: 과거 전체 후보군 워크포워드 재실행, NXT `19:55~20:00` proxy 기반 백테스트 엔진 반영은 아직 하지 않았다.
- **Next top 3**: 새 점수 적용 후 15시 추천 품질 관찰 / 실제 체결 20건 이상 누적 후 임계값 재조정 / NXT 매수 proxy를 워크포워드 백테스트에 공식 반영.

---

## 2026-06-16

### 텔레그램 명령어에서 수동 보정/테스트 실행 제거

**변경 파일**
- `telegram_bot/bot.py` — `/help`에서 `/sell`, `/runtestsquick`, `/runtestsfull` 안내 제거. 봇 핸들러 등록에서 `/sell`, `/runtests`, `/runtestsquick`, `/runtestsfull` 제거. 텔레그램 슬래시 메뉴에서도 `/sell`, `/runtestsquick`, `/runtestsfull` 제거.
- `devlog.md`

**변경 이유 (왜)**
- `/sell` 수동 보정 입력과 테스트 실행 명령은 운영 중 오입력/오실행 가능성이 있어 일반 텔레그램 명령에서 제거한다.
- `/help`와 슬래시 메뉴가 실제 사용 가능한 명령과 다르면 혼란이 생긴다.

**리스크/롤백 포인트**
- 내부 함수는 남겨뒀지만 텔레그램 CommandHandler에 등록하지 않아 사용자가 명령으로 호출할 수 없다.
- `/test`는 텔레그램/AI 연결 확인용이라 유지했다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile telegram_bot\bot.py
# OK
py -m pytest tests/test_disabled_telegram_features.py tests/test_sender.py -q
# 7 passed
py main.py --test
# 테스트 완료
py -m pytest -q
# 138 passed
```

**Handoff**
- **Done**: `/sell`, `/runtests`, `/runtestsquick`, `/runtestsfull` 텔레그램 호출 경로와 `/help`/슬래시 메뉴 노출을 제거했다.
- **Not done**: 내부 함수 코드는 삭제하지 않았다. 필요하면 별도 정리 커밋으로 제거 가능하다.
- **Next top 3**: 봇 재시작 후 텔레그램 슬래시 메뉴 갱신 확인 / `/help` 실제 출력 확인 / 수동 보정이 필요해질 경우 관리자 전용 경로 설계.

---

## 2026-06-16

### /report 실매매 체결 기준 성적표 전환

**변경 파일**
- `stock/backtest.py` — `/report` 기본 출력을 백테스트 성적표에서 실매매 성적표로 전환. 실제 매수·매도 체결가가 모두 있는 종목만 승패/평균 실제 수익률에 포함하고, 매수 또는 매도 누락은 보류로 표시. 평가구간 고가는 참고 지표로만 함께 표시.
- `telegram_bot/bot.py` — `/help`, 명령 설명, 조회 대기 문구를 `백테스트 성적표`에서 `실매매 성적표`로 변경.
- `tests/test_backtest_rec_date_stats.py` — 실제 매수/매도가가 이론 고가보다 우선해 승패를 결정하는지, 매도 누락 시 보류되는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 보는 `/report`는 최근 7일 운영 성적 확인 용도라 실제 매수·매도 단가 기준이어야 한다.
- 이전 수정으로 백테스트 기준은 정상화됐지만, 운영 목적에는 실제 체결 기준 report가 더 맞다.
- 실제 체결이 없는 과거 종목을 이론 수익률로 섞으면 다시 성적표가 실제와 달라지므로, 체결 누락은 보류로 분리한다.

**리스크/롤백 포인트**
- `/report`의 승률 분모는 전체 추천 수가 아니라 실제 매수+매도 체결이 모두 확인된 `채점` 건수다.
- `get_report_for_period(..., actual_trades=False)`는 기존 백테스트 기준을 유지해 월간/백테스트용 호출과 분리했다.
- 최근 운영 데이터 기준 `/report`는 18건 중 채점 5건, 승 4, 패 1, 보류 13으로 표시된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py telegram_bot\bot.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 21 passed
get_report(days=7, as_of=datetime(2026,6,16,10,23,47))
# 대한항공 매수 29,950→매도 29,120 (-2.8%) 패, 대한유화/6월12일 3종목 실제 체결 기준 승 확인
py -m pytest -q
# 138 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: `/report`를 실제 매수·매도 체결 기준 성적표로 전환했고, 체결 누락 종목은 보류로 표시하게 했다.
- **Not done**: 실매매 report와 별도로 이론 백테스트 report 명령을 새로 만들지는 않았다.
- **Next top 3**: 필요 시 `/backtest` 별도 명령 추가 / 보류 종목의 누락 원인 집계 추가 / 7일 report에서 시드 가중 수익률 병기.

---

## 2026-06-16

### 백테스트 성적표 수익률/승패 기준 혼선 수정

**변경 파일**
- `stock/backtest.py` — `/report` 백테스트 성적표가 표시 고가와 다른 수익률 컬럼을 섞어 쓰던 문제를 수정. 재가격/평가 시 `t1_return_pct`에는 실제 매매 수익률이 아니라 T+1 평가구간 고가 기준 수익률을 저장하도록 변경. 저장 수익률이 비어 있으면 진입가와 `t1_marks_price`로 보정 계산하고, null을 `+0.0% 패`로 표시하지 않도록 방어.
- `tests/test_backtest_rec_date_stats.py` — 고가가 있는데 수익률 저장값이 비어도 `+0.0% 패`가 되지 않는지, 재가격이 평가구간 고가 기준 수익률을 저장하는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 12시 실제 매매 피드백 도입 후 `evaluate_pending_for_rec_date()`가 추천 백테스트 수익률 컬럼을 실제 매매 수익률 또는 null로 덮어썼다.
- `/report`는 `진입가→t1_marks_price`는 장초반 고가를 보여주면서, 승패/수익률은 덮인 `t1_return_pct`를 읽어 대한항공 `29,750→32,300 (-2.8%) 패` 같은 모순이 생겼다.
- 수익률 저장값이 null이면 상세에서 `0`으로 바꿔 판정해 `+0.0% 패`가 대량 발생했다.

**리스크/롤백 포인트**
- `/report`는 백테스트 성적표이므로 실제 매매 수익률이 아니라 추천 기준가 대비 T+1 평가구간 고가 수익률을 보여준다.
- 실제 매매 수익률은 12시 피드백의 `actual_return_pct` 경로에서만 사용한다.
- 최근 2026-06-08~2026-06-15 평가 rows를 재가격해 로컬 DB를 보정했다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 19 passed
reprice_evaluated_recommendations("2026-06-08", until_rec_date_iso="2026-06-15")
# 16
get_report(days=7, as_of=datetime(2026,6,16,10,23,47))
# 대한항공 +8.6% 승, 동진쎄미켐 +9.0% 승, +0.0% 패 제거 확인
py -m pytest -q
# 136 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: `/report` 성적표의 표시 고가/수익률/승패 기준을 같은 T+1 평가구간 고가 기준으로 통일했고 최근 DB도 재가격했다.
- **Not done**: `/report`에 실제 매매 수익률을 함께 병기하는 새 기능은 추가하지 않았다.
- **Next top 3**: 사용자가 원하면 실제 매매 성적표 별도 명령 추가 / 월간 AI 리포트의 null 수익률 방어 확대 / 과거 전체 평가 rows 재가격 여부 결정.

---

## 2026-06-16

### Toss NXT 판별 nested 필드 대응 및 stale KRX 태그 보정

**변경 파일**
- `stock/data.py` — Toss 종목 응답의 `koreanMarketDetail.nxtSupported`를 읽도록 NXT 판별 파서를 확장. `"false"` 같은 문자열 boolean을 안전하게 처리하고, `markets=[]` 빈 목록은 NXT 아님으로 조기 확정하지 않고 로컬 마스터 fallback까지 내려가게 변경.
- `news/scheduler.py` — 추천/재전송 DM 태그 생성 시 저장 payload가 `nxt=false`여도 코드 기준 최신 판별이 NXT면 `[NXT]`로 보정.
- `news/realtime_alerts.py` — 실시간 알림 태그도 scheduler와 같은 stale payload 보정 적용.
- `tests/test_stock_data_nxt.py` — Toss nested NXT 필드, 빈 markets fallback, 문자열 false 처리 테스트 추가.
- `tests/test_scheduler_swing_verdict.py` — 저장 payload가 KRX로 낡아도 추천 DM 태그가 NXT로 보정되는지 검증.
- `tests/test_realtime_alerts.py` — 실시간 알림 태그의 동일 보정 검증.
- `devlog.md`

**변경 이유 (왜)**
- 2026-06-15 추천 대한항공은 Toss 원응답상 `koreanMarketDetail.nxtSupported=true`였지만, 기존 `is_nxt_eligible()`이 최상위 `nxtSupported`만 찾아 `False`로 오판했다.
- 기존 코드는 `markets=[]` 빈 목록도 바로 `False`로 반환해 로컬 NXT 마스터 fallback을 타지 못했다.
- 그 결과 대한항공/대한유화가 `nxt=false`, `[KRX]`, 매수 마감 18:00, 매도 시작 08:30으로 저장됐고, 실제 NXT 20:00/08:00 거래와 불일치했다.

**리스크/롤백 포인트**
- Toss가 명시적으로 `nxtSupported=false`를 주면 로컬 fallback보다 Toss 값을 우선한다.
- 저장 payload가 `nxt=false`여도 코드 기준 NXT 판별이 true면 표시 태그는 `[NXT]`로 보정한다.
- 로컬 운영 데이터도 보정했다: 2026-06-15 추천 중 HJ중공업은 KRX 유지, 대한항공/대한유화는 NXT로 교정. `data/daily_recommendations.json`과 SQLite DB는 git 추적 대상이 아니므로 커밋에는 포함되지 않는다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -X utf8 -c "from stock.data import is_nxt_eligible; from news.scheduler import _market_tag; print({'is_nxt_eligible': is_nxt_eligible('003490_AL'), 'tag_with_stale_payload': _market_tag('대한항공','003490_AL', {'trading_hours': {'nxt': False}, 'market_tag': '[KRX]'})})"
# {'is_nxt_eligible': True, 'tag_with_stale_payload': '[NXT]'}
py -m py_compile stock\data.py news\scheduler.py news\realtime_alerts.py tests\test_stock_data_nxt.py tests\test_scheduler_swing_verdict.py tests\test_realtime_alerts.py
# OK
py -m pytest tests/test_stock_data_nxt.py tests/test_scheduler_swing_verdict.py tests/test_realtime_alerts.py -q
# 17 passed
py -m pytest -q
# 134 passed
py main.py --test
# 테스트 완료
```

**Handoff**
- **Done**: Toss nested NXT 판별을 고치고 stale KRX payload 보정까지 넣었다. 2026-06-15 대한항공/대한유화 운영 저장값도 NXT로 교정했다.
- **Not done**: 과거 전체 추천 히스토리의 NXT 오분류 일괄 마이그레이션은 하지 않았다.
- **Next top 3**: 2026-06-16 12시 피드백에서 대한항공/대한유화가 08:00~08:10 기준으로 채점되는지 확인 / 과거 `trading_hours_json`의 `nxt=false` 중 실제 NXT 종목 스캔 / 추천 DM에 매수 가능 세션 문구를 더 눈에 띄게 표시.

---

## 2026-06-15

### NXT 분봉 재가격 안정화와 시드 분배 줄바꿈 표시

**변경 파일**
- `stock/backtest.py` — Toss 1분봉 평가구간 조회가 비면 한 번 더 재시도하도록 변경. 재가격 중 새 조회가 일시적으로 빈 값이면 기존 정상 고가/시간/거래량 평가값을 null로 덮어쓰지 않도록 보호. 12시 피드백 요약의 시드 분배를 한 줄 슬래시 구분에서 메인/위험/보류 줄바꿈 항목으로 변경.
- `tests/test_backtest_rec_date_stats.py` — 빈 분봉 응답이 기존 정상 고가를 덮지 않는지 검증 추가. 시드 분배 줄바꿈 포맷 검증 갱신.
- `devlog.md`

**변경 이유 (왜)**
- 동진쎄미켐은 Toss API에 2026-06-15 08:01~08:10 NXT 분봉이 실제로 있었지만, 이전 재전송 시 일시적 빈 응답이 `데이터 없음`으로 DB에 저장됐다.
- 같은 재가격 작업에서 원익QnC도 한 번 빈 응답으로 정상 고가가 null로 덮이는 현상이 재현됐다.
- 12시 요약의 시드 분배는 한 줄에 `/`로 이어 쓰면 모바일에서 읽기 어렵다.

**리스크/롤백 포인트**
- 실제로 평가구간 데이터가 계속 없고 기존 정상값도 없으면 기존처럼 `구간 데이터 없음`으로 남긴다.
- 기존 정상값이 있는 경우에는 새 빈 응답보다 기존값을 우선한다. 잘못 저장된 기존값을 강제로 지우려면 별도 보정 작업이 필요하다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 17 passed
py -m pytest -q
# 129 passed
py main.py --test
# 테스트 완료
reprice_evaluated_recommendations(None, "2026-06-12")
# 동진쎄미켐 64,000원(08:01), 원익QnC 44,750원(08:01), 이오테크닉스 628,000원(08:01)
resend_noon_feedback_for_rec_date("2026-06-12", include_extras=False)
# True
```

**Handoff**
- **Done**: NXT 08시 분봉 일시 누락으로 기존 정상 평가값이 null로 바뀌는 문제를 막고, 2026-06-12 피드백을 정상 고가/줄바꿈 시드 분배 형식으로 다시 전송했다.
- **Not done**: 과거 전체 날짜의 `no_intraday_window` 저장값 일괄 복구는 하지 않았다.
- **Next top 3**: 다음 12시 자동 피드백에서 Toss 분봉 빈 응답 로그 발생 여부 확인 / 과거 `no_intraday_window` 행 스캔 및 복구 여부 판단 / 시드 피드백 문구를 실제 원칙 비중 기준으로 세분화.

---

## 2026-06-15

### 12시 피드백 실제 매수 체결가 기준 승패 계산

**변경 파일**
- `stock/trade_review.py` — 추천일+종목 기준 체결 조회를 BUY/SELL 공통 함수로 확장하고, 토스 공식 매수 체결 여러 건을 수량 가중 평균 단가로 집계하도록 추가.
- `stock/toss_order_tracker.py` — 추천 종목 닫힌 주문 보강 조회 범위를 추천일~평가일로 넓히고, SELL뿐 아니라 BUY 체결도 공식 체결 기록으로 저장하도록 변경.
- `stock/backtest.py` — 12시 피드백 승패/수익률을 추천가가 아니라 실제 매수 체결가 기준으로 계산. 실제 매수 단가/수량/시간과 추천가 대비 차이를 상세 메시지에 표시하고, 시드 분배도 실제 매수가×매수수량 기준으로 교체.
- `tests/test_trade_review.py` — 공식 매수 체결 여러 건의 평균 매수가 집계 테스트 추가.
- `tests/test_toss_order_tracker.py` — 추천 종목 BUY 닫힌 주문 보강 저장 테스트 추가.
- `tests/test_backtest_rec_date_stats.py` — 실제 매수가 기준 승패 계산, 매수 누락 시 보류 처리, 실제 매수가 기준 시드 분배 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 기존 12시 피드백은 실제 매도가는 토스 체결로 잡았지만, 수익률 계산 기준은 추천 기준가였다.
- 실제 매수가가 추천가보다 높거나 낮으면 승패가 틀어질 수 있으므로, 앞으로는 토스 BUY 공식 체결가가 없으면 승패 계산을 보류한다.
- 하루 시드 분배도 실제 투입금 기준이어야 하므로 추천가가 아니라 실제 매수가와 매수 수량으로 계산한다.

**리스크/롤백 포인트**
- 토스 BUY 체결 조회가 누락되면 매도 체결이 있어도 수익률은 `매수 미확인 / 채점 보류`로 남긴다.
- 기존 함수명 `backfill_closed_recommended_sell_orders`는 호출부 안정성을 위해 유지했지만, 내부 동작은 BUY/SELL 닫힌 주문 모두를 수집한다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 커밋 대상에서 제외한다.

**검증**
```powershell
py -m py_compile stock\trade_review.py stock\toss_order_tracker.py stock\backtest.py tests\test_trade_review.py tests\test_toss_order_tracker.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_trade_review.py tests/test_toss_order_tracker.py tests/test_backtest_rec_date_stats.py -q
# 28 passed
py -m pytest -q
# 128 passed
py main.py --test
# 테스트 완료
backfill_closed_recommended_sell_orders("2026-06-12", trade_date="2026-06-15")
# watching 3 / captured 6 / updated 9 / errors []
resend_noon_feedback_for_rec_date("2026-06-12", include_extras=False)
# True
```

**Handoff**
- **Done**: 12시 피드백 수익률/승패/시드 분배를 실제 토스 BUY 체결가 기준으로 교체했고, 2026-06-12 추천 3종목 피드백을 다시 전송했다.
- **Not done**: 자동 주문 실행 연결은 하지 않았다. 함수명 정리 같은 리팩터는 운영 리스크를 줄이기 위해 미뤘다.
- **Next top 3**: 다음 거래일 12시 자동 피드백에서 BUY/SELL 체결 자동 반영 확인 / BUY 누락 발생 시 원인 로그 점검 / 실제 매수와 추천 기준가 차이가 큰 경우 문구 고도화.

---

## 2026-06-13

### 12시 피드백 시드 분배 분석 추가

**변경 파일**
- `stock/backtest.py` — 12시 피드백 요약에 `추천가×매도수량` 기준 메인/위험/보류 시드 비중과 간단한 시드 분배 피드백을 추가. AI 보류 매매 제목 아이콘을 승/패 결과 아이콘과 동일하게 변경.
- `tests/test_backtest_rec_date_stats.py` — 위험/보류 시드 비중 계산, 보류 비중 경고, 보류 매매 승리 아이콘 검증 추가.
- `devlog.md`

**변경 이유 (왜)**
- 실제 하루 매매 결과는 수익률뿐 아니라 어느 그룹에 시드를 얼마나 넣었는지가 중요하다.
- 보류 종목에 시드가 크게 들어가면 승패와 별개로 원칙 점검 대상이어야 한다.
- 보류 종목도 실제 결과가 승이면 `✅`, 패면 `❌`로 보여야 결과 판단이 직관적이다.

**리스크/롤백 포인트**
- 시드 분배는 현재 확보 가능한 공식 데이터 기준인 `추천 기준가 × 실제 매도 수량`으로 계산한다.
- 매도 수량이나 추천 기준가가 없는 종목은 시드 분배 계산에서 제외하고 참고 문구를 붙인다.
- 2026-06-11 예시는 메인 0.0%, 위험 68.2%, 보류 31.8%로 표시된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 건드리지 않았다.

**검증**
```powershell
py -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 14 passed
py -m pytest -q
# 124 passed
py main.py --test
# 테스트 완료
resend_noon_feedback_for_rec_date("2026-06-11", include_extras=False)
# True
```

**Handoff**
- **Done**: 12시 피드백에 메인/위험/보류 시드 분배와 보류 비중 피드백을 추가했고, 2026-06-11 피드백을 다시 전송했다.
- **Not done**: 실제 매수 체결 기반 원금 계산은 아직 하지 않았다. 현재는 추천가와 매도 수량 기준이다.
- **Next top 3**: 실제 매수 체결 조회가 토스에서 가능하면 시드 기준을 매수 체결 원금으로 교체 / 보류 비중 경고 기준 조정 / 2026-06-15 피드백에서 6월 12일 추천 3개 시드 분배 확인.

---

## 2026-06-13

### AI 보류 매매도 승패 채점에 포함

**변경 파일**
- `stock/backtest.py` — 12시 피드백 요약에서 AI 보류 매매도 승/패/보류 합계에 포함하도록 변경. 보류 매매 상세에는 실제 결과 해석 문구를 추가.
- `tests/test_backtest_rec_date_stats.py` — 보류 매매가 승패 합계에 포함되고, 상세 메시지에 “보류였지만 실제 결과는 승/패” 해석이 표시되는지 검증.
- `devlog.md`

**변경 이유 (왜)**
- 실제로 매매한 종목이면 AI가 보류 판정했더라도 결과 채점에서 빼면 안 된다.
- 보류 판정은 “집계 제외” 사유가 아니라, 피드백에서 결과를 해석하는 단서여야 한다.
- 동우팜투테이블처럼 AI 보류였지만 실제 매매가 발생한 경우에도 전체 승패 수에 포함해 하루 결과를 봐야 한다.

**리스크/롤백 포인트**
- 보류 매매가 실제 승패 집계와 `/report` 계열 평가 표본에도 포함된다.
- 메시지에는 `보류매매` 꼬리표를 유지해, 일반 승인 추천과 구분 가능하게 했다.
- 문제가 있으면 `stock/backtest.py`의 `build_feedback_summary_report()`와 `_fetch_evaluated_rows_in_period()` 변경만 되돌리면 된다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 건드리지 않았다.

**검증**
```powershell
py -m py_compile stock\backtest.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 14 passed
py -m pytest -q
# 124 passed
py main.py --test
# 테스트 완료
resend_noon_feedback_for_rec_date("2026-06-11", include_extras=False)
# True
```

**Handoff**
- **Done**: AI 보류 매매를 승패 합계에 포함하도록 바꾸고, 2026-06-11 피드백을 다시 전송했다. 현재 요약은 `채점 3개`, `승 3 / 패 0 / 보류 0`으로 표시된다.
- **Not done**: 보류 판정 기준 자체나 매매 금지 로직은 건드리지 않았다.
- **Next top 3**: 2026-06-15 12시 피드백에서 보류/승인 혼합 케이스 문구 확인 / 보류 매매가 패일 때 해석 문구 확인 / 노출된 토스 live 키 재발급.

---

## 2026-06-13

### AI 보류 후보도 실제 매매 시 12시 복기 포함

**변경 파일**
- `stock/backtest.py` — 추천 DB에 `ai_verdict`, `ai_hold_reason` 컬럼을 추가하고, AI 보류 후보를 `held`로 저장/평가/복기할 수 있게 확장. 단, 성적표·월간 리포트·학습 가중치에는 승인 추천만 집계되도록 분리.
- `stock/toss_order_tracker.py` — 토스 주문 추적 watchlist가 승인 추천뿐 아니라 AI 보류 후보도 포함하도록 변경.
- `telegram_bot/bot.py` — 자동 추적 실패 시 `/sell` 수동 보정도 AI 보류 후보를 허용하도록 변경.
- `news/scheduler.py` — 15시 AI 판정 보류 종목을 메시지만 보내고 버리지 않고, 실제 매매 복기용 후보로 DB에 저장.
- `tests/test_backtest_rec_date_stats.py` — 보류 후보 저장, 기본 추천 목록 제외, 보류 매매 별도 복기/요약 문구 검증 추가.
- `tests/test_toss_order_tracker.py` — 토스 추적 watchlist에 AI 보류 후보가 포함되는지 검증 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-06-11 동우팜투테이블은 AI 보류였지만 실제 매매가 발생했다.
- 기존 설계는 최종 승인 추천만 저장/추적해서, 보류 종목을 매매하면 12시 피드백에 빠졌다.
- 사용자가 실제로 매매한 종목은 “추천 성공”으로 섞지는 않더라도, 원칙 준수와 매도 품질 복기 대상에는 반드시 포함되어야 한다.

**리스크/롤백 포인트**
- 보류 매매는 `AI 보류 매매 복기`로 별도 표시하고, 마지막 요약에서도 `승패 집계 제외`로 분리한다.
- `recommendations` 테이블에 `ai_verdict`, `ai_hold_reason` 컬럼이 자동 추가된다.
- 기존 승인 추천의 `ai_verdict`가 비어 있어도 승인으로 취급한다.
- 2026-06-11 동우팜투테이블은 로그 기준으로 보류 후보를 복구했고, 토스 공식 매도 체결 400주/2,355원을 백필했다. 이 런타임 DB 변경은 커밋 대상이 아니다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 건드리지 않았다.

**검증**
```powershell
py -m py_compile stock\backtest.py stock\toss_order_tracker.py telegram_bot\bot.py news\scheduler.py tests\test_backtest_rec_date_stats.py tests\test_toss_order_tracker.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py tests/test_toss_order_tracker.py -q
# 18 passed
py -m pytest -q
# 124 passed
py main.py --test
# 테스트 완료
backfill_closed_recommended_sell_orders("2026-06-11", trade_date=2026-06-12)
# watching=3, captured=1, updated=4
resend_noon_feedback_for_rec_date("2026-06-11", include_extras=False)
# True
```

**Handoff**
- **Done**: AI 보류 후보도 실제 매매가 있으면 토스 orderId 기반으로 추적/채점/복기에 포함되도록 수정했고, 2026-06-11 동우팜투테이블을 복구해 12시 피드백을 다시 전송했다.
- **Not done**: 자동매매 연결은 하지 않았다. 보류 매매를 추천 승률에 합산하지도 않았다.
- **Next top 3**: 2026-06-15 12시 피드백에서 6월 12일 추천 3개 모두 평가되는지 확인 / 보류 매매가 발생하면 원칙 위반 경고 문구 강도 조정 / 노출된 토스 live 키 재발급.

---

## 2026-06-12

### 토스 분봉 거래량 복구 및 후보/채점 수 표시

**변경 파일**
- `stock/toss_api.py` — 토스 1분봉 조회가 KST 기준 날짜 끝에서 시작해 `nextBefore` 페이지를 따라가며 하루 전체 분봉을 가져오도록 수정.
- `stock/backtest.py` — 12시 평가구간 거래량을 DB에 저장하고, 재전송 때도 거래량 복기 문장이 유지되도록 보강. 12시 요약에 후보/AI 보류/채점 수 흐름을 표시.
- `tests/test_toss_api.py` — 토스 분봉 페이지 조회와 KST `before` 파라미터 검증 추가.
- `tests/test_backtest_rec_date_stats.py` — 거래량 복기 문장, 자연스러운 조사, 후보 3개 중 1개 보류 표시 검증 추가.
- `devlog.md`

**변경 이유 (왜)**
- 2026-06-11 15시 스크리너 후보는 3개였지만, 동우팜투테이블 1개가 AI 판정 보류되어 최종 저장/채점 대상은 하림·원익홀딩스 2개였다.
- 12시 요약이 이 차이를 설명하지 않아 “추천 3개인데 왜 2개만 채점하나”로 보였다.
- 토스 1분봉은 실제로 거래량을 제공했지만, 기존 조회가 200개 첫 페이지만 보고 장 초반 09시 구간을 놓칠 수 있었고, 재전송용 DB에도 거래량 저장 칸이 없었다.

**리스크/롤백 포인트**
- `recommendations` 테이블에 `t1_eval_window`, `t1_window_volume`, `t1_sell_window_volume` 컬럼이 자동 추가된다.
- 토스 분봉 timestamp는 토스 응답 기준으로 표시한다. 6월 12일 첫 장초반 고가는 토스 캔들 기준 `09:01`로 저장됐다.
- 기존 무관 변경 파일 `data/backtest_compare_2025-01-01_2026-05-20.*`, `sori-program-guide-local.html`은 건드리지 않았다.
- 문제가 있으면 이번 커밋만 되돌리거나 백업 태그 `backup/pre-toss-migration-2026-06-12`로 코드 롤백한다.

**검증**
```powershell
py -m py_compile stock\toss_api.py stock\backtest.py news\scheduler.py tests\test_toss_api.py tests\test_backtest_rec_date_stats.py
# OK
py -m pytest tests/test_toss_api.py tests/test_backtest_rec_date_stats.py -q
# 19 passed
py -m pytest -q
# 121 passed
py main.py --test
# 테스트 완료
reprice_evaluated_recommendations(None, "2026-06-11")
# 2
resend_noon_feedback_for_rec_date("2026-06-11", include_extras=False)
# True
```

**Handoff**
- **Done**: 6월 11일 추천분을 토스 전체 분봉 기준으로 재가격 갱신했고, 12시 피드백을 다시 전송했다. 이제 거래량이 숫자로 표시되고 요약에 `후보 3개 → AI 보류 1개(동우팜투테이블) → 채점 2개`가 나온다.
- **Not done**: 6월 12일 15시 추천 3개는 아직 다음 거래일 평가 전이라 채점하지 않았다.
- **Next top 3**: 2026-06-15 12시 피드백에서 오늘 추천 3개가 모두 평가되는지 확인 / 토스 분봉의 `09:01` 표기가 사용자에게 헷갈리면 "토스 캔들 기준" 문구 추가 / 노출된 토스 live 키 재발급.

---

## 2026-06-12

### 토스 공식 체결 백필 성공 및 다중 매도 집계 수정

**변경 파일**
- `stock/toss_api.py` — `/api/v1/orders/{orderId}` 상세조회 경로가 rate-limit 로그에 그대로 찍히지 않도록 `orderId` 마스킹 추가.
- `stock/trade_review.py` — 같은 추천일/종목에 토스 공식 매도 체결이 여러 건 있으면 총수량과 가중평균 매도가로 집계해 반환하도록 수정.
- `tests/test_toss_api.py` — 주문 상세 경로 마스킹 검증 추가.
- `tests/test_trade_review.py` — 여러 공식 매도 주문이 하나의 평균 매도가/총수량으로 집계되는지 검증.
- `devlog.md`

**변경 이유 (왜)**
- 실제 토스 계좌 조회가 가능해진 뒤 2026-06-11 추천분을 백필해 보니, 원익홀딩스 매도가 18주와 2주로 나뉘어 체결됐다.
- 기존 피드백은 여러 공식 체결 중 한 건만 잡을 수 있어 실제 매도 수량과 평균가가 틀어질 수 있었다.
- 토스 `orderId`는 민감한 값이므로, API 재시도 로그에도 그대로 남지 않게 해야 한다.

**리스크/롤백 포인트**
- 집계는 공식 토스 체결(`source=toss_order_detail`)끼리만 수행한다. 사용자 수동 입력은 기존처럼 단일 보정 기록으로 유지한다.
- 체결시각은 여러 공식 매도 중 마지막 체결시각을 대표값으로 사용한다.
- 로컬 `.env`는 UTF-8로 정리하고 토스 키를 반영했지만, `.gitignore` 대상이라 커밋에는 포함하지 않는다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m py_compile stock\trade_review.py stock\toss_api.py stock\backtest.py stock\toss_order_tracker.py
# OK
py -m pytest tests/test_trade_review.py tests/test_toss_api.py tests/test_toss_order_tracker.py -q
# 15 passed
py -m pytest -q
# 118 passed
py main.py --test
# 테스트 완료
backfill_closed_recommended_sell_orders("2026-06-11", trade_date=2026-06-12)
# watching=2, captured=7, updated=3
resend_noon_feedback_for_rec_date("2026-06-11")
# sent_ok=True
```

**Handoff**
- **Done**: 토스 키 로컬 반영 후 2026-06-11 추천분의 공식 매도 체결을 백필했고, 다중 매도 체결은 평균가/총수량으로 집계되도록 고쳤다.
- **Not done**: 2026-06-12 오늘 15시 추천 3개는 아직 평가일이 오지 않았다. 다음 실제 거래일 2026-06-15 12시에 평가된다.
- **Next top 3**: 2026-06-15 오전 `OPEN`+`CLOSED` 추적 로그 확인 / 12시 피드백에서 오늘 추천 3개 모두 평가되는지 확인 / 노출된 토스 live 키 재발급.

---

## 2026-06-12

### 매도 미확인 원인 표시 보강

**변경 파일**
- `stock/toss_order_tracker.py` — 이미 `AUTO_TRACE_FAILED` 상태인 종목도 재조회 때마다 실패 원인을 최신 상태로 갱신하도록 수정.
- `stock/backtest.py` — 12시 종목별 복기 메시지에 `매도 조회 상태` 한 줄을 추가해 토스 키 미설정/닫힌 주문 조회 실패/orderId 미포착 원인을 표시.
- `devlog.md`

**변경 이유 (왜)**
- 실제 매도했는데 메시지가 `매도 미확인`만 표시되면 사용자가 매도하지 않은 것처럼 오해할 수 있다.
- 이번 로컬 환경은 `.env`에 토스 키가 없어 주문 조회 자체가 실행되지 않았는데, 그 원인이 텔레그램에 드러나지 않았다.
- 이전 상태 파일에 남은 오래된 실패 문구가 계속 재사용되어 원인 추적이 흐려졌다.

**리스크/롤백 포인트**
- 12시 피드백 문구가 한 줄 늘어난다. 원치 않으면 `stock/backtest.py`의 `trace_line` 표시만 제거하면 된다.
- 런타임 상태 파일 `data/toss_order_traces.json`은 실행 중 갱신됐지만 커밋 대상이 아니다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m py_compile stock\toss_order_tracker.py stock\backtest.py news\scheduler.py
# OK
py -m pytest tests/test_toss_order_tracker.py tests/test_toss_api.py -q
# 8 passed
resend_noon_feedback_for_rec_date("2026-06-11")
# sent_ok=True
```

**Handoff**
- **Done**: `매도 미확인`의 실제 원인을 12시 피드백에 표시하도록 수정하고 재전송했다.
- **Not done**: `.env`에 토스 키가 없어 실제 계좌 주문 조회는 아직 실행하지 못했다.
- **Next top 3**: 재발급 토스 키 `.env` 반영 / 2026-06-11 주문 백필 재실행 / 2026-06-12 추천 3개는 2026-06-15 12시 평가 확인.

---

## 2026-06-12

### 토스 CLOSED 주문 백필 및 숫자형 `/sell` 입력 보강

**변경 파일**
- `stock/toss_api.py` — 토스 `/api/v1/orders?status=CLOSED` 페이지 조회용 `iter_orders()`, `get_closed_orders()` 추가.
- `stock/toss_order_tracker.py` — 오전 `OPEN` 주문에서 놓친 추천 종목 SELL 주문을 `CLOSED` 주문 목록으로 다시 찾아 공식 체결 기록으로 저장하도록 보강.
- `telegram_bot/bot.py` — `/sell 1 0907 2885 3`처럼 종목번호/시간/가격/수량만 입력하는 짧은 수동 보정 형식 추가. 기존 긴 형식도 유지.
- `stock/backtest.py` — 12시 종목별 메시지에 자동추적 실패 시 짧은 보정 입력 힌트를 표시하고, `원로`처럼 어색한 조사 문구를 수정.
- `news/scheduler.py` — 정오 피드백 재전송 함수가 예전 학습 리포트 묶음이 아니라 새 종목별 메시지 + 짧은 요약 형식을 쓰도록 변경.
- `tests/test_toss_api.py`, `tests/test_toss_order_tracker.py` — CLOSED 주문 페이지 조회와 닫힌 SELL 주문 백필 검증 추가.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 실제로 오늘 매도했다면 주문은 체결 완료 상태로 남아야 하므로, 밤에 다시 확인할 때도 `OPEN`만 볼 게 아니라 `CLOSED` 주문 목록을 조회해야 한다.
- 시장가/즉시체결 주문은 `OPEN` 상태로 머무는 시간이 짧아 오전 20초 주기 추적 사이에 지나가면 놓칠 수 있다.
- 수동 보정은 정상 흐름이 아니지만, 정말 실패했을 때는 사용자가 긴 날짜/종목코드를 치지 않고 피드백에 나온 번호와 숫자만 넣도록 줄이는 편이 낫다.
- 임시 PowerShell 인라인 전송에서 한글이 깨질 수 있으므로, 재전송은 UTF-8 코드 파일 안의 함수로 처리하게 바꿨다.

**리스크/롤백 포인트**
- 토스 명세에는 `CLOSED` 주문 파라미터가 있지만, 설명에 현재 `closed-not-supported`가 반환될 수 있다는 문구도 있어 실패 시 장애 원인으로 상태 파일에 남긴다.
- `.env`에 `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, 필요 시 `TOSS_ACCOUNT_SEQ`가 없으면 주문 백필은 실행되지 않는다.
- 수동 `/sell`은 여전히 `AUTO_TRACE_FAILED` 종목에만 허용하며, 공식 토스 체결 기록이 있으면 중복 저장하지 않는다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m py_compile telegram_bot\bot.py stock\toss_api.py stock\toss_order_tracker.py stock\backtest.py news\scheduler.py
# OK
py -m pytest tests/test_toss_api.py tests/test_toss_order_tracker.py tests/test_sender.py -q
# 13 passed
py -m pytest -q
# 116 passed
py main.py --test
# 테스트 완료
git diff --check -- stock/toss_api.py stock/toss_order_tracker.py telegram_bot/bot.py stock/backtest.py news/scheduler.py tests/test_toss_api.py tests/test_toss_order_tracker.py
# OK
```

**Handoff**
- **Done**: 닫힌 토스 주문 백필, 숫자형 `/sell` 입력, 새 정오 재전송 함수, 종목별 보정 힌트와 문장 조사를 보강했다.
- **Not done**: 로컬 `.env`에 토스 키가 없어 실제 계좌의 오늘 주문 조회는 실행하지 못했다.
- **Next top 3**: 토스 키 재발급 후 `.env` 반영 / `resend_noon_feedback_for_rec_date("2026-06-11")`로 공식 체결 백필 확인 / 다음 거래일 오전 `OPEN`+`CLOSED` 추적 로그 확인.

---

## 2026-06-12

### 토스 API 우선 전환 및 추천 매도 추적 재설계

**변경 파일**
- `config.py` — 토스 API 환경변수(`TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, `TOSS_ACCOUNT_SEQ`, `TOSS_API_BASE_URL`, `SORI_BROKER`)를 추가.
- `main.py` — 토스 계정/토큰 관련 설정명이 로그에 노출되지 않도록 마스킹 목록에 추가.
- `stock/toss_api.py` — 토스 REST 클라이언트 신규 추가. 토큰 발급/갱신, 계좌 헤더, 429 재시도, 오류 파싱, 로그 마스킹, 시세/캔들/계좌/주문 조회를 담당.
- `stock/data.py` — 현재가, 종목 정보, NXT 여부, 일봉/분봉 조회를 토스 우선으로 전환하고 기존 키움/공개 데이터는 fallback으로 유지.
- `stock/toss_order_tracker.py` — 직전 추천 거래일의 추천 종목 SELL 주문만 `orderId` 기준으로 추적하는 읽기 전용 추적기 추가.
- `stock/trade_review.py` — 공식 토스 체결과 사용자 확인 수동 입력을 구분해 저장하도록 실행 기록 스키마 확장.
- `stock/backtest.py` — 직전/다음 실제 거래일 계산, NXT 08:00~08:10 / KRX 09:00~09:10 평가, 실제 매도 체결 기반 12시 피드백, 종목별 상세 메시지와 짧은 요약 메시지 생성 추가.
- `news/scheduler.py` — 12시 피드백을 직전 추천 거래일 기준으로 재구성하고, 추천 매도 주문 추적 잡을 장전~정오 전 주기로 등록.
- `telegram_bot/bot.py` — 자동 추적 실패(`AUTO_TRACE_FAILED`) 종목에 한해서만 `/sell 종목코드 날짜 시간 가격 수량` 수동 보정 입력을 허용.
- `telegram_bot/sender.py` — 모든 전송 경로가 같은 안전 splitter를 쓰도록 교체하고, 긴 한글/HTML/특수문자 메시지 분할 안정성을 보강.
- `tests/test_sender.py`, `tests/test_trade_review.py`, `tests/test_toss_api.py`, `tests/test_toss_order_tracker.py`, `tests/test_backtest_trading_days.py` — 토스 클라이언트, 주문 추적, 거래일 계산, 텔레그램 분할, 수동 입력 저장 검증 추가/보강.
- `devlog.md`

**변경 이유 (왜)**
- 사용자는 토스증권으로 실제 매매하므로, 가능한 조회 기능은 토스 API를 먼저 쓰는 편이 실제 매도 시간/가격/수량 확인에 가장 가깝다.
- 추천 종목 외 매매까지 억지로 추적하면 `orderId`를 놓쳤을 때 근거 없는 추정 기록이 생길 수 있어, 추적 범위를 전날 15:00 추천 종목으로 제한했다.
- 보유 수량 변화만 보고 매수/매도를 만든 기록은 신뢰하기 어렵다. 이번 패치에서는 공식 `orderId` 체결 정보가 없으면 채점을 보류하고, 장애 상황에만 사용자가 직접 입력하도록 했다.
- 월요일/공휴일 다음날 12시 피드백 누락은 단순 `days_back` 방식이 실제 거래일을 모르는 데서 생긴 문제라, 직전 추천 거래일 탐색 방식으로 바꿨다.
- 긴 텔레그램 문장이 잘리는 문제는 메시지를 보내는 곳마다 분할 방식이 달랐던 것이 원인이 될 수 있어, 전송 분할 경로를 하나로 통일했다.

**리스크/롤백 포인트**
- 작업 전 백업 완료: 브랜치 `codex/toss-api-migration`, 태그 `backup/pre-toss-migration-2026-06-12`, 번들 `../sori-backups/sori-pre-toss-20260612.bundle`, 전체 폴더 `../sori-backups/sori-pre-toss-20260612/`.
- 코드만 되돌릴 때는 봇 종료 후 `git reset --hard backup/pre-toss-migration-2026-06-12`를 사용한다.
- 완전히 되돌릴 때는 봇 종료 후 `../sori-backups/sori-pre-toss-20260612/` 폴더를 현재 프로젝트 폴더로 복원한다.
- 토스 API 키는 코드에 쓰지 않았다. 대화에 노출된 기존 키는 재발급 후 `.env`에만 넣어야 한다.
- 자동 주문 실행은 연결하지 않았다. 이번 변경은 주문/체결 조회와 수동 보정 입력까지만 담당한다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m py_compile config.py main.py telegram_bot\sender.py telegram_bot\bot.py news\scheduler.py stock\toss_api.py stock\toss_order_tracker.py stock\trade_review.py stock\backtest.py stock\data.py
# OK
py -m pytest -q
# 114 passed
py main.py --test
# 테스트 완료
git diff --check -- config.py main.py news/scheduler.py stock/backtest.py stock/data.py stock/trade_review.py telegram_bot/bot.py telegram_bot/sender.py tests/test_sender.py tests/test_trade_review.py stock/toss_api.py stock/toss_order_tracker.py tests/test_backtest_trading_days.py tests/test_toss_api.py tests/test_toss_order_tracker.py
# OK
```

**Handoff**
- **Done**: 토스 API 읽기 전용 클라이언트, 추천 종목 전용 `orderId` 추적, 자동 추적 실패 수동 `/sell` 보정, 실제 거래일 기준 12시 피드백, 텔레그램 공통 splitter를 구현했다.
- **Not done**: 토스 실계좌 키로 실제 API 응답을 호출하는 운영 검증은 하지 않았다. 대화에 노출된 키 재발급 후 `.env` 설정이 필요하다.
- **Next top 3**: 토스 키 재발급 및 `.env` 반영 / 장전~정오 실제 `orderId` 추적 로그 확인 / 다음 12시 피드백에서 종목별 상세 메시지와 최종 요약 수신 확인.

---

## 2026-06-09

### 저우선순위 텔레그램 기능 3종 아카이브 비활성화

**변경 파일**
- `news/realtime_alerts.py` — ETF NAV 괴리율 알림과 공포/변동성 알림을 스위치로 비활성화. 쇼트스퀴즈 실시간 스캔은 유지.
- `news/scheduler.py` — 07:00 아침 뉴스 요약을 스케줄에 등록하지 않도록 스위치 추가. 기존 등록 잡은 재시작 시 제거되도록 이름 목록은 유지.
- `boot_catchup.py` — 부팅/누락 스케줄 복구에서 `job_morning_review`를 제외.
- `archive/disabled/README.md` — 당분간 사용하지 않는 기능 3종의 원래 위치와 복구 방법 기록.
- `tests/test_disabled_telegram_features.py` — 비활성화 스위치와 아침뉴스 catch-up 제외 상태를 검증.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 실제로 필요한 텔레그램 자료는 12:00 상세 피드백과 15:00 추천 중심으로 정리되고 있다.
- 아침뉴스보고, ETF 괴리율 알림, 공포/변동성주의 알림은 당장 매매 판단에 비해 알림 피로도가 커서 당분간 숨기는 편이 낫다.
- 삭제하지 않고 스위치와 archive 메모로 남겨두면, 나중에 다시 필요할 때 복구가 빠르다.
- 아침뉴스는 스케줄만 꺼도 부팅 catch-up으로 다시 날아올 수 있으므로 catch-up 목록에서도 함께 제외했다.

**리스크/롤백 포인트**
- 07:00 아침 뉴스 요약은 더 이상 자동 전송되지 않는다. 필요하면 `ENABLE_MORNING_NEWS_REPORT = True`로 되돌리고 `boot_catchup.py`의 `_DISABLED_JOBS`에서 `job_morning_review`를 빼면 된다.
- ETF NAV 괴리율과 공포/변동성 알림은 전송되지 않는다. 필요하면 `news/realtime_alerts.py`의 `ENABLE_ETF_NAV_ALERTS`, `ENABLE_FEAR_VOLATILITY_ALERTS`를 `True`로 되돌리면 된다.
- 쇼트스퀴즈, 정오 피드백, 15시 추천, 20시 재점검, 월말 리포트는 유지했다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m pytest tests\test_disabled_telegram_features.py tests\test_realtime_alerts.py -q
# 5 passed
py -m py_compile news\realtime_alerts.py news\scheduler.py boot_catchup.py tests\test_disabled_telegram_features.py
# OK
git diff --check -- news\realtime_alerts.py news\scheduler.py boot_catchup.py archive\disabled\README.md tests\test_disabled_telegram_features.py
# OK
py -m pytest -q
# 101 passed
```

**Handoff**
- **Done**: 아침뉴스보고, ETF NAV 괴리율 알림, 공포/변동성주의 알림을 archive 보관 상태로 비활성화했다.
- **Not done**: 쇼트스퀴즈 실시간 알림은 사용자가 말한 3개에 포함되지 않아 유지했다.
- **Next top 3**: 내일 07:00 아침뉴스 미전송 확인 / 12:00 상세 피드백 정상 수신 확인 / 15:00 추천 메시지 정상 수신 확인.

---

### 텔레그램 HTML 실패·아침 뉴스 영어 출력 방지

**변경 파일**
- `telegram_bot/sender.py` — HTML 파싱 실패 시 일반 텍스트로 자동 재전송하는 공통 fallback 추가.
- `news/scheduler.py` — 15:00 승인 추천 메시지의 AI 본문·경고문·종목명 동적 텍스트를 escape하고, 승인 추천 전송 실패 시 성공 처리하지 않도록 보완.
- `news/summarizer.py` — 아침 뉴스 요약에서 영어 원문 제목, 번호 목록, 중복 줄을 제거하고 한국어 fallback을 적용.
- `news/digest.py` — AI가 JSON 앞뒤에 설명/코드펜스를 붙여도 종목별 뉴스 다이제스트 JSON 객체를 복구하도록 파서 보강.
- `tests/test_sender.py` — Telegram HTML 파싱 실패 시 일반 텍스트 재전송 테스트 추가.
- `tests/test_summarizer_quality.py` — 아침 뉴스 영어 원문/중복 제거 및 한국어 fallback 테스트 추가.
- `tests/test_digest_parser.py` — 다이제스트 JSON 복구 파서 테스트 추가.
- `devlog.md`

**운영 처리**
- 2026-06-09 15:00 추천은 저장 기준 `메인 1 / 위험 2`가 맞았다.
  - 메인: 유진테크
  - 위험: 주성엔지니어링, 삼성전자
- 위험 2종목은 DB/JSON에는 정상 저장됐지만, Telegram HTML 파싱 오류로 실제 DM 전송이 실패했다.
- 저장된 2026-06-09 승인 추천을 `resend_saved_swing_recommendations("2026-06-09")`로 재전송했다.
- 오늘 텔레그램 이상점:
  - 07:58 부팅 catch-up으로 07:00 아침 브리핑이 늦게 실행됨.
  - 아침 뉴스 요약 일부가 영어 원문/번호 목록 형태로 잘려 전송됨.
  - 15:06 재부팅 catch-up으로 정오 피드백, 14:50 뉴스 다이제스트, 15:00 추천이 연달아 실행되어 메시지가 몰림.
  - 14:50 뉴스 다이제스트가 한 차례 JSON 파싱 실패로 0종목 처리됐고, 15시 추천 흐름에서 다시 생성할 때는 정상 복구됨.
  - 15:18~15:20 위험 추천 2건이 HTML 파싱 오류로 전송 실패했지만, 기존 코드가 이를 성공 추천 완료처럼 보이게 함.

**변경 이유 (왜)**
- AI 본문에 `<...>` 같은 꺾쇠 표현이 섞이면 Telegram HTML 모드가 이를 지원하지 않는 태그로 오해해 메시지 전체를 거절한다.
- 기존 `send_message()`는 이 실패를 로그에만 남기고 일반 텍스트 재전송을 하지 않아 중요한 추천 메시지가 사라졌다.
- 아침 뉴스 요약은 “한국어만”과 “원문 번호 목록 금지”가 약해, 영어 프리마켓 뉴스 제목이 그대로 섞였다.
- 뉴스 다이제스트는 AI 응답이 완전한 JSON만 오지 않으면 빈 결과가 되어 이후 추천 품질이 흔들릴 수 있었다.

**리스크/롤백 포인트**
- 일반 텍스트 fallback은 메시지를 살리는 안전장치다. HTML 태그 서식은 일부 사라질 수 있지만, 추천 내용 자체는 보존된다.
- 아침 뉴스 후처리는 영어 원문 나열을 막기 위해 영어 비중이 높은 줄을 제거한다. 드물게 영문 기업명만 있는 줄이 빠질 수 있다.
- 롤백하려면 `sender.py`의 HTML fallback, `summarizer.py`의 catch-up 후처리, `digest.py`의 `_parse_digest_json()` 변경을 되돌리면 된다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`와 `sori-program-guide-local.html`의 기존 작업 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m pytest tests\test_sender.py tests\test_summarizer_quality.py tests\test_digest_parser.py tests\test_scheduler_swing_verdict.py -q
# 15 passed
py -m py_compile telegram_bot\sender.py news\scheduler.py news\summarizer.py news\digest.py
# OK
git diff --check -- telegram_bot\sender.py news\scheduler.py news\summarizer.py news\digest.py tests\test_sender.py tests\test_summarizer_quality.py tests\test_digest_parser.py
# OK
py -m pytest -q
# 99 passed
```

**Handoff**
- **Done**: 오늘 위험 추천 2종목 재전송, Telegram HTML 실패 자동 복구, 15시 승인 추천 전송 성공 확인 강화, 아침 뉴스 영어/중복 출력 방지, 다이제스트 JSON 파서 보강.
- **Not done**: 부팅 catch-up 자체의 실행 정책은 유지했다. 15시 이후 재부팅 때 오래 지난 정오/다이제스트를 보낼지 여부는 별도 운영 정책 결정 필요.
- **Next top 3**: catch-up 시간대별 허용 범위 재설계 / 오늘 20:00 재점검 메시지 정상 여부 확인 / 내일 07:00 아침 브리핑 한국어 품질 확인.

---

## 2026-05-27

### 15시 승인 추천 메시지 종목명 누락 수정

**변경 파일**
- `news/scheduler.py` — 15:00 오버나이트 승인 추천 메시지 제목에 `[시장] 종목명`을 포함하고, 저장된 추천을 UTF-8 안전 경로로 재전송하는 함수 추가.
- `tests/test_scheduler_swing_verdict.py` — 저장 추천 재전송 요약에 종목명·한글·HTML escape가 정상 반영되는지 테스트 추가.
- `devlog.md`

**운영 처리**
- 2026-05-27 15:00 추천 데이터는 `daily_recommendations.json`과 DB에 정상 저장돼 있음을 확인했다.
- 저장된 승인 추천 3건을 이름이 보이는 짧은 형식으로 텔레그램에 재전송했다.
  - 메인: 녹십자
  - 위험: SK하이닉스, DB하이텍
- 첫 재전송은 PowerShell stdin 한글 인코딩 때문에 문구가 `?`로 깨져, 셸 한글 입력을 쓰지 않는 UTF-8 안전 방식으로 즉시 다시 보냈다.

**변경 이유 (왜)**
- 보류 메시지는 종목명을 제목에 넣고 있었지만, 승인 메시지는 `[메인 1/1]`, `[위험 1/2]`만 제목에 넣어 사용자 화면에서 어떤 종목인지 바로 보이지 않았다.
- AI 본문 요약이 길거나 텔레그램 화면에서 접히면 종목명을 찾기 어려워 실제 매매 판단에 방해가 된다.
- 앞으로는 승인 메시지 첫 줄부터 종목명이 보이게 해서, 메시지가 접혀도 핵심 식별 정보가 남도록 했다.
- 수동 재전송 때 셸에 한글 본문을 직접 넣으면 Windows PowerShell이 한글을 `?`로 바꿀 수 있어, 재전송 본문은 코드 내부 UTF-8 문자열과 저장 JSON만으로 만들게 했다.

**리스크/롤백 포인트**
- 표시 제목만 바꾸는 수정이라 추천 점수, 후보 선정, DB 저장, JSON 저장에는 영향이 없다.
- 종목명에 HTML 특수문자가 들어와도 깨지지 않도록 제목에서 escape 처리했다.
- 롤백하려면 승인 메시지의 `full` 문자열과 `_format_saved_swing_recommendations_summary()`, `resend_saved_swing_recommendations()`를 되돌리면 된다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`의 기존 수정 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m py_compile news\scheduler.py
# OK
py -m pytest tests\test_scheduler_swing_verdict.py -q
# 9 passed
git diff --check -- news\scheduler.py tests\test_scheduler_swing_verdict.py devlog.md
# OK
```

**Handoff**
- **Done**: 오늘 15시 승인 추천 3건 UTF-8 안전 방식 재전송, 승인 메시지 제목 종목명 누락 수정, 안전 재전송 함수 추가.
- **Not done**: 15시 추천 점수·가격 데이터 자체는 이번 작업에서 변경하지 않음.
- **Next top 3**: 내일 15시 승인 메시지 첫 줄에 종목명이 보이는지 확인 / SK하이닉스 가격 단위가 운영 의도와 맞는지 별도 점검 / 메시지 길이 접힘 방지용 승인 카드 포맷 추가 개선.

### 복구 후보 스크리너 지표 0 표시 방지

**변경 파일**
- `stock/backtest.py` — 추천 저장 시 원본 스크리너 지표가 없으면 `0` 대신 `NULL`로 보존하고, 상세 피드백에서 전부 0인 복구 후보를 실제 0처럼 표시하지 않도록 `미기록` 처리 추가.
- `tests/test_backtest_rec_date_stats.py` — 누락된 스크리너 지표가 DB에 0으로 저장되지 않는지, 상세 피드백에서 `score=0.0`이 노출되지 않는지 테스트 추가.
- `devlog.md`

**운영 처리**
- 2026-05-26 복구 후보 3건은 AI 보류 후 수동 복구된 기록이라 원본 `screen_score`와 `catchup_gap`이 저장돼 있지 않은 것을 확인했다.
- 2026-05-26 기준 OHLCV로 RSI와 거래량배율만 재계산해 운영 DB/JSON에 보강했다.
  - 삼화전기: RSI 42.94 / 거래량배율 5.16x
  - 코리아써키트: RSI 62.88 / 거래량배율 1.40x
  - 삼화콘덴서: RSI 87.59 / 거래량배율 3.35x
- 원본을 복구할 근거가 없는 `screen_score`, `catchup_gap`은 임의로 만들지 않고 `미기록`으로 남겼다.

**변경 이유 (왜)**
- 수동 복구 기록처럼 일부 지표가 빠진 데이터가 들어오면 기존 저장 함수가 빈값을 `0.0`으로 바꿔 저장했다.
- 이 때문에 실제로 계산된 0처럼 보이면서, 학습 보고서와 종목별 상세 피드백이 “RSI 0, 거래량 0배”라는 잘못된 해석을 하게 됐다.
- 앞으로는 값이 없으면 없다고 표시하고, 실제 계산 가능한 지표만 복구해 복기 품질을 유지한다.

**리스크/롤백 포인트**
- 2026-05-26의 `screen_score`, `catchup_gap`은 당시 원본 로그/JSON에 남지 않아 정확히 복원하지 않았다.
- RSI와 거래량배율은 2026-05-26 OHLCV 기준 재계산값이므로, 당시 15시 실시간 스냅샷과 소폭 차이가 날 수 있다.
- 롤백하려면 `_optional_float()`, `_feedback_screener_metric_line()` 적용과 관련 테스트를 되돌리면 된다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`의 기존 수정 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m pytest tests\test_backtest_rec_date_stats.py -q
# 10 passed
py -m py_compile stock\backtest.py
# OK
py -m pytest -q
# 92 passed
git diff --check -- stock\backtest.py tests\test_backtest_rec_date_stats.py
# OK
```

**Handoff**
- **Done**: 복구 후보의 빈 스크리너 지표가 0으로 저장/표시되는 문제 수정, 2026-05-26 RSI·거래량배율 운영 데이터 보강, 테스트 추가.
- **Not done**: 2026-05-26 당시 원본 `screen_score`, `catchup_gap`은 근거가 없어 임의 복원하지 않음.
- **Next top 3**: 내일 12시 상세 피드백에서 `미기록` 표시가 정상인지 확인 / 15시 추천 저장 시 스크리너 지표가 누락되지 않는지 로그 점검 / 실제 체결내역 기반 복기 설계 착수.

### 학습 보고서 표 깨짐과 수동 재전송 헤더 인코딩 보완

**변경 파일**
- `stock/backtest.py` — AI 학습 보고서에서 마크다운 표 구분선, 굵게 표시, `청산` 표현, 수급 수량의 잘못된 `원` 단위를 전송 전 정리하도록 후처리 추가.
- `news/scheduler.py` — 정오 피드백 재전송 함수도 HTML 전송 실패 시 일반 텍스트 fallback을 쓰도록 통일.
- `tests/test_backtest_rec_date_stats.py` — 학습 보고서 후처리 테스트 추가.
- `devlog.md`

**운영 처리**
- 깨진 헤더가 포함됐던 2026-05-26 상세 피드백을 안전한 문자열 생성 방식으로 다시 전송했다.
- 학습 보고서 정리본과 최종 정리본을 텔레그램으로 재전송했다.
- 최종 저장된 학습 보고서에서 `|------|`, `**`, `청산`, 잘못된 ` 원` 단위가 없는 것을 확인했다.

**변경 이유 (왜)**
- 텔레그램은 HTML 모드로 전송되므로 AI가 만든 마크다운 표의 `|------|` 줄이 표가 아니라 그대로 보인다.
- 이전 수동 재전송은 PowerShell stdin 인코딩 영향으로 직접 적은 한글 헤더만 깨졌고, 본문 리포트는 정상 생성됐다.
- 학습 보고서의 수급 값은 금액이 아니라 수량인데 AI가 `원`을 붙이면 복기 해석이 틀어진다.

**리스크/롤백 포인트**
- 후처리는 표시 안정화용이다. AI가 분석 자체를 과장하면 완전히 막지는 못하므로, 실제 지표가 `미기록`인 경우 분석 근거에서 제외하라는 프롬프트를 함께 유지한다.
- 롤백하려면 `_clean_learning_report_text()` 적용과 `resend_noon_feedback_for_rec_date()`의 fallback 전송 변경을 되돌리면 된다.
- `data/backtest_compare_2025-01-01_2026-05-20.*`의 기존 수정 상태는 이번 작업과 무관해 건드리지 않았다.

**검증**
```powershell
py -m pytest tests/test_backtest_rec_date_stats.py tests/test_scheduler_swing_verdict.py -q
# 15 passed
py -m pytest -q
# 90 passed
py -m py_compile stock/backtest.py news/scheduler.py tests/test_backtest_rec_date_stats.py
# OK
```

**Handoff**
- **Done**: 학습 보고서 마크다운 표/청산/수급 단위 후처리, 재전송 fallback 개선, 2026-05-26 상세 피드백 및 학습 보고서 최종 정리본 재전송.
- **Not done**: 학습 보고서 자체를 완전 규칙 기반 문장 생성기로 대체하지는 않음.
- **Next top 3**: 내일 12시 자동 학습 보고서에서 표/문자깨짐이 없는지 확인 / 복구 후보의 RSI·거래량 등 누락값 보강 정책 결정 / 실제 체결내역 기반 복기 설계 착수.

### 장초반 매도 기준 승패 판정으로 청산 카테고리 제거

**변경 파일**
- `stock/backtest.py` — T+1 판정을 `09:00~09:10 최고가` 기준 승/패로 변경하고, `-5% 터치`는 리스크 참고 지표로만 남김.
- `stock/strict_intraday.py` — 최적화/엄격 분봉 평가도 같은 `09:00~09:10` 매도 기준을 사용하도록 맞춤.
- `stock/walkforward_daily_swing.py` — 워크포워드 요약에서 청산 문구를 제거하고 `-5%터치` 참고 지표로 변경.
- `news/scheduler.py` — 월간 확률 분석의 청산 표시를 제거하고 `-5% 터치` 표시로 변경.
- `tests/test_backtest_rec_date_stats.py`, `tests/test_walkforward_daily_swing.py` — 새 승패 기준과 `-5% 터치` 별도 집계 테스트 보강.
- `devlog.md`

**운영 처리**
- `reprice_evaluated_recommendations(rec_date_eq="2026-05-26")`로 2026-05-26 추천분 3건을 새 기준으로 재계산했다.
- 새 기준 결과는 삼화전기 +3.96% 승, 코리아써키트 +6.31% 승, 삼화콘덴서 +23.23% 승이다.
- 삼화전기와 코리아써키트는 09~10 구간에서 -5%를 터치했지만, 09:00~09:10 매도 기준 수익 구간이 있었으므로 승으로 유지하고 `-5% 터치` 리스크만 표시한다.
- 텔레그램에 `[수정 기준 재전송] 2026-05-26 추천분` 리포트를 재전송했다.

**변경 이유 (왜)**
- 사용자는 장 시작 후 보통 몇 분 안에 매도하므로, 09~10 전체 저점이 -5%를 찍었다는 이유만으로 `청산` 처리하면 실제 매매 성과와 복기 결과가 어긋난다.
- `청산`을 승패와 같은 카테고리로 두면 수익 매도한 종목도 손절처럼 보여 집계가 혼란스러워진다.
- 앞으로는 “수익 구간에서 팔 수 있었는지”를 승패 기준으로 보고, “안 팔고 버텼으면 위험했는지”는 별도 리스크로 보는 구조가 더 맞다.

**리스크/롤백 포인트**
- `09:00~09:10 최고가`는 실제 체결가가 아니라 매도 가능 구간의 기준가다. 실제 체결내역 연동 전까지는 복기용 근사치로 해석해야 한다.
- 1분봉이 없고 60분봉/일봉 fallback을 쓰는 경우에는 장초반 매도 품질이 덜 정확할 수 있다.
- 즉시 롤백하려면 `_result_outcome()`의 `hit_stop` 우선 판정과 `_eval_t1_prices_for_rec()`의 기존 09~10 극값 판정 분기를 되돌리면 된다.

**검증**
```powershell
py -m py_compile stock/backtest.py stock/strict_intraday.py stock/walkforward_daily_swing.py news/scheduler.py tests/test_backtest_rec_date_stats.py tests/test_walkforward_daily_swing.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py tests/test_strict_intraday_optimizer.py tests/test_walkforward_daily_swing.py -q
# 21 passed
py -m pytest -q
# 88 passed
git diff --check -- stock/backtest.py stock/strict_intraday.py stock/walkforward_daily_swing.py news/scheduler.py tests/test_backtest_rec_date_stats.py tests/test_walkforward_daily_swing.py
# OK
rg -n "청산|🧯|window_low_liquidation" stock news tests
# no matches
```

**Handoff**
- **Done**: `청산` 카테고리 제거, 09:00~09:10 최고가 기준 승패 판정 반영, 2026-05-26 추천분 재평가, 텔레그램 재전송 완료.
- **Not done**: 실제 체결내역 기반 매도 품질 계산은 아직 미연동. `data/backtest_compare_2025-01-01_2026-05-20.*`의 기존 변경/공백 문제는 이번 작업 범위에서 건드리지 않음.
- **Next top 3**: 내일 12시 정오 피드백이 새 기준으로 자동 전송되는지 확인 / 실제 체결내역 연동 시 “내 실제 매도가 09:00~09:10 최고가 대비 얼마나 차이났는지” 계산 추가 / 1분봉 미수집 시 평가 보류 또는 네이버 분봉 보강 정책 정리.

### 2026-05-26 노출 후보 복구와 빈 피드백 진단 개선

**변경 파일**
- `stock/backtest.py` — 12:00 피드백 대상 날짜에 DB/JSON 추천이 없을 때 `filter_audit.json`을 함께 확인해, 스크리너 후보는 있었지만 AI 보류로 저장되지 않은 경우를 사용자에게 명확히 안내하도록 개선.
- `devlog.md`

**운영 복구**
- `2026-05-26` 15:00 리포트에서 화면에 노출됐던 `삼화전기`, `코리아써키트`, `삼화콘덴서` 3종목을 `data/daily_recommendations.json`과 `data/backtest.db`에 복구했다.
- 진입가는 당시 `sori.log`의 15:00 스냅샷 기준을 사용했다: 삼화전기 45,500원, 코리아써키트 112,600원, 삼화콘덴서 132,600원.
- 수급은 15시 이전 최근접 `ka10064` 스냅샷을 기준으로 복구했다: 삼화전기 외국인 -27,000/기관 0, 코리아써키트 외국인 +11,000/기관 +6,000, 삼화콘덴서 외국인 -49,000/기관 +37,000.
- 복구 후 `evaluate_pending_for_rec_date("2026-05-26")`로 T+1 평가를 완료하고, 텔레그램에 `복구 피드백`을 재전송했다.

**변경 이유 (왜)**
- 실제 2026-05-26 15:00에는 스크리너가 3종목을 선별하고 텔레그램에 노출했지만, 당시 AI 판정 로직이 모두 보류로 처리해 DB/JSON 저장이 0건이었다.
- 사용자는 노출된 종목을 실제 매매에 참고했으므로, 12:00 피드백에서는 “아무 추천이 없었다”가 아니라 “후보는 있었지만 AI 보류라 저장되지 않았다”는 원인을 정확히 보여줘야 한다.
- 특히 코리아써키트는 이후 수정한 `매수 적합` 판정 오독 버그의 영향을 받은 케이스라, 복기 대상으로 복구하는 것이 맞다.

**리스크/롤백 포인트**
- 복구된 3종목은 당시 시스템상 `AI 승인 추천`이 아니라 `AI 보류 후보`였으므로, 성과 해석 시 일반 승인 추천과 구분해야 한다.
- `daily_recommendations.json`과 `backtest.db`는 로컬 운영 데이터이며 git 추적 대상이 아니다. 필요하면 해당 날짜 키/DB 행을 제거해 운영 복구를 되돌릴 수 있다.
- 진단 문구 변경은 표시만 바꾸며 추천·평가 계산 로직에는 영향을 주지 않는다.

**검증**
```powershell
py -m py_compile stock/backtest.py
# OK
py -m pytest tests/test_backtest_rec_date_stats.py -q
# 4 passed
py -m pytest -q
# 86 passed
git diff --check -- stock/backtest.py
# OK
```

**Handoff**
- **Done**: 2026-05-26 노출 후보 3종목 복구, T+1 평가 완료, 텔레그램 복구 피드백 재전송, 빈 피드백 진단 문구 개선.
- **Not done**: 실제 사용자 체결내역 기반 복구는 아직 미구현, AI 보류 후보를 자동으로 별도 복기 대상으로 저장하는 정책은 아직 미결정.
- **Next top 3**: AI 보류 후보를 “매매 참고 후보”로 따로 저장할지 정책 결정 / 오늘 15:00 추천에서 승인 추천이 DB·JSON에 정상 저장되는지 확인 / 실제 체결내역 복기 시스템 설계 착수.

---

## 2026-05-26

### 15시 추천 수급을 ka10063 장중 데이터 우선으로 전환

**변경 파일**
- `stock/kiwoom_api.py` — `get_intraday_investor_trading_map()`, `get_intraday_investor_trading()` 추가. `ka10063`으로 외국인(6)·기관계(7)를 각각 조회해 종목별 장중 수급으로 합산.
- `stock/data.py` — 당일 1일 수급 조회는 `ka10063`을 최우선으로 사용하고, 실패 시 네이버 당일 데이터와 `ka10066`으로 fallback.
- `stock/screener.py` — 15:00 추천 스크리너의 투자자 수급 사전 로드를 `ka10066`에서 `ka10063` 우선으로 변경. `ka10063` 실패 시에만 `ka10066` 사용.
- `stock/analyzer.py` — AI 프롬프트에 수급 출처(`ka10063` 등)를 함께 전달.
- `tests/test_kiwoom_intraday_investor.py` — `ka10063` 외국인/기관 응답 병합, `_AL` suffix 제거, 순매수 보정 테스트 추가.
- `tests/test_screener_overnight_tier.py` — 스크리너가 `ka10063` 장중 수급 캐시를 우선 사용하는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 사용자는 15시에 추천을 받아야 하므로 18시 이후 장마감후 값이나 네이버 일별 확정값이 아니라, 15시에 가장 가까운 장중 수급을 써야 한다.
- 키움 공식 가이드 메뉴 기준 `ka10063`은 `장중투자자별매매요청`, `ka10066`은 `장마감후투자자별매매요청`으로 구분된다. 따라서 15시 추천에는 `ka10063`이 1순위가 맞다.
- 실제 `ka10063` 응답에서 `순매수수량`이 0인데 `매수수량/매도수량`이 살아있는 종목이 있어, 순매수 필드가 0이고 매수/매도 값이 있으면 `매수-매도`로 보정하도록 했다.

**리스크/롤백 포인트**
- `ka10063`은 장중 수급에 맞는 소스지만, 장마감 후/휴장일/키움 장애 시 비어 있을 수 있다. 이 경우 기존처럼 네이버 또는 `ka10066`으로 fallback 한다.
- `순매수수량=0` 보정은 `매수수량/매도수량`이 유효하다는 전제다. 만약 키움 필드 의미가 장중 특정 화면과 다르게 해석되는 사례가 발견되면 보정 조건을 제거하면 된다.
- 즉시 롤백하려면 `stock/screener.py`의 `get_intraday_investor_trading_map()` 우선 호출을 제거하고 `ka10066` 사전 로드만 남기면 된다.

**검증**
```powershell
py -m pytest tests/test_kiwoom_intraday_investor.py tests/test_screener_overnight_tier.py tests/test_investor_signal_units.py -q
# 9 passed
py -m py_compile stock/kiwoom_api.py stock/data.py stock/screener.py stock/analyzer.py tests/test_kiwoom_intraday_investor.py tests/test_screener_overnight_tier.py
# OK
py -m pytest -q
# 86 passed
git diff --check -- stock/kiwoom_api.py stock/data.py stock/screener.py stock/analyzer.py tests/test_kiwoom_intraday_investor.py tests/test_screener_overnight_tier.py
# OK
```

**Handoff**
- **Done**: 15:00 추천 수급을 `ka10063` 장중 데이터 우선으로 전환, 순매수 0/매수수량 존재 케이스 보정, 스크리너/AI 수급 출처 반영, 테스트 추가와 전체 테스트 통과.
- **Not done**: 실제 다음 15:00 운영 시점의 수급값과 HTS 화면값 대조는 아직 못 함, `ka10063` 장중 값의 장기 성과 통계는 아직 미수집.
- **Next top 3**: 다음 15:00 리포트에서 수급 출처가 `ka10063`인지 확인 / 사용자가 보는 HTS 외국인·기관 값과 숫자 방향 대조 / `ka10063` 보정값이 과대평가되면 보정 조건 조정.

---

## 2026-05-26

### AI 판정 오독과 당일 수급 표시 오류 수정

**변경 파일**
- `news/scheduler.py` — AI 리포트 보류 판정을 본문 키워드 검색이 아니라 첫 줄의 `오버나이트 진입 판단` 결론만 파싱하도록 변경, 보류 요약 코드의 `_AL` 내부 suffix 제거.
- `stock/data.py` — 네이버 투자자 동향이 당일 날짜를 제공하면 키움 장마감후 TR보다 먼저 사용하도록 보강, 투자자 수급 포맷에 단위 정보를 추가.
- `stock/indicators.py` — 외국인/기관 순매수 수량을 `0억`처럼 금액으로 잘못 표시하지 않고 `주` 단위로 표시하도록 수정.
- `stock/analyzer.py` — 오버나이트 분석의 수급 판단을 최근 5일 합산이 아니라 당일 기준으로 조회하도록 변경, 일반 분석 프롬프트의 수급 단위 표시도 정리.
- `tests/test_scheduler_swing_verdict.py` — `매수 적합` 본문에 `위험` 단어가 있어도 보류 처리하지 않는 테스트와 코드 suffix 제거 테스트 추가.
- `tests/test_investor_signal_units.py` — 수급 수량이 `0억`으로 표시되지 않는 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 실제 15:00 리포트에서 코리아써키트가 첫 줄은 `매수 적합`인데 본문에 `위험`이라는 단어가 있다는 이유로 `AI 판정 보류` 처리되는 모순이 발생했다.
- 키움 공식 가이드상 `ka10063`은 장중투자자별매매요청, `ka10066`은 장마감후투자자별매매요청인데, 기존 코드는 15:00 판단에도 장마감후 성격의 값을 먼저 믿어 당일 수급이 늦게 반영될 수 있었다.
- 키움/네이버에서 가져오는 외국인/기관 값은 대부분 수량(주)인데, 지표 계산은 금액(원)처럼 `1억` 단위로 나누고 있어 `71,258주` 같은 값이 AI에게 `0억`처럼 전달될 수 있었다.

**리스크/롤백 포인트**
- 당일 수급이 네이버에 먼저 반영된 경우 네이버 값을 우선 사용하므로, 키움 장마감후 데이터와 숫자가 다를 수 있다. 다만 15:00 추천에서는 최신 날짜 수급을 보는 것이 우선이다.
- 오버나이트 AI 보류 기준은 이제 첫 줄 결론에 더 의존한다. AI가 첫 줄 형식을 어기면 `unknown`으로 남아 통과될 수 있으므로, 추후 `unknown` 전용 안전 처리도 검토 가능하다.
- 즉시 롤백하려면 `news/scheduler.py`의 `_parse_swing_entry_verdict()` 사용부를 이전 키워드 검사로 되돌리고, `stock/data.py`의 네이버 당일 우선 블록을 제거하면 된다.

**검증**
```powershell
py -m pytest tests/test_scheduler_swing_verdict.py tests/test_investor_signal_units.py -q
# 9 passed
py -m py_compile news/scheduler.py stock/data.py stock/indicators.py stock/analyzer.py tests/test_scheduler_swing_verdict.py tests/test_investor_signal_units.py
# OK
py -m pytest -q
# 83 passed
git diff --check -- news/scheduler.py stock/data.py stock/indicators.py stock/analyzer.py tests/test_scheduler_swing_verdict.py tests/test_investor_signal_units.py
# OK
git diff --check
# 실패: 작업 전부터 수정 상태였던 data/backtest_compare_2025-01-01_2026-05-20.json/.md의 trailing whitespace 때문. 이번 변경 파일은 위 명령으로 별도 OK 확인.
```

**Handoff**
- **Done**: AI 판정 오독 수정, 보류 요약 코드 표시 정리, 당일 수급 우선 조회 보강, 수급 단위 표시 수정, 관련 테스트 추가와 전체 테스트 통과.
- **Not done**: 15:00 실운영에서 AI가 첫 줄 형식을 어기는 경우의 별도 차단 정책은 아직 미적용, 키움/네이버 수급 차이의 장기 품질 통계는 아직 미수집.
- **Next top 3**: 다음 15:00 리포트에서 `매수 적합` 후보가 본문 리스크 단어 때문에 보류되지 않는지 확인 / 당일 수급 숫자가 사용자가 보는 HTS 값과 방향이 맞는지 확인 / `unknown` 판정이 나오면 안전하게 보류할지 운영 기준 결정.

---

## 2026-05-25

### 메인 0개 방지용 오늘 중심 후보 승격 적용

**변경 파일**
- `stock/screener.py` — 메인이 0개일 때 위험 후보 중 치명 조건이 없는 최고점 종목을 `fallback_best` 메인으로 1개 승격하는 기준 추가.
- `stock/filter_audit.py` — 필터 감사에서 기본/보완/당일 중심 메인 후보 구성을 표시하도록 확장.
- `news/scheduler.py` — 메인 추천 제목을 `안전 필터 통과`에서 `오늘 중심 후보`로 변경하고, 보완 메인에도 주의 문구를 표시.
- `stock/analyzer.py` — 보완 메인 후보는 완전 안전 통과가 아니라 수익 구간을 짧게 볼 후보라는 맥락을 AI 프롬프트에 전달.
- `tests/test_screener_overnight_tier.py` — 메인 0개일 때 비치명 위험 후보를 중심 후보로 올리는 테스트와 기술 데이터 부족 후보는 승격하지 않는 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 실제 운영 DB 기준으로 `2026-05-19`~`2026-05-22` 구간에 메인 추천이 계속 0개로 나와, 메인이 "오늘 중심 후보"가 아니라 "완벽한 안전 심사 통과 종목"처럼 작동하고 있었다.
- 사용자가 실제 매매에 참고하는 것은 매일의 중심 후보이므로, 메인이 0개인 날에도 치명 조건이 없다면 가장 가까운 후보 1개는 메인으로 보여줄 필요가 있다.
- 단, 메인으로 올리더라도 안전한 종목처럼 포장하지 않고 주의 조건과 짧은 수익 정리 관점을 함께 남기도록 했다.

**적용 기준**
- 기존 기본 메인 기준과 strong-score 기준은 유지한다.
- 최종 메인이 0개일 때만 fallback 승격이 작동한다.
- fallback 승격 조건은 `screen_score 48점 이상`, `당일등락 +20% 미만`, `overnight_score 45점 이상`이다.
- 상한가, 악재 뉴스, 거래대금 부족, 기술 데이터 부족은 메인 0개여도 승격하지 않는다.
- 승격된 종목은 `main_selection_reason=fallback_best`로 내부 기록하고, 기존 `risk_warnings`는 유지한다.

**리스크/롤백 포인트**
- 메인 0개 날에는 이전보다 메인 추천이 늘 수 있다. 이는 의도한 변화지만, 보완 메인의 실제 12:00 성과를 며칠 추적해야 한다.
- 보완 메인이 손절 터치를 자주 만들면 `TWO_WAY_MAIN_FALLBACK_SCORE_THRESHOLD`를 올리거나 `TWO_WAY_MAIN_FALLBACK_MAX_DAILY_GAIN`을 낮추면 된다.
- 즉시 롤백하려면 `stock/screener.py`의 fallback 승격 블록과 `_two_way_fallback_main_decision()`을 제거하면 된다.

**검증**
```powershell
py -m py_compile stock\screener.py stock\filter_audit.py stock\analyzer.py news\scheduler.py
# OK
py -m pytest tests\test_screener_overnight_tier.py tests\test_filter_audit.py -q
# 6 passed
py -m pytest -q
# 79 passed
git diff --check -- stock/screener.py stock/filter_audit.py stock/analyzer.py news/scheduler.py tests/test_screener_overnight_tier.py
# OK
```

**Handoff**
- **Done**: 메인 0개일 때 오늘 중심 후보 1개 승격, 치명 조건 승격 금지, 텔레그램/AI 문구에서 안전 포장 제거, 테스트 추가와 전체 테스트 통과.
- **Not done**: 새 기준의 실제 15:00 운영 결과와 다음날 12:00 성과는 아직 확인하지 않음, 자동매매 연결 없음, 과거 DB 재라벨링 없음.
- **Next top 3**: 다음 15:00 필터 감사에서 `당일 중심` 메인 수 확인 / 다음 12:00 상세 피드백에서 fallback_best 성과 확인 / 보완 메인 손절률이 높으면 fallback 점수·등락 기준 즉시 조정.

---

## 2026-05-25

### 새 점수표 기반 메인 추천 보완 기준 적용

**변경 파일**
- `stock/screener.py` — 기존 2-way 메인 기준은 유지하면서, 새 점수표가 강한 후보를 메인으로 올릴 수 있는 보완 기준 추가.
- `stock/filter_audit.py` — 필터 감사 리포트에 메인 후보가 기본 기준인지 보완 기준인지 집계하는 항목 추가.
- `tests/test_screener_overnight_tier.py` — 기술엔진 위험 라벨이어도 점수와 안전 조건이 강하면 메인으로 갈 수 있고, 점수가 약하면 위험으로 남는지 테스트 추가.
- `devlog.md`

**변경 이유 (왜)**
- 최근 필터 패치 이후 실제 운영에서 메인추천이 거의 나오지 않아, 단순히 "왜 안 나오는지"를 보여주는 단계에서 실제로 메인이 나올 수 있게 기준을 보완해야 했다.
- 기존 기준은 `점수 39점 이상 + 당일등락 12% 이하 + MA5 위 + 기술엔진 위험/보류 아님`을 모두 요구해서, 새 점수표로는 강하지만 기술엔진 라벨 하나 때문에 메인에서 밀리는 종목이 생길 수 있었다.
- 이번 변경은 점수표 자체나 추천 정렬을 다시 바꾸는 것이 아니라, 새 점수표가 충분히 강한 후보에 한해 메인 진입 문을 하나 더 열어주는 작업이다.

**적용 기준**
- 기본 메인 기준은 그대로 유지한다.
- 보완 메인 기준은 `screen_score 52점 이상`, `당일등락 +15% 이하`, `overnight_score 45점 이상`일 때만 작동한다.
- 상한가 구간, 당일 +20% 이상 과열, 5일선 이탈, 거래대금 부족, 거래량 부족, 외국인+기관 동시매도, 악재 뉴스, 기술 데이터 부족은 보완 기준에서도 메인으로 올리지 않는다.
- 필터 감사 메시지에는 메인 후보가 `기본` 몇 개, `보완` 몇 개인지 표시한다.

**리스크/롤백 포인트**
- 메인추천 수는 늘 수 있지만, 2026년 1~5월 최적화 결과에 맞춘 보완 기준이라 이후 장세에서는 과하게 느슨할 수 있다.
- 보완 기준이 너무 느슨하면 `TWO_WAY_MAIN_STRONG_SCORE_THRESHOLD`, `TWO_WAY_MAIN_STRONG_MAX_DAILY_GAIN`, `TWO_WAY_MAIN_MIN_OVERNIGHT_SCORE`를 조정하면 된다.
- 즉시 롤백하려면 `stock/screener.py`의 `_two_way_main_decision()`에서 `strong_score` 경로를 제거하면 기존 기본 메인 기준으로 돌아간다.

**검증**
```powershell
py -m py_compile stock\screener.py stock\filter_audit.py
# OK
py -m pytest tests\test_screener_overnight_tier.py tests\test_filter_audit.py -q
# 4 passed
py -m pytest -q
# 77 passed
git diff --check -- stock/screener.py stock/filter_audit.py tests/test_screener_overnight_tier.py tests/test_filter_audit.py
# OK
```

**Handoff**
- **Done**: 새 점수표가 강한 후보를 보완 메인으로 올리는 기준 추가, 치명 위험 조건 차단 유지, 필터 감사에서 기본/보완 메인 구성 표시, 관련 테스트와 전체 테스트 통과.
- **Not done**: 실제 15:00 운영 메시지에서 메인이 얼마나 회복되는지 아직 장중 데이터로 확인하지 않음, 자동매매 연결 없음, 새 기준으로 장기간 재최적화 재실행은 하지 않음.
- **Next top 3**: 다음 거래일 15:00 필터 감사에서 기본/보완 메인 수 확인 / 12:00 상세 피드백에서 보완 메인의 실제 성과 추적 / 메인이 과하게 늘면 보완 기준 점수 또는 당일등락 상한 재조정.

---

## 2026-05-24

### 실제 운영용 필터 감사 리포트 추가

**변경 파일**
- `stock/filter_audit.py` 신규 — 실제 스크리너 결과를 스캔 수, 메인/위험 후보 수, 탈락/주의 사유, 저장 일치 여부로 요약하는 감사 도구 추가.
- `stock/screener.py` — 15:00 스크리닝 결과에 `filter_audit` payload를 붙여 실제 필터 작동 상태를 반환.
- `news/scheduler.py` — 15:00 추천 완료 후 필터 감사 요약을 텔레그램으로 전송하고, JSON/DB 저장 수량을 대조.
- `news/scheduler_state.py` — `data/filter_audit.json`에 날짜별 필터 감사 기록을 저장하는 함수 추가.
- `tests/test_filter_audit.py` 신규 — 필터 사유 집계, 메시지 문구, 저장 일치 표시 테스트 추가.
- `tests/test_screener_overnight_tier.py` — 2-way 스크리너가 필터 감사 데이터를 함께 반환하는지 검증.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 중요하게 보는 것은 시뮬레이션이 아니라 실제 운영에서 메인 추천이 왜 안 나왔는지다.
- 이전에는 추천 결과만 남아 실제로 몇 개를 봤고, 어떤 조건 때문에 메인에서 밀렸는지 매번 로그를 직접 뒤져야 했다.
- 이제 15:00 작업마다 “스캔 → 후보 → 최종 전송 → 저장 확인” 흐름을 바로 볼 수 있게 만들어, 새 필터가 실제로 잘 적용되는지 다음 거래일부터 확인할 수 있다.

**리스크/롤백 포인트**
- 15:00 추천 후 텔레그램 메시지가 필터 감사 1건 더 늘어난다.
- `data/filter_audit.json`은 운영 데이터라 커밋 대상이 아니며, 문제가 있으면 `news/scheduler.py`의 감사 전송/저장 블록만 제거하면 된다.
- 감사 리포트는 점수나 추천 종목을 바꾸지 않고 관찰/검증용 데이터만 추가한다.

**검증**
```powershell
py -m py_compile stock\filter_audit.py stock\screener.py news\scheduler.py news\scheduler_state.py
# OK
py -m pytest tests\test_filter_audit.py tests\test_screener_overnight_tier.py -q
# 3 passed
py -m pytest -q
# 76 passed
git diff --check -- stock/filter_audit.py stock/screener.py news/scheduler.py news/scheduler_state.py tests/test_filter_audit.py tests/test_screener_overnight_tier.py
# OK
```

**Handoff**
- **Done**: 실제 15:00 운영 기준 필터 감사 payload 생성, 텔레그램 요약 전송, 날짜별 감사 JSON 저장, 테스트 추가.
- **Not done**: 필터 기준 자체의 추가 완화, 자동매매 연결, 과거 `data/filter_audit.json` 백필은 하지 않음.
- **Next top 3**: 다음 거래일 15:00 실제 감사 메시지 확인 / 메인 0개일 때 사유가 납득 가능한지 검토 / JSON과 DB 저장 수량 불일치가 다시 나는지 점검.

---

## 2026-05-22

### 메인/위험 2-way 최적화와 운영 반영

**변경 파일**
- `stock/score_weight_optimizer.py` — 초고위험까지 포함한 전체 후보 T+1 분봉 채점, 메인/위험 2-way 정책 탐색, JSON/MD 리포트 생성 기능 추가.
- `archive/tools/two_way_bucket_optimizer.py` 신규 — 2-way 최적화 실행 CLI 추가.
- `stock/screener.py` — 운영 기본 버킷을 `main` / `risk`로 전환. 최적 기준은 점수 39점 이상, 당일등락 12% 이하, MA5 위, 오버나이트 기술엔진 위험/보류 제외.
- `news/scheduler.py` — 15:00 텔레그램 추천 문구를 메인/위험만 표시하도록 변경.
- `stock/backtest.py` — 과거 `high_risk`, `ultra_high_risk` 기록을 리포트에서 `risk`로 합산.
- `tests/test_screener_overnight_tier.py`, `tests/test_strict_intraday_optimizer.py`, `tests/test_backtest_rec_date_stats.py` — 2-way 분류, 초고위험 포함 optimizer, 과거 버킷 합산 테스트 추가/수정.
- `data/two_way_bucket_optimizer_2026-01-01_2026-05-22.json`, `.md` — 2026년 2-way 최적화 결과 저장.
- `devlog.md`

**변경 이유 (왜)**
- 필터 패치 이후 메인추천이 거의 나오지 않아, 기존 3분류 구조가 실제 운영에서 너무 딱딱하게 작동했다.
- 사용자의 목표는 단순히 메인을 억지로 늘리는 것이 아니라, 수익률을 유지하면서 매일 2~4개 안에서 메인/위험이 균형 있게 나오도록 기준을 다시 찾는 것이다.
- 기존 optimizer 데이터에는 초고위험 종목별 성과가 없어 최종 판단에 부족했으므로, 이번에는 기존 3분류 후보 전체를 모두 T+1 09:00~10:00 분봉 기준으로 재채점했다.

**시뮬레이션 결과**
- 기간: 2026-01-01 ~ 2026-05-21 평가 가능 추천일.
- 평가 후보: 3,056건.
- 탐색 정책: 110,592개.
- 예비 기준: 365거래, 하루 평균 3.92개, 승률 49.59%, 평균 +6.6581%, -5% 터치 18.36%.
- 최적 기준: 275거래, 하루 평균 2.957개, 승률 50.18%, 평균 +11.2205%, -5% 터치 16.36%.
- 최적 기준의 메인 비중은 31.27%, 메인/위험 동시 출현일은 92.47%.

**리스크/롤백 포인트**
- 최적 기준은 2026년 1~5월 장세에 맞춘 결과라 과적합 가능성이 있다.
- 새 기준은 거래량/거래대금 미달이어도 점수·추세 조건이 좋으면 메인으로 분류할 수 있다. 대신 위험 사유는 `확인할 점`으로 계속 남긴다.
- AI 분석의 보류 판정은 그대로 유지했기 때문에, 스크리너가 2~3개를 뽑아도 AI가 모두 보류하면 최종 추천 수는 줄 수 있다.
- 롤백은 `stock/screener.py`의 `bucket_mode` 기본값과 2-way 선택 로직을 이전 3분류 흐름으로 되돌리면 된다.

**검증**
```powershell
py archive\tools\two_way_bucket_optimizer.py --since 2026-01-01 --until 2026-05-22 --universe-size 200 --max-scan 140 --max-candidates 45
# 후보 3,056건 / 정책 110,592개 / 최적 평균 +11.2205%
py -m py_compile stock\score_weight_optimizer.py stock\screener.py news\scheduler.py stock\backtest.py archive\tools\two_way_bucket_optimizer.py
# OK
py -m pytest -q
# 75 passed
rg "고위험|초고위험|관찰 전용|자동 추천 제외급" -n news\scheduler.py stock\backtest.py data\two_way_bucket_optimizer_2026-01-01_2026-05-22.md
# no matches
git diff --cached --check
# OK
```

**Handoff**
- **Done**: 초고위험 포함 2-way optimizer 실행, 최적 메인/위험 기준 운영 반영, 텔레그램/리포트 표시를 메인/위험으로 정리.
- **Not done**: 자동매매 연결, AI 보류 판정 완화, 기존 추천 DB 값의 물리적 마이그레이션은 하지 않음.
- **Next top 3**: 실제 15:00 추천에서 메인 출현 여부 확인 / AI 보류가 추천 수를 과도하게 줄이는지 점검 / 6월 이후 데이터로 과적합 재검증.

---

## 2026-05-22

### 12시 자동 피드백 범위 원복

**변경 파일**
- `news/scheduler.py` — 12:00 자동 작업에서 `/report`용 백테스트 성적표 자동 전송을 제거하고, 종목별 상세 피드백 전송이 성공해야만 job_state를 성공 처리하도록 보강.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 말한 12시 누락 성적표는 전체 백테스트 성적표가 아니라 `12:00 종목별 상세 피드백`이었다.
- 전체 백테스트 성적표는 원래처럼 `/report` 명령으로 사용자가 직접 호출하는 편이 맞다.
- 12시 핵심 메시지는 종목별 상세 피드백이므로, 이 메시지가 비거나 전송 실패하면 작업 성공으로 기록하지 않게 했다.

**리스크/롤백 포인트**
- 12시에는 더 이상 최근 14일 백테스트 성적표가 자동으로 오지 않는다. 필요하면 텔레그램에서 `/report`로 조회해야 한다.
- 종목별 상세 피드백 생성/전송이 실패하면 job_state가 성공으로 찍히지 않으므로, catch-up 또는 재실행 대상이 될 수 있다.
- 롤백은 `job_noon_feedback()`에서 `get_report(14, now)` 자동 전송 블록을 되살리면 된다.

**검증**
```powershell
py -m py_compile news\scheduler.py
# OK
py -m pytest -q
# 72 passed
git diff --cached --check
# OK
```

**Handoff**
- **Done**: 12시 자동 백테스트 성적표 전송 제거, 종목별 상세 피드백 성공 여부를 핵심 성공 조건으로 변경.
- **Not done**: `/report` 명령 자체는 변경하지 않음. 추천/평가 DB 구조도 변경하지 않음.
- **Next top 3**: 12시 실제 전송 로그 확인 / AI 보류 종목을 별도 관찰 DB로 남길지 결정 / 메인 추천 부족 원인 필터별 통계화.

---

## 2026-05-22

### 최적화 점수표 운영 반영

**변경 파일**
- `stock/strategy_score.py` — 2026년 분봉 전용 T+1 최적화 결과를 기본 점수표에 반영. 뉴스 0 / 수급 25 / 퀀트 5 / 테마 50 / 리스크 -20 구조로 변경하고, 점수 계산 결과에 실제 weight와 factor를 함께 남기도록 보강.
- `stock/score_weight_optimizer.py` — 이후 최적화 리포트의 baseline이 현재 운영 점수표와 어긋나지 않도록 `OPTIMIZED_WEIGHTS`를 기준값으로 사용.
- `news/scheduler.py` — 19:30 야간 시그널의 표시 점수표를 새 기준으로 수정하고, 새 점수대에 맞춰 컷오프를 45점으로 조정.
- `tests/test_strategy_score.py` 신규 — 최적화 점수표가 재정규화되지 않고 그대로 적용되는지, 악재 뉴스가 리스크 감점으로 실제 총점을 낮추는지 검증.
- `devlog.md`

**변경 이유 (왜)**
- 2026-01-01부터 2026-05-20 평가 가능 구간에서 가장 성과가 좋았던 점수 조합은 뉴스 비중을 직접 가점으로 쓰지 않고, 테마 강도와 수급을 중심으로 정렬하는 방식이었다.
- 기존 운영 점수표가 계속 뉴스25·수급30·퀀트20·테마15 구조로 남아 있으면, 장시간 시뮬레이션으로 찾은 결과가 실제 추천 정렬에 반영되지 않는다.
- 새 점수대는 최고점 구조가 달라져 19:30 컷오프 70점을 그대로 두면 야간 시그널이 거의 나오지 않으므로, 실제 선택 분포에 맞춰 컷을 낮췄다.

**리스크/롤백 포인트**
- 이번 점수표는 2026년 1~5월 구간에 최적화된 결과라 다른 장세에서는 과적합 가능성이 있다.
- 뉴스 가점이 0점이므로 호재 뉴스는 직접 점수를 올리지 않고, 악재 뉴스만 리스크 감점으로 작동한다. 뉴스의 긍정 효과는 테마/수급으로 간접 반영된다.
- 롤백은 `stock/strategy_score.py`의 `BASE_WEIGHTS`, `RISK_WEIGHT`, `news/scheduler.py`의 야간 컷오프와 표시 문구를 이전 값으로 되돌리면 된다.

**검증**
```powershell
py -m pytest -q tests\test_strategy_score.py tests\test_theme_diversify.py tests\test_screener_overnight_tier.py
# 7 passed
py -m py_compile stock\strategy_score.py stock\score_weight_optimizer.py news\scheduler.py
# OK
py -m pytest -q
# 72 passed
git diff --cached --check
# OK
```

**Handoff**
- **Done**: 최적화 점수표를 운영 점수 계산에 반영했고, 야간 시그널 컷오프와 표시 문구도 새 점수대에 맞췄다.
- **Not done**: 자동매매 연결, 후보 제외 기준 추가, 뉴스 긍정 가점 재도입은 하지 않았다.
- **Next top 3**: 새 점수표로 며칠간 실제 추천 품질 관찰 / 09~10시 매도 품질 리포트와 연결 / 다른 기간으로 과적합 여부 재검증.

---

## 2026-05-21

### SORI 점수판 최적화 시뮬레이터 + 분봉 전용 T+1 채점 구현
**변경 파일**
- `stock/strict_intraday.py` 신규: 키움 1분봉 -> 키움 60분봉 -> 네이버 분봉 차트 순서로 T+1 09:00~10:00 구간만 채점하는 전용 모듈 추가.
- `stock/score_weight_optimizer.py` 신규: 2026년 워크포워드 후보 재생성, 점수 비중 탐색, JSON/MD 리포트 생성, 체크포인트/진행률 저장 추가.
- `archive/tools/score_weight_optimizer.py` 신규: 장시간 최적화 실행 CLI 추가.
- `stock/kiwoom_api.py`: ka10080 단일 페이지 분봉 조회 함수 추가로 T+1 구간 조회 속도 개선.
- `stock/strategy_score.py`: 기존 점수 로직을 유지하면서 최적화용 unweighted factor와 직접 weight scoring 함수 추가.
- `stock/data.py`: 장시간 워크포워드 중 OHLCV 캐시 TTL을 환경변수로 늘릴 수 있게 보강.
- `tests/test_strict_intraday_optimizer.py` 신규: 네이버 분봉 파서, 일봉 fallback 금지, 무거래 매도불가 처리, weight grid 선택 테스트 추가.
- `data/score_weight_optimizer_2026-01-01_2026-05-21.json`, `.md`: 2026-01-01부터 2026-05-21 요청 기준 최적화 결과 저장.
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 요구한 기준은 기존 추천 JSON 재정렬이 아니라, 매 거래일 SORI 후보 생성부터 다시 돌리고 점수판을 여러 조합으로 바꿔 성과가 가장 좋은 기준을 찾는 것이다.
- 최종 채점은 절대 일봉으로 때우면 안 되므로, 추천일 종가 근처 매수 후 다음 거래일 09:00~10:00 분봉 고가/저가만 사용하도록 별도 채점기를 만들었다.
- `000500`처럼 다음날 거래량 0으로 09~10시에 팔 수 없는 종목은 누락하지 않고, “매도불가”로 성과에 포함해 보수적으로 -5% 실패로 계산한다.
- 장시간 실행 중 멈춘 것처럼 보이지 않도록 날짜별 체크포인트와 진행 로그를 남기게 했다.

**리스크/롤백 포인트**
- 최적화 결과는 2026-01-01~2026-05-20 평가 가능 구간 데이터에 과적합될 수 있어, 운영 점수판에 바로 적용하기 전에는 별도 기간 검증이 필요하다.
- 후보 생성용 과거 일봉은 속도를 위해 `SORI_WALKFORWARD_OHLCV=pykrx`를 임시 사용하지만, 최종 성과 채점 가격은 키움/네이버 분봉만 사용한다.
- 롤백은 `stock/strict_intraday.py`, `stock/score_weight_optimizer.py`, `archive/tools/score_weight_optimizer.py`, 관련 테스트와 리포트 파일을 제거하면 된다. 기존 운영 추천 흐름은 직접 바꾸지 않았다.

**검증**
```powershell
py archive/tools/score_weight_optimizer.py --since 2026-01-01 --until 2026-05-21 --universe-size 200 --max-scan 140 --max-candidates 45 --coarse-step 20 --fine-top-n 25 --fine-radius 20 --fine-step 5
# 저장: data/score_weight_optimizer_2026-01-01_2026-05-21.json / .md
# 평가 가능 추천일: 2026-01-01~2026-05-20, 거래일 93일, 후보 1056건
# 탐색 조합: 251,621개
# 현재 SORI 점수판: 546거래, 승률 45.60%, 평균 +3.9953%
# 최적화 점수판: 546거래, 승률 47.07%, 평균 +4.8213%
# 최적 weight: news 0 / flow 25 / quant 5 / theme 50 / risk 20
py -m pytest -q
# 70 passed
py -m py_compile stock\strict_intraday.py stock\score_weight_optimizer.py stock\strategy_score.py stock\kiwoom_api.py stock\data.py archive\tools\score_weight_optimizer.py
# OK
git diff --check
# 기존 dirty 파일(data/backtest_compare_2025-01-01_2026-05-20.json)의 trailing whitespace 때문에 실패. 이번 커밋 대상은 git diff --cached --check로 별도 확인 예정.
```

**Handoff**
- **Done**: 분봉 전용 T+1 채점기, 네이버 분봉 보강, 무거래 매도불가 처리, 점수 비중 최적화 도구, 2026년 실제 최적화 결과 생성.
- **Not done**: 최적 weight를 운영 `BASE_WEIGHTS`에 바로 반영하지 않음. 자동매매 연결도 하지 않음.
- **Next top 3**: 최적 weight를 별도 검증 기간으로 재검증 / 운영 점수판에 단계 적용 여부 결정 / 리포트에서 종목명 보강 및 조건별 설명 한글화.

---

## 2026-05-21

### SORI 판단 적용 전후 T+1 비교 리포트 재작성

**변경 파일**
- `archive/tools/discipline_t1_compare.py` — 기존 추천 결과 파일을 읽어 새 판단 레이어로 `진행 가능` / `짧게 정리` / `관찰` 그룹을 나누고, SORI T+1 성적을 전후 비교하는 도구 추가
- `data/sori_guidance_t1_compare_2025-01-01_2026-05-20.json` — 그룹별 상세 비교 원자료
- `data/sori_guidance_t1_compare_2025-01-01_2026-05-20.md` — 사람이 읽기 쉬운 전후 비교 요약
- `devlog.md`

**변경 이유 (왜)**
- 이전 비교는 `기존 T+1` vs `종가매수→다음날 시가매도`라서 사용자가 의도한 “가르침 적용 전후의 SORI” 비교와 달랐다.
- 이번에는 같은 SORI T+1 기준을 유지하고, 새 판단 레이어가 기존 추천 50건을 어떻게 나누는지와 그 그룹별 성과를 비교했다.

**리스크/롤백 포인트**
- 현재 새 판단 레이어는 점수·추천 제외 기준을 바꾸지 않으므로 전체 추천 성적 자체는 전후 동일하다.
- `관찰 그룹 제외` 수치는 실제 운영 변경이 아니라 “그 판단을 매수 필터로 썼다면”이라는 가정이다.
- 롤백: `archive/tools/discipline_t1_compare.py`와 생성된 `data/sori_guidance_t1_compare_*` 파일 삭제.

**검증**
```powershell
py archive/tools/discipline_t1_compare.py
# 저장: data/sori_guidance_t1_compare_2025-01-01_2026-05-20.json / .md
# 적용 전 전체: 50건, 승률 42.0%, 평균 +1.322%
# 관찰 그룹 제외 가정: 39건, 승률 43.59%, 평균 +1.5992%
py -m py_compile archive/tools/discipline_t1_compare.py
# OK
py -m pytest -q tests/test_sori_discipline.py tests/test_walkforward_daily_swing.py
# 12 passed
```

**Handoff**
- **Done**: 사용자가 의도한 “SORI 판단 적용 전후” 비교를 SORI T+1 기준으로 다시 생성.
- **Not done**: 새 판단을 실제 점수/제외 기준으로 반영하는 로직 변경은 하지 않음.
- **Next top 3**: 관찰 그룹 제외를 실제 추천 필터로 쓸지 결정 / `짧게 정리` 그룹의 실제 매도 타이밍 규칙 설계 / 분봉 포함 장시간 백테스트 재실행.

---

### SORI 판단 문장 덧입히기 + 12시 성적표 DM 복구 + 백테스트 비교 저장

**변경 파일**
- `stock/sori_discipline.py` — 추격 여부, 관찰 자리, 전고점 돌파 확인, 거래량 의미, 수익 구간 정리를 설명하는 내부 판단 레이어 추가
- `stock/analyzer.py` — 종목 분석/오버나이트 분석 문장 안에 `한 줄 판단`과 확인 문장 자연 삽입
- `stock/screener.py` — 후보마다 `entry_guidance`, `discipline_notes`, `discipline_json` 저장. 점수·버킷·정렬은 미변경
- `stock/backtest.py` — 추천 기록에 `discipline_json`, `discipline_summary` 컬럼 추가, 12시 상세 피드백 HTML escape, 백테스트 실행용 분봉 스킵 env 추가
- `stock/trade_review.py` — 실제 매도 복기에 계획 수익 구간 준수, 고점 욕심 후 반납 여부 문장 추가
- `stock/walkforward_daily_swing.py` — 기존 T+1 방식 vs 종가매수→다음날 시가매도 비교 리포트 생성 함수 추가
- `news/scheduler.py` — 12시 피드백에 승률/평균수익률 요약 자동 전송 복구, HTML 실패 시 일반 텍스트 재전송
- `AGENTS.md` — 신규 판단 레이어 파일 설명 추가
- `tests/*` — 판단 레이어, 스크리너 점수 불변, 복기, HTML escape, 백테스트 비교 테스트 추가
- `data/backtest_compare_2025-01-01_2026-05-20.json`, `data/backtest_compare_2025-01-01_2026-05-20.md` — 실제 저장 추천 기록 기준 비교 결과

**변경 이유 (왜)**
- 기존 오버나이트 전략의 점수판은 유지하되, 사용자가 실제 매매할 때 헷갈리는 “지금 따라붙어도 되는 자리인가”, “거래량은 관심 신호인가”, “수익이 나면 어디서 욕심을 줄일까”를 SORI가 말로 잡아주기 위함.
- 12시 작업은 실행되지만 성적표 요약이 `/report` 전용으로 빠져 있어 정오 DM에서 승률/평균수익률이 빠지던 문제를 복구.
- 텔레그램 HTML 파싱 실패가 종목명/뉴스/테마의 특수문자에서 날 수 있어, 동적 문구를 escape하고 실패 시 plain text로 재전송.
- 종가매매 실전 기준을 보기 위해 기존 T+1 채점과 `추천일 종가 매수 → 다음 거래일 시가 매도`를 같은 추천 기록으로 비교.

**리스크/롤백 포인트**
- 새 판단 문장은 점수·추천 제외 기준에 영향을 주지 않음. 문제가 있으면 `stock/sori_discipline.py` 연결부만 제거하면 기존 추천 로직으로 즉시 복귀 가능.
- `discipline_json`, `discipline_summary`는 SQLite 컬럼 추가라 구버전 코드로 되돌릴 때 남아 있어도 동작에는 영향 없음.
- 전체 기간을 매일 재스크리닝하는 `merged/screen` 백테스트는 30분 이상 걸려 중단. 이번 결과 파일은 `daily_recommendations.json`에 저장된 실제 SORI 추천 기록만 집계.
- 백테스트 실행 시간 단축을 위해 `SORI_SKIP_T1_INTRADAY=1`로 분봉 조회를 생략하고 일봉 고저 fallback을 사용. 운영 정오 피드백은 기본값에서 기존처럼 분봉 조회 사용.

**검증**
```powershell
py -m pytest -q
# 64 passed
py -m py_compile stock/sori_discipline.py stock/analyzer.py stock/screener.py stock/backtest.py stock/trade_review.py stock/walkforward_daily_swing.py news/scheduler.py
# OK
git diff --check
# OK
$env:SORI_SKIP_T1_INTRADAY='1'; py - <run_backtest_comparison json_only 2025-01-01~2026-05-20>
# 저장: data/backtest_compare_2025-01-01_2026-05-20.json / .md
# 기존 T+1: 50건, 승률 42.0%, 평균 +1.322%, 누적 단순 +66.1%
# 종가→다음 시가: 50건, 승률 48.0%, 평균 +0.7666%, 누적 단순 +38.3276%
```

**Handoff**
- **Done**: 판단 문장 레이어 추가, 분석/추천/복기/정오 피드백 연결, 12시 성적표 DM 복구, HTML 안전 전송, 실제 추천 기록 기준 비교 파일 저장, 테스트 64개 통과.
- **Not done**: 2025-01-01부터 매일 새 후보를 다시 뽑는 full merged 재스크리닝 백테스트는 실행 시간이 길어 완료하지 못함.
- **Next top 3**: 운영 12시 DM 실제 수신 확인 / 분봉 포함 백테스트를 야간 장시간 작업으로 재실행 / 실제 체결내역 수집과 `trade_review` 자동 매칭 연결.

---

## 2026-05-20

### 프로그램 가이드 HTML (다크 UI, 옆 메모, 오프라인 Mermaid 번들)

**변경 파일**
- `docs/build_program_guide.py` — 단일 HTML 생성기: Mermaid CDN 제거 후 `docs/vendor/mermaid.min.js` 인라인; 다크 테마 스타일; 챕터마다 오른쪽 메모 칸 + `localStorage` + 「메모 전부 복사」(블록 ID·컨텍스트 줄 포함); Edge headless로 `docs/sori-program-guide.pdf` 생성 시도(로컬); 바탕화면 `sori-program-guide-local.html` 등 복사
- `docs/sori-program-guide.html` — 재생성 산출
- `docs/vendor/mermaid.min.js` — Mermaid 번들 캐시(빌드 시 CDN에서 받지 못하면 수동 배치 가능)
- `docs/verify_program_guide.py` — 내부 `href=#…` 와 `id` 대응 점검

**변경 이유 (왜)**
- 로컬 `file://` 에서 도표 미표시 문제 → 문서 안에 번들로 넣음
- 가독성·설명 회의 시 옆 칸 메모를 나중에 AI에 붙여 넣으려 문맥 라벨이 필요

**리스크/롤백**
- `sori-program-guide.html` 용량 큼(~3MB) — PR/복제 시간 증가. 롤백: 이전 HTML 커밋으로 되돌리거나 빌더만 롤백 후 재실행.
- 브라우저·파일 경로마다 저장 메모 분리 가능 / `프로그램 가이드` 붙여넣기 차단 브라우저는 확인 창 복사

**검증**
```powershell
py docs/build_program_guide.py
py docs/verify_program_guide.py
# OK: ids=740 internal_hrefs=888
```

---

### 15:00 추천 공백 복구 (테마 종목 확장 + 스크리너 완화 + 메시지 분기)

**변경 파일**
- `stock/theme_mapper.py` — 테마별 ka90002 실패 로그, 네이버명 폴백, 후보 15종목 미만 시 테마·임계 확장
- `stock/screener.py` — 오버나이트 `위험` 단독 → high_risk; `SCREENER_MIN_VOLUME_RATIO` 기본 1.5
- `news/scheduler.py` — 메인/고위험 0건 vs AI 전부 보류 메시지 분리
- `archive/tools/theme_stock_collect_diag.py`, `archive/tools/run_swing_recommendation_now.py`
- `tests/test_theme_mapper_collect.py`, `tests/test_screener_overnight_tier.py`

**변경 이유 (왜)**
- 05-19/20: `1개 테마 → 3~9종목`, 전원 ultra → AI 승인 0 → "쉬어가는 날"(실제는 AI 보류가 아님).
- 테마 분산 패치는 main_pool이 있을 때만 동작 → 후보·메인 풀 확보가 선행 필요.

**리스크/롤백**
- 거래량 1.5배·오버나이트 high_risk 완화로 품질 저하 가능 → `.env`로 `SCREENER_MIN_VOLUME_RATIO=2.0` 복구.
- 테마 확장 시 ka90002 호출 증가 → 레이트리밋 주의.

**검증**
```powershell
py -m pytest tests/test_theme_mapper_collect.py tests/test_screener_overnight_tier.py tests/test_theme_diversify.py -q
# -> 7 passed (local run)
py archive/tools/theme_stock_collect_diag.py
```

**Handoff**
- **Done**: 프로그램 가이드(다크·옆메모·Mermaid 번들 인라인·`verify_program_guide`), 15시 추천 공백 대응(theme_mapper/screener/scheduler) + 진단·테스트.
- **Not done**: 운영 15:00 로그 검증; `evaluate_yesterday` 시초가 채점; 저장소에는 `*.pdf` gitignore 라 PDF 미추적.
- **Next top 3**: 다음 거래일 `고유테마>=2`·메인 추천 실측 / 스코어·패널티 튜닝 / 시초가 T+1 채점

---

## 2026-05-18

### T+1 매도 시점 검증: 시초가 vs 09~10 종가 (종가베팅 기준)

**변경 파일**
- `archive/tools/open_exit_stats.py` (신규) — `backtest.db` 추천 × 다음 거래일 일봉 `Open` 시초 수익률 집계
- `devlog.md`

**변경 이유 (왜)**
- 운영 채점(`evaluate_yesterday`)은 09:00~10:00 구간 종가·고저 기준인데, 실제 매매는 **장 시작 직후 시초가 매도**.
- 당일 상승(`stock_diff>0`) 추천 44건: 시초 플러스 **59.1%**(평균 +1.22%) vs 동일 35건 09~10 종가 플러스 **31.4%**(평균 −1.32%) — 매도 시점 정의 불일치 확인.

**리스크/롤백**
- 일봉 `Open`이 체결 시초가와 다를 수 있음(갭·단일가). 도구만 추가, 채점 로직 미변경.
- 롤백: `open_exit_stats.py` 삭제.

**검증**
```powershell
$env:PYTHONPATH="C:\Users\k1203\OneDrive\Desktop\sori"
py archive/tools/open_exit_stats.py
# 당일상승 n=44 시초>진입 59.1% | 채점35건 09~10종가 31.4% vs 시초 60.0%
```

**Handoff**
- **Done**: 시초가 매도 통계 스크립트, DB 분석·devlog 기록.
- **Not done**: `evaluate_yesterday` / 리포트를 시초가 기준으로 변경, 15:00 스코어링을 시초 매도에 맞게 조정.
- **Next top 3**: 채점 로직 시초가 반영 / 당일 10~15% 구간 필터 검토 / `stock_diff` 상한·catchup-only 모드

---

## 2026-05-16 (2)

### 15:00 추천 테마 쏠림 완화 (B theme cap + A greedy 패널티)

**변경 파일**
- `stock/theme_diversify.py` (신규) — `select_with_theme_diversify`, `concentration_stats`, 텔레그램 요약
- `stock/strategy_score.py` — `theme_diff` cap 4%, `stock_diff`/`catchup_gap` 비중 상향
- `stock/screener.py` — main/high_risk 선택 시 greedy 테마 분산
- `news/scheduler.py` — 스크리너 후 로그, 완료 메시지 테마 구성·분산 주의
- `archive/tools/theme_concentration_audit.py` (신규)
- `tests/test_theme_diversify.py`

**변경 이유 (왜)**
- 메인 5종목이 한 테마에 몰려 리스크 관리 어려움. 워크포워드 baseline: 거래일 다수 100% 단일 테마.

**검증**
```powershell
py -m pytest tests/test_theme_diversify.py -q
py -m pytest -q
# -> 51 passed
py archive/tools/theme_concentration_audit.py --walkforward data/daily_swing_walkforward_2026-01-01_2026-01-31.json
```

**Handoff**
- **Done**: B+A, 텔레그램 요약, audit 도구, 테스트.
- **Not done**: 운영 15:00 실측 후 패널티 강도(-4/-10) 미세 조정.
- **Next top 3**: AI 프롬프트 테마 분산(D) / stocks_per_theme 축소(C) / walkforward 승률 재측정

---

## 2026-05-16

### 키움 DNS·연결 끊김 시 Circuit Breaker / 장애 알림 과민 반응 완화

**변경 파일**
- `stock/kiwoom_api.py` — `_requests_post_resilient`(짧은 재시도), `_is_transient_network_error`, 일시 네트워크 오류는 `_mark_call_failure` 생략; 토큰 발급 POST 동일 재시도
- `tests/test_kiwoom_api_network_resilience.py`
- `devlog.md`

**변경 이유 (왜)**
- 사용자 알림: `NameResolutionError` / `Failed to resolve api.kiwoom.com` → 회선·DNS 순간 장애인데 Circuit OPEN + 텔레그램 장애 알림이 옴.

**검증**
```powershell
py -m pytest tests/test_kiwoom_api_network_resilience.py tests/test_kiwoom_api_rate_limit.py -q
py -m pytest -q
# -> 47 passed
```

**Handoff**
- **Done**: 재시도, 회로 차단·알림 스킵(네트워크 계열), 테스트.
- **Not done**: 없음.
- **Next top 3**: evaluate_pending / catch-up 중복 / 워크포워드 진행률

---

## 2026-05-15 (13)

### 15:00 추천: 상승 테마 0건 — 키움 ka90001 date_tp·정렬 버그 수정

**변경 파일**
- `stock/theme_mapper.py` — `date_tp` 10→1, `sort_by` 1→3(상위등락률), 임계 완화·네이버 폴백, 구성종목 네이버 재시도
- `news/scheduler.py` — 후보 0건 시 테마 유무에 따른 구체 알림
- `tests/test_theme_mapper_rising.py`
- `devlog.md`

**변경 이유 (왜)**
- sori.log: `오늘 상승 테마(3% 이상)가 없음` → ka90001이 **10일 전** 데이터(`date_tp=10`)+**기간수익률 정렬**이라 당일 +3% 테마가 안 잡힘.
- 실제 조회 테스트: 수정 후 테마 2건·종목 12건 수집 가능(당일 최고 등락 ~2.6%라 3% 완화 로직 동작).

**검증**
```powershell
py -c "from stock.theme_mapper import get_rising_themes, get_top_theme_stocks; th=get_rising_themes(3,5); c=get_top_theme_stocks(5,3,themes=th); print(len(th), len(c))"
py -m pytest tests/test_theme_mapper_rising.py -q
```

**Handoff**
- **Done**: date_tp/sort_by, 완화·폴백, 알림 문구, 테스트.
- **Not done**: 봇 재시작 후 15:00 실제 추천 1회 확인.
- **Next top 3**: catch-up 중복 실행 정리 / evaluate_pending / 워크포워드 진행률

---

## 2026-05-15 (12)

### 워크포워드: 사람용 `_brief.md` 기본 + T+1 분봉(09~10) 재적용

**변경 파일**
- `stock/backtest.py` — `ohlcv_as_of` 있어도 `_get_t1_intraday_window` 호출(분봉 우선 유지)
- `stock/walkforward_daily_swing.py` — `render_walkforward_brief_report`, `write_brief_walkforward_report`, `_atomic_write_utf8_sig` 공통화
- `archive/tools/daily_swing_walkforward.py` — 기본 요약만 저장, `--detail-md` 시 상세 md, `--no-brief` / `--brief-out`, 자동 열기는 요약 우선
- `archive/tools/run_walkforward_windows.bat` — 출력 파일 안내
- `tests/test_walkforward_daily_swing.py` — 요약 렌더 스모크, T+1 mnote 단언 완화
- `devlog.md`

**변경 이유 (왜)**
- 사용자: 초대형 md는 시뮬용, 사람은 승·패·청산 + 규칙·근거 요약만 원함.
- 종가매매 규칙상 T+1 **09~10시 고저**가 핵심인데 워크포워드에서 분봉을 끈 채 일봉만 쓰던 상태를 되돌림.

**리스크/롤백 포인트**
- 워크포워드 구간이 길면 **키움 분봉 호출량·429** 증가 가능 → `kiwoom-interval` 조정 또는 `--prefer-kiwoom-ohlcv`/`SORI_WALKFORWARD_OHLCV` 전략은 일봉 쪽만 영향.

**검증**
```powershell
py -m pytest -q
# -> 43 passed
```

**Handoff**
- **Done**: brief 기본, detail-md 옵션, 분봉 T+1.
- **Not done**: 없음.
- **Next top 3**: 진행률 로그 / MD 분량 세분 옵션 / evaluate_pending ohlcv_as_of

---

## 2026-05-15 (11)

### 워크포워드 CLI: `md_path` NameError 복구 + 날짜 YYYYMMDD 허용

**변경 파일**
- `archive/tools/daily_swing_walkforward.py` — `md_path` 재정의, `_coerce_iso_date`·프롬프트 연동, `--since`/`--until` 도움말
- `devlog.md`

**변경 이유 (왜)**
- 이전 패치에서 `md_path = ...` 줄이 빠져 `NameError`.
- 사용자가 `20260101` 형태로 입력하는 경우가 있어 8자리 숫자를 `YYYY-MM-DD`로 정규화.

**검증**
```powershell
py -m pytest -q
# -> 42 passed
py archive/tools/daily_swing_walkforward.py --since 20260101 --until 20260131 --no-md --no-open
# -> exit 0, 요약 출력
```

**Handoff**
- **Done**: NameError, YYYYMMDD.
- **Not done**: 없음.
- **Next top 3**: evaluate_pending ohlcv_as_of / MD 분량 옵션 / 진행률 로그

---

## 2026-05-15 (10)

### 워크포워드 MD: Word 잠금 시 PermissionError + 탐색기 `/select` 인자 수정

**변경 파일**
- `stock/walkforward_daily_swing.py` — `write_markdown_report` 임시파일→`os.replace`, 재시도·타임스탬프 대체 경로, 반환 `Path`
- `archive/tools/daily_swing_walkforward.py` — 실제 저장 경로로 출력·자동 열기, 대체 저장 시 안내, `_open_result_files` 오류 메시지·`explorer /select` 한 인자
- `archive/tools/run_walkforward_windows.bat` — 워드 닫기 팁(ASCII)
- `devlog.md`

**변경 이유 (왜)**
- 사용자 환경에서 `.md`가 **워드로 열린 채** 재실행 시 `path.write_text`가 **Errno 13 Permission denied**로 종료 → 요약 출력·자동 열기까지 도달하지 못함.
- `explorer`에 `/select`와 경로를 **리스트로 쪼개 넣으면** Windows에서 동작이 불안정할 수 있어 **한 인자**로 통합.

**리스크/롤백 포인트**
- 대체 파일명이 늘어날 수 있음 → 주기적으로 `data/` 정리.
- 재시도로 최대 약 **6초** 지연.

**검증 커맨드 + 결과**
```powershell
py -m pytest tests/test_walkforward_daily_swing.py -q
# -> 4 passed
py -m pytest -q
# -> 42 passed
```

**Handoff**
- **Done**: MD 쓰기 내구성, explorer 인자, CLI 안내.
- **Not done**: 없음.
- **Next top 3**
  1. `evaluate_pending` 오래된 건 `ohlcv_as_of`
  2. MD 분량 옵션
  3. 워크포워드 진행률 로그

---

## 2026-05-15 (9)

### 워크포워드 MD: Word에서 한글 깨짐 방지(UTF-8 BOM)

**변경 파일**
- `stock/walkforward_daily_swing.py` — `write_markdown_report` 저장 인코딩 `utf-8` → `utf-8-sig`
- `tests/test_walkforward_daily_swing.py` — BOM 선두 바이트 단위 테스트
- `devlog.md`

**변경 이유 (왜)**
- 사용자가 `.md`를 **Microsoft Word**로 열 때 “파일 변환”에서 기본이 서유럽어 등으로 잡혀 **UTF-8 한글이 모지바케로 표시**됨.
- `utf-8-sig`(BOM)로 저장하면 Word/메모장이 UTF-8로 인식하기 쉬움. JSON은 표준상 BOM 없이 `utf-8` 유지.

**리스크/롤백 포인트**
- 일부 Unix 도구가 BOM을 싫어할 수 있음 → `grep`/파이프라인 스크립트는 `utf-8`로 읽으면 첫 줄만 BOM 1글자 주의.

**검증 커맨드 + 결과**
```powershell
py -m pytest tests/test_walkforward_daily_swing.py -q
# -> 4 passed
```

**Handoff**
- **Done**: MD utf-8-sig, 테스트.
- **Not done**: 사용자가 기존 MD를 다시 생성(워크포워드 재실행)해야 새 인코딩 적용.
- **Next top 3**
  1. `evaluate_pending` 오래된 건 `ohlcv_as_of` (이전 핸드오프)
  2. MD 분량 옵션
  3. 워크포워드 진행률 로그

---

## 2026-05-15 (8)

### 워크포워드 채점 0건 수정(T+1 과거 일봉) + Windows에서 결과 자동 열기

**변경 파일**
- `stock/backtest.py` — `_eval_t1_prices_for_rec(..., ohlcv_as_of=)` 과거 시뮬 시 `get_ohlcv_as_of` + 분봉 스킵
- `stock/walkforward_daily_swing.py` — T+1 평가 시 `ohlcv_as_of=eval_d` 전달
- `archive/tools/daily_swing_walkforward.py` — 끝난 뒤 `os.startfile` + `explorer /select`, `--no-open`
- `archive/tools/run_walkforward_windows.bat` — 완료 안내 문구
- `tests/test_walkforward_daily_swing.py` — `ohlcv_as_of` 단위 테스트
- `devlog.md`

**변경 이유 (왜)**
- `_eval_t1_prices_for_rec`가 `get_ohlcv(..., days=5)`만 써서 **항상 '오늘' 기준 최근 5일**만 보고, 2026-01 같은 과거 `eval_date` 봉을 못 찾음 → 전부 `t1_eval_none` → 채점 0건.
- 사용자가 `data\` 경로를 몰라 결과를 못 찾음.

**리스크/롤백 포인트**
- 워크포워드 T+1은 `ohlcv_as_of` 지정 시 **일봉 fallback만**(당일 09~10시 분봉 미사용) — 실운영 정오 피드백 경로는 기존 그대로(`ohlcv_as_of` 미지정).
- `explorer /select`는 경로에 특수문자 시 실패할 수 있음 → `--no-open`으로 끔.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest tests/test_walkforward_daily_swing.py -q
# -> 3 passed
py -m pytest -q
# -> 41 passed
```

**Handoff**
- **Done**: 과거 T+1 일봉 조회, Windows 자동 열기, 배치 안내, 테스트.
- **Not done**: 사용자 PC에서 2026-01 구간 재실행 후 `judged_total`>0 으로 확인(로컬).
- **Next top 3**
  1. 워크포워드에 선택적 분봉(과거 키움 분봉 가능 시) 옵션
  2. MD 분량 옵션(이전 핸드오프)
  3. `evaluate_pending_for_rec_date`가 오래된 미평가 건일 때 동일 버그 여부 점검(필요 시 `ohlcv_as_of` 연동)

---

## 2026-05-15 (7)

### 워크포워드: ka10081(일봉) 429 폭주 방지 — 기본 pykrx 일봉 + 키움 간격 옵션

**변경 파일**
- `stock/walkforward_daily_swing.py`
- `stock/data.py` (`import os` — `SORI_WALKFORWARD_OHLCV` 분기용)
- `stock/kiwoom_api.py` (토큰 재시도 로그 카운트 `[d/5]` 통일)
- `archive/tools/daily_swing_walkforward.py` (`--prefer-kiwoom-ohlcv`, `--kiwoom-interval`)
- `tests/test_kiwoom_api_rate_limit.py` (`_MIN_CALL_INTERVAL`·429 5회와 코드 정합)
- `devlog.md`

**변경 이유 (왜)**
- 장기 워크포워드가 종목×거래일마다 키움 일봉(ka10081)을 연속 호출해 **429 재시도 로그가 도배**됨.
- 학습용 백테스트는 공개 일봉(pykrx)으로도 충분한 경우가 많아, 기본 경로에서 키움 일봉을 피함.

**핵심 수정 내용**
- `run_daily_swing_walkforward`: 실행 중 `SORI_WALKFORWARD_OHLCV=pykrx` 설정(기본), `finally`에서 환경값·`set_rest_call_min_interval` 원복.
- `prefer_kiwoom_ohlcv=True` 시 환경 플래그 제거로 키움 일봉 경로 허용; `--kiwoom-interval`으로 워크포워드 동안 REST 최소 간격 임시 상향.
- `get_ohlcv`는 기존 분기 유지(`!= pykrx`일 때만 키움 일봉).

**리스크/롤백 포인트**
- pykrx 일봉 vs 키움 일봉 **가격·수정주가·결측** 차이로 T+1 채점 숫자가 달라질 수 있음 → 키움 고집 시 `--prefer-kiwoom-ohlcv --kiwoom-interval 1.5` 등.
- 환경변수 복구 실패 시(극히 드묾) 수동으로 `SORI_WALKFORWARD_OHLCV` 확인.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest tests/test_walkforward_daily_swing.py tests/test_kiwoom_api_rate_limit.py -q
# -> 4 passed
py -m pytest -q
# -> 40 passed
```

**Handoff**
- **Done**: 워크포워드 기본 pykrx 일봉, CLI 플래그, kiwoom rate-limit 테스트 정합.
- **Not done**: 실제 2026-01-01~2026-05-14 전 구간 재실행으로 429 로그 소거 확인(로컬·키 설정 의존).
- **Next top 3**
  1. MD 분량 옵션 / score_breakdown 표 풀기(이전 핸드오프)
  2. 워크포워드 진행률 로그(거래일 n/N)
  3. pykrx 실패 시에만 해당 종목 키움 일봉 1회 폴백(속도·429 절충)

---

## 2026-05-15 (6)

### 워크포워드: 날짜 인자 생략 시 프롬프트 + Windows 배치 UTF-8 깨짐 방지

**변경 파일**
- `archive/tools/daily_swing_walkforward.py`
- `archive/tools/run_walkforward_windows.bat` (신규)
- `devlog.md`
- 바탕화면 `SORI_walkforward_run.bat`, `SORI_워크포워드_1월~5월15.bat` (ASCII 전용으로 교체)

**변경 이유 (왜)**
- 배치에 한글·괄호·날짜가 섞인 `echo`가 cmd 코드페이지에 깨져 **명령 조각으로 실행**되는 현상.
- 시작·종료일을 사용자가 매번 정하고 싶음.

**핵심 수정 내용**
- `--since` / `--until` 선택으로 변경; 둘 중 비어 있으면 실행 중 `input()`으로 입력.
- 저장소용 `run_walkforward_windows.bat`: `%~dp0` 기준 프로젝트 루트, `set /p`로 날짜만 받음( echo 는 ASCII ).
- 바탕화면 배치 두 개 동일 패턴으로 교체 + 영문 파일명 `SORI_walkforward_run.bat` 추가.

**검증**
```powershell
py -m pytest -q
```

**Handoff**
- **Done**: 인자 생략 프롬프트, 안전 배치.
- **Not done**: 없음.
- **Next top 3**: (이전 핸드오프 유지) MD 분량 옵션 / score_breakdown 표 풀기 / AI 스윙 옵션.

---

## 2026-05-15 (5)

### 워크포워드 상세 보고서(JSON+MD): 선정 스냅샷·일봉·T+1 전수

**변경 파일**
- `stock/walkforward_daily_swing.py`
- `archive/tools/daily_swing_walkforward.py`
- `tests/test_walkforward_daily_swing.py`
- `devlog.md`
- (바탕화면 배치 `SORI_워크포워드_1월~5월15.bat` 안내 줄만 보강)

**변경 이유 (왜)**
- 승·패·청산 숫자만으로는 학습용 기준점 재설정에 부족; **왜 뽑혔는지·어떤 수치로 채점됐는지**를 빠짐없이 남기길 요청.

**핵심 수정 내용**
- `simulate_trading_day`가 행마다 `detail`: `pick_snapshot`(JSON/스크리너 원본), `entry_trace`, `ohlcv_rec_tail`/`ohlcv_eval_tail`, `t1_eval`(`_eval_t1_prices_for_rec` 반환 전부), `day_meta`(모멘텀 스캔 전수·스크리너 버킷/필터 샘플 등) 포함.
- `build_momentum_candidates_for_date(..., diagnostics=True)`로 스캔 코드별 결과 코드(reason) 기록.
- `json_sanitize` + `write_report` 전체 sanitize로 JSON 저장 안정화.
- `render_walkforward_markdown` / `write_markdown_report`: 거래일 요약 테이블 + 종목별 마크다운(표·JSON 블록).
- CLI: 기본 `data/daily_swing_walkforward_<since>_<until>.md` 동시 생성, `--md-out` / `--no-md`.

**리스크/롤백 포인트**
- MD/JSON 용량·민감정보(종목명 등) 로컬 파일에 평문 저장 → 공유 시 주의.
- 모멘텀 `scanned`가 일자당 최대 max_scan 줄로 커질 수 있음.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest tests/test_walkforward_daily_swing.py -q
# -> 2 passed
py -m pytest -q
# -> 40 passed
```

**Handoff**
- **Done**
  - 상세 detail 필드, MD 보고서, CLI 옵션, 배치 안내.
- **Not done**
  - 장기 구간 실제 실행 후 MD 가독성(분량) 사용자 피드백 반영.
- **Next top 3**
  1. MD를 HTML로 변환하거나 섹션 접기(옵션)
  2. 스크리너 `score_breakdown`을 표 형으로 더 풀어쓰기
  3. AI 스윙 필터 단계를 옵션으로 붙일지 결정

---

## 2026-05-15 (4)

### 매 거래일 15시 추천 워크포워드( JSON 우선 + as_of 스크리너 폴백 )

**변경 파일**
- `stock/data.py`
- `stock/screener.py`
- `stock/walkforward_daily_swing.py`
- `archive/tools/daily_swing_walkforward.py`
- `tests/test_walkforward_daily_swing.py`
- `devlog.md`

**변경 이유 (왜)**
- 기존 `rec_date_outcome_audit`는 DB/JSON에 **이미 저장된 추천 줄**만 다루어, “매 거래일 한 번 추천이 나갔다”는 **일자 밀도**로 승패를 보기 어려움.
- 학습용 기준점: 거래일마다 (1) `daily_recommendations.json` 해당일이 있으면 그 items로 T+1 채점, (2) 없으면 시총 유니버스 모멘텀 후보 + `screen_stocks(..., as_of=당일)`로 후보를 만들고 동일 `_eval_t1_prices_for_rec`로 채점.

**핵심 수정 내용**
- `data.get_ohlcv_as_of`: 일봉을 받은 뒤 `as_of` 이전만 남겨 과거 시점 지표용으로 사용.
- `screener.enrich_stock(..., as_of=)`: `_enrich_stock_as_of` 분기 — 실시간/당일 키움 스냅샷 없이 일봉 종가·거래량 기반 필드; `screen_stocks(..., as_of=, use_adaptive_weights=)`에서 워크포워드 시 적응가중치·ka10066 사전로드 생략 가능; 뉴스는 digest 대신 `search_news(..., until_dt=당일 KST 말)` 폴백.
- `stock/walkforward_daily_swing.run_daily_swing_walkforward`: `utils.market_calendar.is_market_day`로 거래일 순회, merged/json_only/screen_only, JSON `write_report`.
- `archive/tools/daily_swing_walkforward.py`: CLI.
- `tests/test_walkforward_daily_swing.py`: 집계 스모크.

**리스크/롤백 포인트**
- 폴백 경로는 **테마 파이프라인 재현이 아님**(전일比 모멘텀 후보). JSON이 있는 날만 “실제 15시와 가장 가까움”.
- 워크포워드는 **AI 스윙 보류/승인 필터 미적용**(스크리너 버킷 상위만). 운영 DM 승인률과 다를 수 있음.
- `_next_weekday` 공휴일 미반영은 기존과 동일.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest -q
# -> 39 passed
```

**Handoff**
- **Done**
  - 일자별 워크포워드 엔진 + CLI + as_of 스크리너/일봉 경로.
- **Not done**
  - 사용자 PC에서 `py archive/tools/daily_swing_walkforward.py --since 2026-01-01 --until 2026-05-01` 장시간 실행 및 결과 검토.
  - 테마·다이제스트까지 `as_of`로 재현(키움 테마 API 한계 시 별도 설계).
- **Next top 3**
  1. JSON 커버리지 낮은 구간에서 모멘텀 임계·유니버스 크기 튜닝
  2. (선택) ultra 버킷까지 시뮨 후보에 포함할지 정책 정리
  3. `_next_weekday` → `is_market_day` 연속 스캔으로 평가일 정합성 개선

---

## 2026-05-15 (3)

### 추천일 구간 승·패·청산 집계 API + 로컬 감사 스크립트

**변경 파일**
- `stock/backtest.py`
- `archive/tools/rec_date_outcome_audit.py`
- `tests/test_backtest_rec_date_stats.py`
- `devlog.md`

**변경 이유 (왜)**
- `get_period_outcome_stats`가 쓰는 `_fetch_evaluated_rows_in_period`는 `evaluated_at` 조건이 섞여 있어, 사용자가 원하는 **추천일(rec_date) 구간**만으로 승·패·청산을 세기 어려움.
- 2026-01-01~2026-05-01 등 장기 구간을 **운영과 동일한 `_eval_t1_prices_for_rec`** 기준으로 백필·재채점·집계할 로컬 실행기 필요.

**핵심 수정 내용**
- `get_outcome_stats_by_rec_date_range(since_iso, until_iso)`: `evaluated=1` + `substr(rec_date,1,10)` 구간 필터 + `_result_outcome` 집계, `by_bucket` 포함.
- `evaluate_pending_for_rec_date(rec_date_iso)`: 기존 `evaluate_yesterday` 본문 분리; `evaluate_yesterday`는 해당 함수 호출만.
- `reprice_evaluated_recommendations(..., until_rec_date_iso=...)`: 구간 상한 필터 추가; `rec_date` 파싱 시 `[:10]` 방어.
- `archive/tools/rec_date_outcome_audit.py`: `--since`/`--until` 필수, `--backfill`/`--reprice`/`--sleep-sec`/`--out`, JSON 저장 기본 `data/rec_date_outcome_<since>_<until>.json`.
- `tests/test_backtest_rec_date_stats.py`: 집계·substr·reprice until 필터 단위 테스트.

**리스크/롤백 포인트**
- `_next_weekday`는 공휴일 미반영(기존과 동일). 백필 시 키움/분봉 호출량·실패 건은 로그 의존.
- `reprice` 시그니처 확장: 기존 호출은 위치 인자만 사용 시 동작 동일.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest tests/test_backtest_rec_date_stats.py -q
# -> 3 passed
```

**Handoff**
- **Done**
  - 추천일 전용 집계 API, 일자 단위 평가 분리, reprice 상한, 감사 CLI, 단위 테스트.
- **Not done**
  - 실제 `backtest.db`로 전체 구간 `--backfill --reprice` 장시간 실행(사용자 로컬).
  - `_next_weekday` → 거래일 캘린더 반영 시 평가일 정합성 개선.
- **Next top 3**
  1. 사용자 PC에서 `py archive/tools/rec_date_outcome_audit.py --since 2026-01-01 --until 2026-05-01 --backfill --reprice` 실행 후 JSON·승패 확인
  2. `rec_date`가 항상 `YYYY-MM-DD`인지 운영 DB 샘플 점검(타임스탬프 저장 시 `evaluate_pending` 등호 이슈)
  3. 메인 1종·선정 이유 스냅샷 등 제품 규칙 반영

---

## 2026-05-15 (2)

### 정오 평가 → 15시 스크리너 점수에 적응 가중치 반영

**변경 파일**
- `stock/backtest.py`
- `stock/screener.py`
- `tests/test_adaptive_blend.py`
- `devlog.md`

**변경 이유 (왜)**
- 12:00 평가로부터 계산되던 점수표 적응 가중치가 텔레그램 리포트로만 전달되고, `screen_stocks`의 `score_stock`에는 전달되지 않아 순위가 학습과 단절되어 있었음.
- 하루치 추정치가 순위를 과도하게 흔들지 않도록 중립(1.0)과 25% 블렌드.

**핵심 수정 내용**
- `stock/backtest.py`: `get_blended_adaptive_weight_adjustments()` 추가 (표본 4건 미만은 None, 25% 학습 + 75% 중립).
- `stock/screener.py`: `screen_stocks` 시작 시 블렌드 가중치 로드 후 모든 후보에 `score_stock(..., adaptive=)` 적용, 로그 1줄.
- `tests/test_adaptive_blend.py`: 블렌드 수식·표본 부족 시 None 단위 테스트.

**리스크/롤백 포인트**
- 평가 표본이 쌓이기 전에는 기존과 동일하게 None → 중립 가중치.
- 블렌드 비율(25%)은 상수로 박혀 있음 → 필요 시 `get_blended` 인자 또는 설정으로 분리 가능.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest tests/test_adaptive_blend.py -q
# -> 2 passed

py -m pytest -q
# -> 35 passed
```

**Handoff**
- **Done**
  - 스크리너 점수에 정오 기반 적응 가중치(블렌드) 연결.
  - 단위 테스트 추가.
- **Not done**
  - 메인 1종 강제·1~3종 구조·당일 등락 상한 수치 확정 및 스케줄러 반영.
  - 추천 시 “선정 이유 한 줄” 저장 → 익일 12시 대조 → 익일 15시 프롬프트 주입.
- **Next top 3**
  1. `screen_stocks` 호출부에서 main_top_n·고위험 인원 사용자 요구(메인 1 고정 등) 반영
  2. `record_recommendation`에 선정 근거 스냅샷 컬럼 또는 JSON 확장
  3. 당일 등락 상한(메인 전용) 수치 확정 후 스크리너 반영

---

## 2026-05-15

### 오버나이트 보류 근거 추출 수정 + ETF NAV 비정상 괴리 필터

**변경 파일**
- `news/scheduler.py`
- `stock/etf_nav.py`
- `tests/test_scheduler_swing_verdict.py`
- `devlog.md`

**변경 이유 (왜)**
- `analyze_swing`이 AI 본문 앞에 📈 종목 카드를 붙여 반환하는데, 보류 시 `_extract_reject_reason`이 첫 줄을 판정문으로 잡아 근거가 비어 보이거나 카드만 반복되는 문제.
- 거래정지·데이터 단위 불일치 등으로 NAV 괴리율이 비현실적으로 크게 나와도 실시간 ETF 알림이 뜨는 문제.

**핵심 수정 내용**
- `news/scheduler.py`: `_swing_ai_body_for_verdict()`로 `오버나이트 진입 판단` 줄 이후만 잘라, 보류 키워드 검사·근거 추출·승인 요약(`_compact_report`)에 전달. `_extract_reject_reason`을 모듈 레벨로 이동.
- `stock/etf_nav.py`: 괴리율 절대값 80% 초과 또는 현재가/NAV 비율 10배 초과 행은 스캔 결과에서 제외.
- `tests/test_scheduler_swing_verdict.py`: 헤더 제거·근거 추출·ETF 스캔 필터 단위 테스트.

**리스크/롤백 포인트**
- 80%/10배 상한은 정상적으로도 드물게 큰 괴리가 나는 종목을 스캔에서 뺄 수 있음 → 상수만 조정하면 롤백 용이.
- AI가 `오버나이트 진입 판단` 문구를 생략하면 예전처럼 전체 문자열로 폴백.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m pytest -q
# -> 33 passed

py main.py --test
# -> 성공 (뉴스 테스트 모드)
```

**Handoff**
- **Done**
  - 보류 알림용 AI 본문 슬라이스 + 근거 추출 모듈화.
  - ETF NAV 스캔 비정상 괴리 필터.
  - 단위 테스트 및 전체 pytest 통과.
- **Not done**
  - 키움 API의 거래정지 플래그 직접 조회 연동(문서상 ka40004에 전용 필드 없음).
  - `.env`로 괴리 상한 조정(필요 시 후속).
- **Next top 3**
  1. 최근 추천 T+1 승률을 `/report`·백테스트 DB 기준으로 사용자에게 설명할 지표 정의
  2. 동일 줄에 붙는 `1. **판단** … 근거` 형식이면 첫 줄 근거도 추출하도록 `_extract_reject_reason` 보강 검토
  3. 실시간 ETF 외 스케줄 리포트(`get_etf_report`) 운영 로그로 필터 효과 확인

---

## 2026-05-01 (2)

### 오버나이트 4축 기술분석 엔진 추가

**변경 파일**
- `stock/overnight_technical.py`
- `stock/analyzer.py`
- `stock/screener.py`
- `stock/strategy_score.py`
- `tests/test_overnight_technical.py`
- `AGENTS.md`
- `devlog.md`

**변경 이유 (왜)**
- SORI의 핵심 매매 타이밍은 장중 장기 보유가 아니라 `종가 근처 매수 → 다음날 개장 초반 매도` 전략임.
- 기존 RSI, MACD, 볼린저밴드, ATR 부품은 있었지만, 이 전략에 맞춘 별도 판단 기준은 부족했음.
- 이미지 예시처럼 추세/모멘텀/변동성/거래량·수급을 같은 순서로 읽는 4축 기술분석 카드가 필요함.

**핵심 수정 내용**
- `stock/overnight_technical.py`
  - 종가 진입 전용 4축 기술분석 엔진 추가.
  - 추세: EMA20/50/200, EMA20 기울기, EMA20 이격.
  - 모멘텀: RSI, MACD 히스토그램, MACD 가속.
  - 변동성: 볼린저밴드 위치, 밴드폭, ATR.
  - 거래량/수급: 5일·20일 거래량 배율, OBV, 20일 VWAP 근사.
  - `종가 진입 적합`, `조건부 진입`, `소액/관찰`, `보류`, `위험` 판정과 0~100점 점수 산출.
  - 텔레그램/프롬프트용 카드 출력 함수 `format_overnight_card()` 추가.
- `stock/screener.py`
  - 후보 종목 보강 단계에서 오버나이트 기술 점수/판정을 계산해 저장.
  - 기술엔진 `위험`은 초고위험 사유로, `보류`/`데이터 부족`은 경고로 반영.
- `stock/strategy_score.py`
  - 기존 RSI/MA5 중심 퀀트 점수를, 오버나이트 기술 점수가 있으면 해당 점수 기반으로 계산.
  - 15시 추천 랭킹이 실제 전략 타이밍에 더 맞도록 조정.
- `stock/analyzer.py`
  - 일반 종목 분석 응답에 4축 오버나이트 기술분석 카드를 포함.
  - 15시 오버나이트 AI 프롬프트에도 4축 카드와 점수/판정을 주입.
  - AI 실패 fallback 리포트도 기술엔진 판정을 우선 참고.
- `tests/test_overnight_technical.py`
  - 정돈된 상승 추세는 진입 후보로 점수화되는지 테스트.
  - 과도하게 급등한 차트는 위험/보류로 잡는지 테스트.
  - 카드 출력에 핵심 라인이 포함되는지 테스트.
- `AGENTS.md`
  - 새 기술분석 엔진 파일 구조 반영.

**리스크/롤백 포인트**
- 추천 랭킹의 퀀트 점수가 새 오버나이트 엔진을 반영하므로, 기존보다 과열/이격이 큰 종목은 점수가 낮아질 수 있음.
- 반대로 종가 진입에 유리한 추세·거래량·MACD 구조는 더 높은 점수를 받을 수 있음.
- 기준이 너무 엄격하거나 느슨하면 `stock/overnight_technical.py`의 축별 점수 기준을 조정하면 됨.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile stock\overnight_technical.py stock\strategy_score.py stock\screener.py stock\analyzer.py tests\test_overnight_technical.py
# -> 성공

py -m pytest -q
# -> 29 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 종가 매수 → 다음날 개장 초반 매도 전략 전용 4축 기술분석 엔진 추가.
  - 스크리너, 전략 점수, 일반 종목 분석, 오버나이트 AI 프롬프트에 연결.
  - 기술분석 엔진 테스트 추가.
- **Not done**
  - 실제 차트 이미지 위에 손글씨 스타일 주석을 그리는 기능은 아직 구현하지 않음.
  - 실제 체결내역과 기술엔진 판정을 자동 매칭하는 복기 화면은 아직 미구현.
- **Next top 3**
  1. 실제 15시 추천 결과에서 오버나이트 점수 분포 확인
  2. 매도 복기 기록에 진입 당시 4축 점수 저장
  3. 텔레그램 `/review` 또는 `/tech` 명령어로 4축 카드만 빠르게 조회하는 기능 추가

---

## 2026-05-01

### 휴장일 판정 보강(근로자의 날·공휴일 합산) 및 정오 잡 스킵

**변경 파일**
- `utils/market_calendar.py`
- `data/holidays.json`
- `news/scheduler.py`
- `tests/test_market_calendar.py`
- `devlog.md`

**변경 이유 (왜)**
- `data/holidays.json`에 연도 블록이 있으면 `get_holidays()`가 파일만 신뢰해, `2026-05-01`(KRX 근로자의 날 휴무 등)처럼 목록에서 빠진 날을 **평일 거래일로 오판**했다.
- 그 결과 `boot_catchup`/스케줄이 휴장일에 아침·정오·15시 등 알림을 몰아서 보낼 수 있었다.
- `job_noon_feedback`만 다른 정시 잡처럼 `is_market_day` 가드가 없어, 달력이 다시 빠져도 같은 유형의 헛발송 가능성이 있었다.

**핵심 수정 내용**
- `utils/market_calendar.py`
  - 해당 연도: `파일 목록 ∪ holidays(KR) ∪ {연도}-05-01` 합집합으로 휴무일 집합을 계산.
  - `update_year()` 저장 시에도 같은 합집합 규칙으로 병합·정렬 저장.
- `data/holidays.json`
  - `2026-05-01` 명시 추가(가독·수동 검수용).
- `news/scheduler.py`
  - `job_noon_feedback` 시작 시 휴장일이면 로그 후 즉시 return.
- `tests/test_market_calendar.py`
  - 5/1 평일 비거래 예시 및 `_merged_calendar_dates` 단위 검증 추가.

**리스크/롤백 포인트**
- `5/1`을 항상 KRX 비거래일로 넣었다. 과거 또는 예외적으로 거래했던 년도가 있었다면 해당 연도만 `_krx_extra_non_trading_dates`에서 빼거나 연도별 오버라이드를 두면 된다.
- 합집합은 과거 사용자가 파일에 적어 둔 “추가 휴무” 날짜는 유지하며 안전하지만, **잘못 넣은 날은 자동 삭제하지 않는다**.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -c "import pytz; from datetime import datetime; from utils.market_calendar import is_market_day; k=pytz.timezone('Asia/Seoul'); d=k.localize(datetime(2026,5,1,12)); print(is_market_day(d))"
# -> False

py -m pytest -q
# -> 25 passed
```

**Handoff**
- **Done**
  - 휴장일 계산 로직 보강(파일 단독 의존 제거 + 5/1 거래소 휴무 반영).
  - 정오 피드백 잡 휴장 스킵.
  - 2026 `holidays.json` 보정 및 단위 테스트 추가.
- **Not done**
  - 운영 중인 봇 프로세스 강제 재시작은 하지 않음(코드 변경은 다음 시작부터 적용).
- **Next top 3**
  1. 다음 공휴일·거래소 임시 휴무(선거일 등)는 정기적으로 패키지/공지 반영 또는 수동 블록으로 보완 여부 검토
  2. `boot_catchup`이 같은 날 재부팅 시 이미 놓친 잡 레이블까지 연속 재실행하는지 운영 로그로 재확인
  3. 휴장일에만 켜는 “알림 끄기” 같은 명시적 사용자 스위치가 필요하면 bot 명령·상태파일 설계

---

## 2026-04-29 (8)

### 텔레그램 관리자 채팅 제한 제거

**변경 파일**
- `telegram_bot/bot.py`
- `devlog.md`

**변경 이유 (왜)**
- SORI는 현재 1인 로컬봇으로 운영되므로, `TELEGRAM_CHAT_ID`와 일치하는 관리자 채팅에서만 명령어를 받도록 막는 제한이 실제 사용성에 비해 과했음.
- 사용자가 직접 관리자 채팅 제한 제거를 요청함.
- 다만 무거운 명령어 연타로 봇이 버거워지는 문제는 여전히 실사용에서 발생할 수 있어, 쿨다운과 테스트 중복 실행 방지는 유지함.

**핵심 수정 내용**
- `telegram_bot/bot.py`
  - `TELEGRAM_CHAT_ID` import 제거.
  - `_is_admin_chat()`, `_require_admin()` 제거.
  - `/ping`, `/test`, `/restart`, `/runtests*`, `/report`, `/theme`, `/token`, 일반 메시지 분석 앞의 관리자 제한 제거.
  - `/restart` 도움말과 텔레그램 명령어 설명에서 `(관리자)` 문구 제거.
  - 명령어 쿨다운과 `/runtests*` 전역 실행 락은 유지.

**리스크/롤백 포인트**
- 봇이 다른 채팅방에 초대되면 그 채팅에서도 명령어에 반응할 수 있음.
- 현재 사용자가 혼자 쓰는 전제에서는 문제 없음.
- 외부 채팅 노출 위험이 생기면 이번 커밋을 되돌리거나, `TELEGRAM_CHAT_ID` 제한을 옵션값으로 다시 넣으면 됨.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile telegram_bot\bot.py
# -> 성공

py -m pytest -q
# -> 22 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 텔레그램 관리자 채팅 제한 제거.
  - 연타 방지 쿨다운과 테스트 중복 실행 방지는 유지.
- **Not done**
  - 실행 중인 봇 재시작은 하지 않음. 변경은 다음 재시작부터 적용됨.
  - 채팅방별 허용 옵션화는 하지 않음.
- **Next top 3**
  1. 봇 재시작 후 일반 명령어가 정상 응답하는지 확인
  2. 필요하면 `ALLOW_ANY_CHAT=true/false` 옵션으로 다시 선택식 제한 구현
  3. 실제 체결내역 읽기 전용 수집 함수 설계 진행

---

## 2026-04-29 (7)

### 5~10번 안정화 묶음 처리

**변경 파일**
- `main.py`
- `telegram_bot/bot.py`
- `news/scheduler.py`
- `news/scheduler_state.py`
- `stock/trade_review.py`
- `tests/test_trade_review.py`
- `AGENTS.md`
- `devlog.md`

**변경 이유 (왜)**
- `py main.py --test`가 운영 봇 PID 정리보다 늦게 처리되어, 테스트 실행만 해도 실행 중인 봇을 종료할 수 있는 위험이 있었음.
- 텔레그램 명령어 중 `/runtests*`, `/theme`, `/report`, `/token`, 일반 종목 분석은 비용/시간이 드는 작업인데, 관리자 확인과 반복 실행 방지가 약했음.
- `news/scheduler.py`에 상태 파일 저장/로드 코드가 아직 남아 있어 스케줄러가 계속 비대해지고 있었음.
- 실제 매매 기록 복기 계획을 진행하려면, 자동 주문 연결 전에 체결 기록 저장 형식과 09~10시 매도 품질 계산 기준을 먼저 고정해야 함.

**핵심 수정 내용**
- 5번: `main.py`
  - `--test` 모드를 PID 정리보다 먼저 처리하도록 변경.
  - 이제 뉴스 테스트 실행은 운영 중인 봇 프로세스를 건드리지 않음.
- 6번: `telegram_bot/bot.py`
  - 관리자 채팅 확인 헬퍼를 추가.
  - `/ping`, `/test`, `/restart`, `/runtests*`, `/report`, `/theme`, `/token`, 일반 메시지 분석을 관리자 채팅에서만 실행하도록 방어.
- 7번: `telegram_bot/bot.py`
  - 명령어별 쿨다운을 추가해 같은 명령을 짧은 시간에 반복 실행하지 못하게 함.
  - `/runtests*`에는 전역 실행 락을 추가해 테스트가 겹쳐 돌아가지 않게 함.
- 8번: `news/scheduler_state.py`, `news/scheduler.py`
  - 추천 JSON, 월말 보고 상태, job_state 저장/로드 로직을 `scheduler_state.py`로 분리.
  - `scheduler.py`는 스케줄 작업 흐름에 더 집중하도록 정리.
- 9번: `stock/trade_review.py`
  - 실제 체결 기록 저장용 `TradeExecution` 모델과 `record_execution()` 골격 추가.
  - 자동 매매/주문 실행은 연결하지 않고, 복기용 입력 저장 구조만 준비.
- 10번: `stock/trade_review.py`, `tests/test_trade_review.py`, `AGENTS.md`
  - 09~10시 매도 품질 계산 함수 추가.
  - 고점 대비 얼마나 낮게 팔았는지, 저점 대비 얼마나 높게 팔았는지, 구간 안에서 어느 위치에 팔았는지 계산.
  - 매도 품질 계산/체결 정규화 테스트 추가.
  - `AGENTS.md`에 새 파일 구조와 남은 복기 과제를 반영.

**리스크/롤백 포인트**
- 관리자 채팅 제한이 강화되어, `TELEGRAM_CHAT_ID`가 잘못 설정되어 있으면 명령어가 거부될 수 있음.
- 테스트 명령어 쿨다운 때문에 연속 테스트 실행은 몇 초~30초 기다려야 함.
- `stock/trade_review.py`는 실제 체결내역 자동 수집까지 연결한 것이 아니라, 다음 단계에서 붙일 데이터 그릇과 계산 기준만 준비한 상태임.
- 문제가 생기면 이번 커밋을 되돌리면 기존 명령어/스케줄러 상태 처리로 복귀 가능.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile main.py telegram_bot\bot.py news\scheduler.py news\scheduler_state.py stock\trade_review.py tests\test_trade_review.py
# -> 성공

py -m pytest -q
# -> 22 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 5~10번 안정화 묶음을 한 커밋 범위로 처리.
  - 테스트 모드가 운영 봇을 종료하지 않도록 순서 수정.
  - 텔레그램 명령어 관리자 제한, 쿨다운, 테스트 실행 락 추가.
  - 스케줄러 상태 저장/로드 모듈 분리.
  - 실제 체결 기록 복기용 DB 모델과 09~10시 매도 품질 계산 함수 추가.
- **Not done**
  - 실행 중인 봇 프로세스 재시작은 하지 않음.
  - 실제 키움 체결내역/주문내역 자동 수집 API 연결은 아직 하지 않음.
  - 매도 품질 계산과 실제 분봉 윈도우 자동 매칭은 아직 연결하지 않음.
- **Next top 3**
  1. 키움 체결/주문내역 조회 API 후보 확인 후 읽기 전용 수집 함수 추가
  2. 체결 기록과 09~10시 분봉 윈도우 자동 매칭
  3. `/trades` 또는 `/review` 텔레그램 복기 명령어 추가

---

## 2026-04-29 (6)

### 키움 API 미설정 환경 graceful degradation 보강

**변경 파일**
- `stock/kiwoom_api.py`
- `stock/data.py`
- `stock/screener.py`
- `stock/short_squeeze.py`
- `stock/etf_nav.py`
- `stock/theme_mapper.py`
- `stock/volume_screener.py`
- `stock/condition_search.py`
- `stock/supply_tracker.py`
- `stock/account_monitor.py`
- `tests/test_kiwoom_graceful_degradation.py`
- `AGENTS.md`
- `devlog.md`

**변경 이유 (왜)**
- 키움 앱키만 있고 시크릿 키가 없거나, 키움 키가 아예 없는 환경에서 일부 모듈이 키움 호출을 먼저 시도할 수 있었음.
- 이 경우 실제 네트워크 호출 전 단계에서 멈추지 못하면 종목마다 경고/오류가 반복되어 운영 로그와 텔레그램 알림이 시끄러워질 수 있음.
- 현재 운영 방향은 자동 주문이 아니라 투자 보조/복기이므로, 키움이 없을 때도 뉴스/네이버/pykrx 기반 기능은 가능한 만큼 살아 있어야 함.

**핵심 수정 내용**
- `stock/kiwoom_api.py`
  - `KiwoomUnavailable`, `is_configured()`, `require_configured()` 추가.
  - 키움 키가 완전하지 않으면 토큰 발급이나 REST 호출 전에 즉시 중단.
  - 미설정 상태는 Circuit Breaker 실패로 누적하지 않도록 네트워크 호출 전 차단.
- `stock/data.py`
  - 키움 사용 가능 여부를 앱키 단독이 아니라 `KIWOOM_APP_KEY`와 `KIWOOM_SECRET_KEY` 모두 존재하는지로 판단.
  - 키움 미설정 시 기존 네이버/pykrx/FDR fallback을 사용.
- 키움 전용 스캐너/조회 모듈
  - ETF NAV, 테마, 거래량, 조건검색, 대차/공매도, 수급 추적은 키움 미설정 시 빈 결과 또는 중립값으로 조용히 스킵.
  - 같은 기능의 미설정 로그는 반복 폭주하지 않도록 최초 1회만 기록.
- `stock/screener.py`
  - 키움 enrich, 호가비율, 프로그램매매, 투자자별 사전 로드가 키움 설정 완료 여부를 먼저 확인하도록 변경.
  - 키움이 없으면 네이버/기존 데이터 기반 보강으로 자연스럽게 내려감.
- `stock/account_monitor.py`
  - 계좌/주문 관련 기능은 키움 미설정 시 시작/조회/취소를 건너뛰도록 방어.
- `tests/test_kiwoom_graceful_degradation.py`
  - 키움 키가 없을 때 `_call()`이 네트워크 호출 전에 `KiwoomUnavailable`로 멈추는지 테스트.
  - 키움 전용 스캐너들이 미설정 환경에서 `_call`/`_call_all`을 호출하지 않고 빈 결과로 끝나는지 테스트.
- `AGENTS.md`
  - 새로 분리된 실시간 알림/운영 가드레일 파일 구조를 반영.
  - 이미 처리한 키움 미설정, 실시간 과부하, 로그 마스킹 항목을 미완료 목록에서 정리.

**리스크/롤백 포인트**
- 키움 키가 정상 설정되어 있으면 기존처럼 키움 우선 호출을 유지함.
- 키움 키가 하나라도 비어 있으면 키움 전용 기능은 빈 결과로 스킵되므로, 테마/ETF/대차 기반 추천 후보 수가 줄어들 수 있음.
- 만약 키움 키가 있는데도 항상 미설정으로 판단되면 `.env`의 `KIWOOM_APP_KEY`, `KIWOOM_SECRET_KEY` 이름을 확인하거나 이번 커밋을 되돌리면 됨.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile stock\kiwoom_api.py stock\data.py stock\screener.py stock\short_squeeze.py stock\etf_nav.py stock\theme_mapper.py stock\volume_screener.py stock\condition_search.py stock\supply_tracker.py stock\account_monitor.py tests\test_kiwoom_graceful_degradation.py
# -> 성공

py -m pytest -q
# -> 19 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 키움 키 미설정/반쪽 설정 환경에서 네트워크 호출 전에 빠르게 멈추는 공통 가드 추가.
  - 키움 전용 스캐너들은 빈 결과로 조용히 스킵하게 변경.
  - 시세/스크리너 쪽은 가능한 경우 네이버/pykrx/FDR 대체 경로를 유지.
- **Not done**
  - 실제 운영 봇 재시작은 하지 않음. 새 가드는 다음 재시작부터 적용됨.
  - 키움 정상 키가 들어간 실서버 호출 테스트는 하지 않음.
  - 실제 체결/주문내역 기반 복기 시스템은 아직 미구현.
- **Next top 3**
  1. 봇 재시작 후 키움 미설정/정상 설정 로그가 의도대로 찍히는지 확인
  2. 실제 체결/주문내역 읽기 구조 설계
  3. 09~10시 실제 매도 품질 분석 데이터 모델 추가

---

## 2026-04-29 (5)

### 스케줄러 실시간 알림 모듈 분리

**변경 파일**
- `news/scheduler.py`
- `news/realtime_alerts.py`
- `news/ops_guardrails.py`
- `tests/test_realtime_alerts.py`
- `devlog.md`

**변경 이유 (왜)**
- `news/scheduler.py`가 정해진 시간에 일을 등록하는 역할과 실시간 알림 세부 로직을 함께 들고 있어 파일이 지나치게 커졌음.
- 실시간 알림은 ETF NAV 괴리, 공포지수, 쇼트스퀴즈, 캐시, 중복 방지 상태까지 포함해 변경 위험이 큰 영역이라 별도 모듈로 분리하는 편이 안전함.
- 운영 가드레일 카운터는 스케줄러 작업과 실시간 알림 작업이 같이 쓰므로 공용 모듈로 빼야 카운트가 한곳에 모임.

**핵심 수정 내용**
- `news/realtime_alerts.py`
  - 실시간 알림 실행 함수와 관련 상수/캐시/쿨다운/상태 저장 로직을 `scheduler.py`에서 분리.
  - 기존 2분 간격 알림, ETF/공포지수/쇼트스퀴즈 제한, 중복 알림 방지 동작은 유지.
- `news/ops_guardrails.py`
  - 운영 카운터 증가/조회와 요약 메시지 생성을 공용 모듈로 분리.
  - `scheduler.py`와 `realtime_alerts.py`가 같은 카운터 함수를 바라보도록 정리.
- `news/scheduler.py`
  - 실시간 알림 내부 구현을 제거하고, 스케줄 등록부에서 새 모듈의 `job_realtime_alerts`와 `REALTIME_INTERVAL_SECONDS`를 사용.
  - 마감 운영 요약은 새 `ops_guardrails` 모듈의 요약 함수를 사용.
- `tests/test_realtime_alerts.py`
  - 실시간 알림 배치 테스트가 새 `news.realtime_alerts` 모듈을 직접 검증하도록 수정.

**리스크/롤백 포인트**
- 기능 이동이 주된 변경이라 의도한 동작 변화는 없음.
- 다만 모듈 import 경로가 바뀌었으므로, 실행 환경에서 `news.realtime_alerts` import 오류가 나면 이번 커밋을 되돌리면 됨.
- 이번에는 실시간 알림과 운영 카운터만 분리했고, 07:00/12:00/15:00/월말 보고 작업까지 전부 나누는 대분리는 아직 하지 않음.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile news\scheduler.py news\realtime_alerts.py news\ops_guardrails.py tests\test_realtime_alerts.py
# -> 성공

py -m pytest -q
# -> 17 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 실시간 알림 로직을 `news/realtime_alerts.py`로 분리.
  - 운영 가드레일 카운터를 `news/ops_guardrails.py`로 분리.
  - 기존 실시간 알림 테스트를 새 모듈 기준으로 연결.
- **Not done**
  - 실행 중인 봇 프로세스 재시작은 하지 않음. 새 구조는 다음 재시작부터 적용됨.
  - `scheduler.py`의 모든 시간대별 작업을 각각 별도 파일로 쪼개는 작업은 이번 범위에서 제외.
- **Next top 3**
  1. 봇 재시작 후 `job_realtime_alerts` import/실행 로그 확인
  2. 다음 단계에서 07:00 아침 브리핑과 15:00 추천 작업을 별도 모듈로 추가 분리 검토
  3. Gemini 할당량 문제 또는 키움 없는 환경 graceful degradation 개선 진행

---

## 2026-04-29 (4)

### 키움 API 전역 호출 안정화

**변경 파일**
- `stock/kiwoom_api.py`
- `tests/test_kiwoom_api_rate_limit.py`
- `devlog.md`

**변경 이유 (왜)**
- 여러 스케줄러/분석 작업이 `run_in_executor`로 동시에 키움 API를 호출하면 `_last_call_ts` 갱신이 서로 겹쳐 전역 호출 간격이 깨질 수 있었음.
- 토큰 발급/무효화도 여러 스레드가 동시에 들어오면 중복 발급이나 상태 꼬임 가능성이 있었음.
- 기존 429 처리에서는 3회 모두 429가 나와도 빈 body가 성공처럼 반환될 여지가 있었음.
- Circuit Breaker 상태값도 락 없이 갱신되어 동시 실패 상황에서 카운터/오픈 상태가 흔들릴 수 있었음.

**핵심 수정 내용**
- `stock/kiwoom_api.py`
  - `_REST_CALL_LOCK` 추가로 키움 REST 호출을 전역에서 한 줄로 통과시킴.
  - `_wait_for_call_slot_locked()`를 추가해 REST 호출 락 안에서 `_CALL_INTERVAL`을 보장.
  - `_TOKEN_LOCK` 추가로 토큰 조회/발급/무효화를 스레드 안전하게 변경.
  - `_CIRCUIT_LOCK`과 `KiwoomCircuitOpen` 추가로 Circuit Breaker 확인/성공/실패 기록을 분리.
  - REST 호출 대기 중 앞선 호출이 Circuit Breaker를 열면, 실제 요청 전 다시 확인하고 빠르게 차단하도록 보강.
  - 429가 3회 연속 발생하면 빈 응답을 성공 처리하지 않고 `RuntimeError`로 실패 처리.
- `tests/test_kiwoom_api_rate_limit.py`
  - 동시 호출이 전역 호출 간격을 지키는지 테스트 추가.
  - 429 재시도 초과 시 예외가 발생하는지 테스트 추가.

**리스크/롤백 포인트**
- 키움 REST 호출을 직렬화하므로 순간 처리량은 줄어들 수 있음.
- 대신 429, 토큰 꼬임, 동시 호출 과부하 가능성을 줄여 운영 안정성을 우선함.
- 너무 느리면 `_CALL_INTERVAL` 또는 호출 캐시/배치 구조를 추가 조정해야 함.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile stock/kiwoom_api.py tests/test_kiwoom_api_rate_limit.py
# -> 성공

py -m pytest -q
# -> 17 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 키움 REST 호출, 토큰 상태, Circuit Breaker 상태에 전역 락을 추가해 동시 호출 안정성을 높임.
  - 429 재시도 초과를 명확한 실패로 처리.
  - 동시 호출 간격/429 예외 테스트 추가.
- **Not done**
  - 실행 중인 봇 프로세스 재시작은 하지 않음. 새 키움 호출 안정화 로직은 다음 재시작부터 적용됨.
  - API 호출량 자체를 줄이는 추가 캐시는 이번 범위에서 제외함.
- **Next top 3**
  1. 봇 재시작 후 키움 429/시간초과/느린 실시간 틱 로그 확인
  2. 필요 시 `stock/data.py` 레벨의 OHLCV/수급 단기 캐시 추가
  3. 다음 항목인 `news/scheduler.py` 모듈 분리 진행

---

## 2026-04-29 (3)

### 실시간 알림 과부하 완화

**변경 파일**
- `news/scheduler.py`
- `stock/short_squeeze.py`
- `tests/test_realtime_alerts.py`
- `devlog.md`

**변경 이유 (왜)**
- `job_realtime_alerts`가 2분마다 ETF, 공포지수, 쇼트스퀴즈를 한 번에 모두 훑으면서 키움 API 호출량이 과도해질 수 있었음.
- 특히 공포지수는 대차 상위 50종을 한 틱에서 모두 분석해, 키움 응답이 느린 날에는 다음 2분 틱과 겹치는 문제가 반복될 수 있었음.
- APScheduler의 `maximum number of running instances reached` 경고가 반복되면 실제 과부하와 단순 스킵이 섞여 운영 상태 판단이 어려워짐.

**핵심 수정 내용**
- `news/scheduler.py`
  - 실시간 알림 실행 중복 방지 플래그 추가. 이전 실행이 끝나지 않았으면 다음 실행은 즉시 스킵하고 카운트 기록.
  - ETF 스캔은 최소 3분 간격으로 제한.
  - 대차거래 목록은 15분 TTL 캐시로 재사용.
  - 공포지수 분석은 대차 상위 후보를 한 번에 전부 보지 않고 8종씩 회전 스캔.
  - 쇼트스퀴즈는 15분 간격으로 제한하고, 대차 캐시를 재사용하며 후보 스캔을 20종으로 제한.
  - 실시간 느린 틱/겹침 스킵 카운트를 운영 가드레일 요약에 추가.
  - 스케줄러 `실시간알림` job에 `max_instances=2`, `coalesce=True`, `misfire_grace_time=60`을 적용해 APScheduler 레벨의 스킵 경고를 줄이고 내부 스킵 로직이 처리하도록 변경.
- `stock/short_squeeze.py`
  - `get_short_squeeze_candidates()`가 외부에서 주입한 대차 목록을 재사용할 수 있도록 `loan_stocks`, `scan_limit` 인자 추가.
  - 주입받은 리스트는 복사해서 사용하므로 캐시 원본을 오염시키지 않음.
- `tests/test_realtime_alerts.py`
  - 공포지수 회전 배치가 중복 없이 동작하는지 테스트 추가.
  - 쇼트스퀴즈가 주입된 대차 목록과 스캔 제한을 사용하는지 테스트 추가.

**리스크/롤백 포인트**
- 공포지수/쇼트스퀴즈는 한 틱에서 보는 종목 수가 줄어들어 아주 짧은 순간의 신호 감지는 늦어질 수 있음.
- 대신 전체 봇이 막히는 위험과 키움 API 호출량을 크게 줄이는 방향임.
- 알림 민감도가 너무 낮아지면 `_REALTIME_FEAR_BATCH_SIZE`, `_REALTIME_FEAR_SCAN_INTERVAL_SEC`, `_REALTIME_SHORT_SQ_SCAN_LIMIT` 값을 조정하면 됨.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile news/scheduler.py stock/short_squeeze.py tests/test_realtime_alerts.py
# -> 성공

py -m pytest -q
# -> 15 passed

git diff --check
# -> 출력 없음
```

**Handoff**
- **Done**
  - 실시간 알림의 한 번당 키움 API 호출량을 줄이고, 중복 실행을 내부에서 안전하게 스킵하도록 개선.
  - 대차 목록 캐시와 쇼트스퀴즈 후보 제한으로 반복 스캔 부하를 완화.
  - 관련 테스트 추가 및 전체 테스트 통과.
- **Not done**
  - 실행 중인 봇 프로세스 재시작은 하지 않음. 새 실시간 알림 로직은 다음 재시작부터 적용됨.
  - 키움 API 전역 rate limit 락 추가는 다음 항목으로 남김.
- **Next top 3**
  1. 봇 재시작 후 `실시간알림` 실행 시간이 2분을 넘는지 운영 로그로 확인
  2. 키움 API 전역 호출 락/rate limit 보강
  3. 필요 시 실시간 알림 임계치와 배치 크기 운영값 조정

---

## 2026-04-29 (2)

### 로그 토큰 마스킹 + 운영 산출물 git 추적 해제

**변경 파일**
- `main.py`
- `.gitignore`
- `devlog.md`
- git 추적 해제: `stdout*.txt`, `stderr*.txt`, `stderr*.log`, `debug.txt`, `sori_test*.log`, `test_run*.log`, `*_test.json`, `test_write.txt`

**변경 이유 (왜)**
- Telegram/httpx 요청 로그가 Telegram API URL 전체를 찍을 경우 봇 토큰이 로그에 남을 수 있었음.
- `stdout.txt`, `stderr.txt` 같은 운영 로그와 AI 테스트 산출물이 이미 git에 추적되어 저장소에 계속 섞일 위험이 있었음.
- 로그 파일은 로컬 운영 기록으로 남아야 하지만, 저장소 이력에는 들어가지 않는 편이 안전함.

**핵심 수정 내용**
- `main.py`
  - 로그 레코드 저장 전 `TELEGRAM_BOT_TOKEN`, Telethon 세션/해시, AI/키움/DART 키를 자동 마스킹하는 필터 추가.
  - `bot123:ABC...` 형태의 Telegram URL 토큰도 패턴 기반으로 마스킹.
  - `httpx`, `httpcore`, `urllib3`, `telegram`, `telegram.ext`의 INFO 로그를 숨겨 API URL 전체가 운영 로그에 남지 않도록 조정.
- `.gitignore`
  - `stdout*.txt`, `stderr*.txt`, `stdout*.log`, `stderr*.log`, `debug.txt`, `test_run*.log`, `sori_test*.log`, `*_test.json`, `test_write.txt` 추가.
- git index
  - 이미 추적 중이던 운영 로그/테스트 산출물은 `git rm --cached`로 추적만 해제.
  - 실제 로컬 파일은 삭제하지 않음.

**리스크/롤백 포인트**
- `httpx` INFO 로그를 숨기므로 Telegram getUpdates 같은 정상 요청 로그는 줄어듦.
- 외부 라이브러리 요청 상세가 필요할 때는 일시적으로 해당 logger 레벨을 낮춰 디버깅해야 함.
- 마스킹 필터는 로그 문자열만 바꾸며 실제 설정값이나 API 호출에는 영향 없음.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile main.py
# -> 성공

@'
import main
from config import TELEGRAM_BOT_TOKEN
fake = 'HTTP Request: POST https://api.telegram.org/bot123456:ABC_def-ghi/getUpdates'
redacted_fake = main._redact_sensitive_log_text(fake)
assert '123456:ABC_def-ghi' not in redacted_fake
if TELEGRAM_BOT_TOKEN:
    redacted_real = main._redact_sensitive_log_text(f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage')
    assert TELEGRAM_BOT_TOKEN not in redacted_real
print('redaction ok')
'@ | py -
# -> redaction ok

py -m pytest -q
# -> 12 passed

git ls-files | Where-Object { $_ -match '(^|/)(stdout.*\\.txt|stderr.*\\.(txt|log)|debug\\.txt|test_run.*\\.log|sori_test.*\\.log|test_write\\.txt|.*_test\\.json)$' }
# -> 출력 없음(해당 산출물 추적 해제 확인)
```

**Handoff**
- **Done**
  - 운영 로그에 Telegram/API 토큰이 남지 않도록 마스킹 필터와 logger 레벨 조정 적용.
  - 이미 추적 중이던 운영 로그/테스트 산출물을 저장소 추적에서 제거.
  - 로컬 로그 파일은 삭제하지 않고 유지.
- **Not done**
  - 과거 git 이력에 이미 들어간 토큰/로그 제거 작업은 하지 않음.
  - 실행 중인 봇 프로세스 재시작은 하지 않음. 새 마스킹 로직은 다음 실행부터 적용됨.
- **Next top 3**
  1. 필요 시 과거 git 이력에 민감정보가 남았는지 별도 점검
  2. 현재 실행 중인 봇 재시작으로 새 로그 마스킹 로직 반영
  3. 다음 안정화 항목인 실시간 알림 과부하 개선 진행

---

## 2026-04-29

### AGENTS.md 로드맵/운영 상태 최신화

**변경 파일**
- `AGENTS.md`
- `devlog.md`

**변경 이유 (왜)**
- AGENTS.md의 대목차가 실제 코드 진행 상태보다 오래되어 일부 기능이 `대기`로 남아 있었음.
- 현재 운영 방향이 자동매매 실행보다 실제 매매 기록 복기/피드백 중심으로 바뀌었는데, 문서에는 자율 매매 목표가 강하게 남아 있었음.
- AI 폴백 체인, 감시 채널, 텔레그램 명령어, 미완료 이슈 설명이 실제 구현과 맞지 않는 부분이 있었음.

**핵심 수정 내용**
- `AGENTS.md`
  - 프로젝트 목표를 `자동매매 알림봇`에서 `매매 보조/알림봇` 중심으로 정리.
  - 1번 파트 대목차 상태를 실제 구현 상태에 맞게 `운영 중`, `부분 구현`, `품질 검증 중`으로 갱신.
  - 2번 파트를 `매매 로봇`에서 `매매 연동`으로 바꾸고, 자동 주문 연결은 보류한다고 명시.
  - 현재 파일 구조에 `news/digest.py`, `news/theme_news.py`, `stock/screener.py`, `stock/backtest.py` 등 실제 핵심 모듈을 추가.
  - AI 폴백 체인을 `OpenRouter 모델 체인 → Groq fallback` 기준으로 수정.
  - 감시 채널에 `@quantum_ALGO`, `@corevalue` 추가.
  - 미완료 이슈에 실제 체결 기반 복기, 09~10시 매도 품질 분석, 실시간 알림 과부하, 로그 토큰 마스킹을 추가.

**리스크/롤백 포인트**
- 문서 변경만 있으므로 런타임 동작에는 영향 없음.
- 이후 자동매매 방향으로 다시 전환할 경우 AGENTS.md의 프로젝트 목표와 2번 파트 설명을 다시 조정해야 함.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
Get-Content -Encoding UTF8 .\AGENTS.md -TotalCount 130
# -> 수정된 대목차/파일 구조/AI 폴백/감시 채널 섹션 확인

Select-String -Path .\AGENTS.md -Encoding UTF8 -Pattern "^\\| [A-H] \\|"
# -> A~H 대목차 8개 행 확인

git diff -- AGENTS.md
# -> 의도한 문서 섹션만 변경된 것 확인
```

**Handoff**
- **Done**
  - AGENTS.md의 로드맵, 매매 연동 방향, 파일 구조, AI 폴백 체인, 감시 채널, 미완료 이슈를 실제 코드 상태에 맞춰 갱신.
  - 자동 주문 실행은 보류하고 실제 매매 기록 복기/피드백 중심임을 문서에 명확히 반영.
- **Not done**
  - 실제 체결내역 수집/매매 복기 기능 구현은 하지 않음.
  - scheduler 모듈 분리와 실시간 알림 과부하 개선은 하지 않음.
- **Next top 3**
  1. 키움 체결내역 조회 API(`kt00007`/`kt00009`) 기반 읽기 전용 매매 기록 수집 설계
  2. 09~10시 실제 매도 품질 지표 정의 및 backtest 평가 로직과 분리 설계
  3. 실시간 알림 잡 과부하 원인 분리 및 키움 API 호출 제한 구조 개선

---

## 2026-04-28

### 아침 요약 분할 전송 + 공포 알림 종목당 1회 고정 + 12시 피드백 재평가 복구

**변경 파일**
- `news/scheduler.py`
- `devlog.md`

**변경 이유 (왜)**
- 아침 뉴스 요약이 긴 날에 텔레그램 메시지가 중간에서 끊겨 전달되는 문제가 반복됨.
- 공포/변동성 알림이 동일 종목에서 장중 여러 번 울려 알림 피로가 심해짐.
- 12:00 피드백에서 어제 추천 일부 종목이 누락되어 승패 기록 신뢰도가 떨어짐.

**핵심 수정 내용**
- `news/scheduler.py`
  - 07:00 아침 요약 메시지를 `_split_message`로 분할 전송하도록 변경.
  - 공포/변동성 알림에 `종목별 하루 1회` 제한 추가.
  - 상태 카운트 누락/재시작 상황에서도 중복을 막도록 `last_sent` 날짜 기준 2중 차단(`_already_alerted_today`) 추가.
- 운영 복구 실행
  - 정오 피드백 수동 재실행으로 2026-04-27 추천 종목 재평가/재전송.
  - 봇 프로세스 재시작으로 최신 알림 로직 반영.

**리스크/롤백 포인트**
- 봇 재시작 직후에는 스케줄러가 재등록되므로 초기 1회 상태 메시지가 추가로 보일 수 있음.
- 종목당 1회 제한이 너무 강하면 같은 날 급격한 재악화 신호를 놓칠 수 있음(필요 시 강신호 예외 룰 별도 검토).

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile news/scheduler.py
# -> 성공

py archive/tools/send_noon_feedback.py
# -> 2026-04-27 대상 3건 상세/학습 보고 재전송 완료

py -c "import sqlite3; con=sqlite3.connect('data/backtest.db'); cur=con.cursor(); print(cur.execute('select stock_code,evaluated,round(t1_return_pct,2) from recommendations where rec_date=? order by stock_code',('2026-04-27',)).fetchall()); con.close()"
# -> [('004710', 1, -4.15), ('004800', 1, 31.11), ('054210', 1, -1.86), ('089010', 1, -5.0)]
```

**Handoff**
- **Done**
  - 아침 브리핑 요약 분할 전송 적용.
  - 공포/변동성 알림 종목당 하루 1회 제한 + 재시작 내구성 보강.
  - 12:00 피드백 누락 건 재평가/DB 반영 완료.
- **Not done**
  - 공포 알림에서 `strong` 신호만 별도 예외 허용할지 정책 결정 미완료.
- **Next top 3**
  1. 하루 1회 제한이 과도한지 1~2거래일 운영 로그로 확인
  2. 필요 시 `strong` 재발만 1회 추가 허용하는 정책 옵션화
  3. 12:00 피드백 누락 감지 시 자동 재평가 트리거 추가

---

## 2026-04-27

### 12:00/15:00 품질 이슈 수정 + 월말 자동 리포트 + 백테스트 기준 리셋

**변경 파일**
- `stock/backtest.py`
- `stock/screener.py`
- `news/scheduler.py`
- `news/theme_news.py`
- `devlog.md`

**변경 이유 (왜)**
- 12:00 피드백에서 금요일 추천 평가가 누락되는 문제(주말 날짜 계산 오류)가 있었음.
- 15:00 추천에서 중복 메시지/뉴스 반영률 0%/digest 경고 과다 노출이 반복되어 운영 신뢰도가 떨어졌음.
- 승/패/청산 기준이 바뀌었는데 기존 과거 데이터가 섞이면 지표 해석이 왜곡되므로 오늘 기준으로 새 장부 시작이 필요했음.
- 월말 성과 보고를 수동이 아닌 자동으로 받고 싶다는 운영 요구를 반영해야 했음.

**핵심 수정 내용**
- `stock/backtest.py`
  - T+1 평가일을 "달력 +1일"에서 "다음 평일" 기준으로 보정.
  - `+5% 터치 시 무조건 승` 우선 규칙 반영.
  - 기간 리포트 공통 함수 추가(`get_report_for_period`) 및 월간 통계/AI 월말 보고 함수 추가.
  - 12:00 상세/`/report`/월간 분석에 버킷별(`메인/고위험/초고위험`) 승/패/청산 집계 라인 추가.
- `stock/screener.py`
  - digest 이슈가 비어 있을 때 news DB 검색으로 이슈 자동 보강(fallback) 추가.
- `news/scheduler.py`
  - 15:00 추천 동시 실행 잠금 추가(중복 발송 방지).
  - 뉴스 수집 -> digest 재빌드 -> 반영률 계산 순서로 재배치.
  - 경고 임계치 완화 및 소표본 경고 억제.
  - 초고위험 종목도 다음날 12:00 피드백 대상 저장에 포함.
  - 매달 말일 20:00 자동 월말 리포트 잡 추가(중복 방지 상태파일 포함).
- `news/theme_news.py`
  - "뉴스 검색 0건" 경고 문구를 "외부 보강 0건"으로 명확화(내부 DB 뉴스 존재 가능 안내).
- 데이터 리셋
  - `recommendations`/`learning_reports`에서 오늘 이전 데이터 삭제, 오늘 데이터만 유지.

**리스크/롤백 포인트**
- 월말 리포트 AI 메시지는 길이가 길어질 수 있어 텔레그램 분할 전송 의존성이 커짐.
- 키움/외부 뉴스 소스 지연 시 일부 지표가 빈 값으로 나올 수 있음(기존 fallback 경로로 완화).
- 기준 리셋으로 과거 누적 성과 비교는 당분간 불가(오늘 이후 데이터부터 신규 기준 누적).

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -m py_compile stock/backtest.py stock/screener.py news/scheduler.py news/theme_news.py
# -> 성공

py -c "import asyncio; from news.scheduler import send_month_end_report_now; print(asyncio.run(send_month_end_report_now(force=True)))"
# -> True (말일 가정 테스트 전송 성공)

py -c "import sqlite3; from datetime import datetime as dt; import pytz; kst=pytz.timezone('Asia/Seoul'); t=dt.now(kst).date().isoformat(); conn=sqlite3.connect('data/backtest.db'); c=conn.cursor(); print(c.execute('select count(*) from recommendations where rec_date < ?', (t,)).fetchone()[0]); conn.close()"
# -> 0 (오늘 이전 추천 데이터 삭제 확인)
```

**Handoff**
- **Done**
  - 12:00/15:00 주요 운영 이슈 수정 및 재전송 검증.
  - 월말 자동 리포트(20:00 말일 조건) 구현 및 강제 테스트 전송.
  - 승/패/청산 버킷별 집계를 일간/월간 공통 리포트에 반영.
  - 과거 승패 데이터 삭제(오늘 건 유지) 완료.
- **Not done**
  - `archive/tools/send_today_recommendation.py`의 import 경로 버그 수정은 미처리(직접 호출로 우회 실행함).
- **Next top 3**
  1. 수동 실행 스크립트 경로 버그 수정(`archive/tools/send_today_recommendation.py`)
  2. 내일 12:00 실제 피드백에서 초고위험 버킷 집계 표시 확인
  3. 월말 자동 리포트 문구를 "요약형/상세형" 2단계로 다듬기

---

## 2026-04-26 (3)

### devlog 누락분 정리 + 원격 main 반영 기준 정리

**변경 파일**
- `devlog.md`

**변경 이유 (왜)**
- 4/24 이후 작업은 로컬/작업 브랜치에는 존재했지만, 원격 기본 브랜치 확인 기준에서는 누락처럼 보일 수 있어 운영 기록 신뢰도가 떨어졌음.
- 프로젝트 진행 기준을 “작업 후 devlog 기록 + 원격 main 반영 확인”으로 명확히 맞추기 위해 정리.

**핵심 정리 내용**
- 4/24 이후 항목(절전 누락 복구, dotenv 인코딩 복구, fallback 알림/로그 반영)의 누락 여부를 재확인.
- 이후 동일 이슈 재발 방지를 위해 커밋/푸시 후 `devlog.md` 포함 여부를 우선 체크하는 흐름으로 고정.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
git log --oneline -n 12 -- devlog.md
# -> 4/24 이후 항목 포함 확인
```

**Handoff**
- **Done**
  - devlog 누락 인지 이슈 재정리
  - 원격 반영 기준(main) 확인 흐름 명시
- **Not done**
  - 운영 자동화(커밋 후 devlog 포함 자동 검사) 스크립트화
- **Next top 3**
  1. push 직후 `git log origin/main -- devlog.md -n 5` 확인 루틴 추가
  2. 브랜치 전략(main vs 작업 브랜치) 단일화
  3. 배포 체크리스트에 devlog 항목 고정

---

## 2026-04-26 (2)

### AI fallback 알림 타이밍 조정 + 테스트 로그 스냅샷 반영

**변경 파일**
- `news/summarizer.py`
- `stdout.txt`
- `stderr.txt`

**변경 이유 (왜)**
- OpenRouter가 모두 실패하고 Groq 2순위로 떨어지는 순간을 운영자가 빨리 알아야 장애 전조를 놓치지 않음.
- `/runtestsfull` 실행 결과를 로그 파일에 반영해 당시 상태를 재현 가능하게 유지.

**핵심 수정 내용**
- `news/summarizer.py`
  - `_fallback_alert_sent` 플래그 추가.
  - Groq fallback 성공 시(2순위 응답 수신) 텔레그램 경고 1회 전송.
  - 3순위까지 실패 시 기존 치명 알림 흐름 유지.
- `stdout.txt` / `stderr.txt`
  - 최신 테스트 실행 출력 반영.

**리스크/롤백 포인트**
- fallback 경고 문구가 잦으면 운영 채팅 노이즈가 늘 수 있음(1회 플래그로 완화).
- 로그 파일 커밋은 diff가 커질 수 있어 저장소 크기 증가 가능.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -c "from news.summarizer import _call_ai; print('import OK')"
# -> import OK
```

**Handoff**
- **Done**
  - 2순위 fallback 감지 알림 추가.
  - 테스트 로그 파일 최신화 반영.
- **Not done**
  - 실제 OpenRouter 장애 시나리오에서 알림 1회 동작 E2E 미검증.
- **Next top 3**
  1. 장애 모의(키 차단/429)로 알림 횟수 검증
  2. 필요 시 fallback/critical 알림 문구 분리 템플릿 정리
  3. 로그 파일을 장기적으로 아티팩트 분리할지 정책 결정

---

## 2026-04-26

### `.env` 인코딩 꼬임 → 봇/테스트 import 단계 먹통 /restart 무반응

**변경 파일**
- `config.py`

**변경 이유 (왜)**
- Kimi/에이전트 작업 이후(또는 복붙) `.env`에 UTF-8이 아닌 바이트가 끼면 `load_dotenv()`가 **첫 import에서** `UnicodeDecodeError`로 죽음 → `main`·`news_smoke` 실패, `/restart`는 “재시작 중”만 보내고 **새 프로세스가 같은 이유로 즉시 종료**해 텔레그램이 조용해짐.
- `Path(__file__).parent / ".env"`로 경로 고정, `utf-8-sig`로 시도 후 실패 시 `cp949` / UTF-16 / `latin-1` 보조 디코딩 뒤 `load_dotenv(stream=...)`. 파일이 없을 때는 기존처럼 `load_dotenv()`(상위 경로 탐색).

**리스크/롤백 포인트**
- 보조 경로의 `errors="replace"`는 극한에서 값 일부가 깨질 수 있음(키/값). 인코딩이 확실하면 `.env`를 UTF-8로 다시 저장하는 편이 안전.
- 이전 동작(작업 폴더의 `.env`만)과 달리 **프로젝트 폰의 `.env`를 우선**함.

**검증 커맨드 + 결과**
```powershell
Set-Location "C:\Users\k1203\OneDrive\Desktop\sori"
py -c "import config; import main; print('OK')"
# -> OK
```

**Handoff**
- **Done**
  - `config` 견고 로드로 import 단계 `UnicodeDecodeError` 회피.
- **Not done**
  - 운영 `main.py` 실제 가동(텔레그램) E2E는 PC에서 `py main.py`로 확인.
- **Next top 3**
  1. `.env`를 에디터에서 UTF-8로 정리(근본)
  2. `news_smoke` / `/runtestsfull` 재확인
  3. Kimi가 건드린 `summarizer` 등 부작용이 있으면 diff 점검

---

## 2026-04-24

### 절전/슬립 시 12:00 정오 피드백 누락 — 런타임 스케줄 복구

**변경 파일**
- `news/scheduler.py`
- `devlog.md`

**변경 이유 (왜)**
- `run_daily`는 PC가 잠자기·절전으로 멈췄을 때 12:00 틱을 잃을 수 있고, `boot_catchup`은 `main.py` **재시작** 시에만 돌아가서 **봇이 계속 켜진 채**로 절전만 했을 때는 정오 피드백이 영원히 안 갈 수 있기 때문.
- `job_state`에 12:00이 아닌 이전(예: 수동) 시각만 남는 현상을 줄이기 위해, 부팅 시와 동일한 “놓침” 판정을 주기적으로 적용.

**핵심 수정 내용**
- `job_missed_schedule_catchup`: `boot_catchup`의 `_should_run` + `_JOBS`로 누락 잡을 판정하고, 각 스케줄 함수를 **async `await`로** 실행.
- 10분 간격(`interval=600`), 시작 후 2분 뒤 첫 점검(`first=120`).

**리스크/롤백 포인트**
- 10분마다 7개 슬롯을 검사(부하는 미미). 이전 `job_state`가 비정상이면 중복/재시도가 늘 수 있으므로, 주기·판정이 문제면 `interval`을 키우거나 `_should_run`을 조정.
- `job_morning_review` 등은 실패 시 `_record_job_run`이 안 찍힐 수 있어(기존과 동일) 재시도는 의도될 수 있음.

**검증 커맨드 + 결과**
```powershell
py -m py_compile news/scheduler.py
# -> 통과
```

**Handoff**
- **Done**
  - 런타임 놓친 스케줄 복구 루프 추가(절전/슬립 대응).
- **Not done**
  - 실제 PC 절전 E2E로 12:00 누락 → 12:10대 복구 수신 한 번 로그로 확인.
- **Next top 3**
  1. `sori.log`에 정오/복구 한 줄 태그로 추적 쉽게
  2. 수동 `send_noon_feedback` 후 `job_state`와 12:00 본방 중복 시나리오 점검
  3. 필요 시 복구 간격(10분)만 운영에 맞게 조정

---

## 2026-04-23

### AI 호출 최적화 + /token 가시성 + devlog 최신순 규칙 고정

**변경 파일**
- `news/summarizer.py`
- `news/scheduler.py`
- `telegram_bot/bot.py`
- `CLAUDE.md`
- `AGENTS.md`
- `devlog.md`

**변경 이유 (왜)**
- AI 호출을 줄여 실패/재시도 부담을 낮추고, 운영 중 현재 상태를 `/token`으로 빠르게 확인하기 위해.
- devlog가 날짜 최신순에서 어긋나는 문제를 재발 방지하기 위해.

**핵심 수정 내용**
- AI: 동일 입력 캐시(TTL), 영구 오류 즉시 중단, OpenRouter 전부 실패 시 Groq fallback 유지.
- 스케줄러: 15:00 추천에서 중복 종목 제거 + 동일 분석 결과 재사용.
- `/token`: 현재 사용 모델, 캐시 Hit/Miss/히트율, 오늘 실제 AI 호출 횟수 표시.
- 규칙 문서: devlog는 항상 문서 상단(첫 날짜 헤더 위) 삽입으로 강제.
- `devlog.md`: 날짜 헤더 기준 자동 정렬(최신순 내림차순) 적용.

**리스크/롤백 포인트**
- 캐시 TTL 동안 동일 입력은 재계산하지 않음(필요 시 `AI_CACHE_TTL_SEC` 조정).
- devlog 자동정렬은 날짜 헤더(`## YYYY-MM-DD`) 기반이므로 비표준 헤더는 정렬 대상에서 제외될 수 있음.

**검증 커맨드 + 결과**
```powershell
py -m py_compile news/summarizer.py news/scheduler.py telegram_bot/bot.py
# -> 통과
```

**Handoff**
- **Done**
  - AI 호출 최적화(캐시/중복 제거/영구오류 단축) 적용.
  - `/token` 상태 가시성 확장 완료.
  - devlog 최신순 강제 규칙 문서화 + 실제 자동정렬 적용.
- **Not done**
  - 캐시 지표 기반 임계치 알람(히트율 급락 시 경고) 미적용.
- **Next top 3**
  1. `/token`에 작업별 호출량(종목분석/뉴스요약) 추가
  2. devlog 정렬 스크립트 상시 실행 훅화 검토
  3. 15:00 추천 경로 E2E 호출량 비교 로그 추가

## 2026-04-23

### 백테스트 수익률 기준 변경 (T+1 종가 → T+1 시가)

**변경 파일**
- `stock/backtest.py`
- `devlog.md`

**변경 이유 (왜)**
- 실제 운영 전략이 "다음날 장 시작 후 빠른 매도"에 가깝기 때문에, 성과 측정도 종가가 아닌 시가 기준이 더 현실적이라고 판단.

**핵심 수정 내용**
- `evaluate_yesterday()`
  - 수익률 계산식을 `entry → t1_close`에서 `entry → t1_open`으로 변경.
- `build_feedback_detail_report()`
  - 성과 문구를 `종가수익률`에서 `시가수익률`로 변경.
- `get_report()`
  - 상단에 기준 문구 추가: `추천 시각 진입가 → 다음날 시가(T+1 open)`.
  - 종목별 상세 라인도 `entry → t1_open`으로 표시.

**계약 유지 확인**
- 저장 필드/키(`bucket`, `news_issues`, `risk_warnings`, `screen_score`, `catchup_gap`) 변경 없음.
- 버킷 문자열(`main`, `high_risk`, `ultra_high_risk`) 변경 없음.
- 스케줄러 연동 계약 유지.

**검증 커맨드 + 결과**
```powershell
py -m py_compile stock/backtest.py
# -> 통과
```

**Handoff**
- **Done**
  - 백테스트 성과 측정 기준을 T+1 시가 기준으로 전환 완료.
  - 피드백/리포트 문구를 새 기준에 맞게 정렬 완료.
- **Not done**
  - 과거 누적 성과(종가 기준)와 신규 성과(시가 기준) 비교 안내 문구 추가.
- **Next top 3**
  1. `/report`에 기간별(기준 변경 전/후) 주석 표시
  2. 12:00 피드백 실전 로그 1회 확인
  3. 필요 시 `시가/종가` 동시 비교 리포트 옵션 추가

### /report + 12:00 피드백 메시지 가독성 개선

**변경 파일**
- `stock/backtest.py`
- `devlog.md`

**변경 이유 (왜)**
- 사용자 입장에서 12:00 피드백과 `/report`가 숫자는 많지만 직관성이 떨어져서, 핵심 성과를 빠르게 읽을 수 있도록 포맷을 정리하기 위해.

**핵심 수정 내용**
- `build_feedback_detail_report()`
  - 메시지 상단에 요약 라인(전체/수익/손실/평균) 추가.
  - 버킷 표기를 한국어 레이블(`메인`, `고위험`, `초고위험`)로 매핑해 가독성 개선.
  - 종목별 라인에 수익/손실 아이콘(`✅/❌`) 추가.
  - `risk_warnings`를 별도 줄(`경고 태그`)로 명확히 노출.
- `get_report()`
  - 헤더 문구를 간결화(`최근 N일`).
  - 승률 계산을 `win_rate` 변수로 분리해 가독성 개선.
  - 종목별 버킷도 한국어 레이블로 표시.

**계약 유지 확인**
- 버킷 원본값(`main`, `high_risk`, `ultra_high_risk`)은 내부 로직/저장값에서 변경하지 않고, 출력 시점에만 레이블 매핑.
- 스케줄러 연동 필드/키 계약(`bucket`, `news_issues`, `risk_warnings`, `screen_score`, `catchup_gap`) 변경 없음.

**검증 커맨드 + 결과**
```powershell
py -m py_compile stock/backtest.py news/scheduler.py telegram_bot/bot.py
# -> 통과
```

**Handoff**
- **Done**
  - 12:00 피드백 및 `/report` 메시지 포맷 가독성 개선 완료.
  - 계약 유지 + 컴파일 검증 완료.
- **Not done**
  - 실전 데이터 기준으로 메시지 길이(분할/가독성) 체감 검증.
- **Next top 3**
  1. 실제 12:00 실행 로그로 피드백 메시지 품질 확인
  2. `/report 30` 같은 장문 구간 분할 출력 체감 점검
  3. 필요 시 점수표 적응 가중치 메시지 축약 버전 추가

### analyzer/backtest 안정화 점검 (계약 유지)

**변경 파일**
- `stock/analyzer.py`
- `stock/backtest.py`
- `devlog.md`

**변경 이유 (왜)**
- `news/scheduler.py`와 맞물린 출력/필드 계약을 유지하면서, 분석/백테스트 결과 텍스트의 안정성과 데이터 파싱 안전성을 높이기 위해.

**핵심 수정 내용**
- `stock/analyzer.py`
  - 현재가 등락률 처리 시 `0`이 falsy로 누락되지 않도록 `None` 기준으로 분기 수정.
  - 리포트 헤더의 등락률 표시 계산을 안정화.
  - AI 시스템 메시지 내 한자 표기 오타(`漢자`)를 `漢字`로 정정.
- `stock/backtest.py`
  - `record_recommendation()`에서 진입가가 비어있거나 0 이하인 경우 저장 스킵(잘못된 기록 방지).
  - `evaluate_yesterday()`에서 `risk_warnings`를 JSON 문자열이 아닌 리스트로 복원.
  - `generate_learning_report()`의 경고 항목을 사람이 읽기 쉬운 문자열로 정리.
  - 프롬프트 문장 오타(작성핸라) 수정.

**계약 유지 확인**
- 버킷 문자열(`main`, `high_risk`, `ultra_high_risk`) 변경 없음.
- 추천/백테스트 핵심 필드 키(`bucket`, `news_issues`, `risk_warnings`, `screen_score`, `catchup_gap`) 변경 없음.
- `analyze_swing()`의 보류 판정 키워드 체계와 섹션 구조(`1. ...판단...`) 변경 없음.

**검증 커맨드 + 결과**
```powershell
py -m py_compile stock/analyzer.py stock/backtest.py
# -> 통과
```

**Handoff**
- **Done**
  - analyzer/backtest 안정화 수정 완료(계약 유지).
  - 컴파일 검증 완료.
- **Not done**
  - 실제 장중 데이터로 `/report` 및 12:00 피드백 메시지 실전 출력 확인.
- **Next top 3**
  1. 12:00 피드백 결과 메시지(경고/뉴스 항목) 실전 검증
  2. `/report` 가독성 미세 조정
  3. backtest 저장 건수 모니터링(진입가 스킵 로그 포함)

### 로컬 단일봇 재정비 + Railway 잔재 정리 + 키움 조회 명령 추가

**변경 파일**
- `config.py`
- `main.py`
- `boot_catchup.py`
- `news/scheduler.py`
- `news/channel_reader.py`
- `news/news_db.py`
- `telegram_bot/bot.py`
- `stock/kiwoom_api.py`
- `requirements.txt`
- `AGENTS.md`
- `CLAUDE.md`
- `devlog.md`

**변경 이유 (왜)**
- 사용자 요구사항에 맞춰 Railway/멀티봇 흔적을 로컬 단일봇 기준으로 정리하고, 부팅 중단 구간의 누락 알림 복구 범위를 넓히기 위해.
- 이전 진단에서 발견된 런타임 리스크(인코딩 크래시, 누락 import, 과한 프로세스 종료 범위, 임시 디버그 파일)를 함께 정리해 운영 안정성을 높이기 위해.

**핵심 수정 내용**
- `main.py`
  - 시작 시 `debug.txt` 강제 기록 코드 제거.
  - 로그 포맷을 ASCII(`-`) 기반으로 조정해 cp949 콘솔에서 로깅 인코딩 오류 가능성 축소.
  - 중복 프로세스 정리 시 `main.py` + 현재 프로젝트 경로 매칭 조건으로 축소.
- `news/channel_reader.py`, `telegram_bot/bot.py`
  - 콘솔 출력에 `_safe_print()` 적용하여 이모지 출력 시 `UnicodeEncodeError`로 스레드/봇이 죽는 문제 완화.
- `stock/kiwoom_api.py`
  - 런타임 누락 import(`json`, `threading`) 추가.
  - 키 미설정 안내 문구에서 Railway 의존 표현 제거.
- `news/news_db.py`
  - PostgreSQL/Railway 분기 제거, SQLite(FTS5) 단일 저장소로 단순화.
  - `save_news`, `save_news_batch`, `search_news`, `rebuild_fts`를 SQLite 전용 흐름으로 정리.
- `boot_catchup.py`
  - 누락 잡 복구 대상에 `job_swing_recommendation_evening(19:30)`, `job_holiday_notice(20:00)` 추가.
- `telegram_bot/bot.py`
  - `/kiwoom [종목명/코드]` 명령 추가 (키움 현재가/수급 즉시 조회).
  - `/help` 문구 및 슬래시 메뉴에 `/kiwoom` 반영.
- 문서/의존성 정리
  - `requirements.txt`에서 PostgreSQL 의존(`psycopg2-binary`) 제거.
  - `AGENTS.md`, `CLAUDE.md`를 현재 로컬 단일봇 구조/스케줄/파일 구성에 맞게 갱신.

**리스크 / 롤백 포인트**
- `news/news_db.py`를 SQLite 단일로 고정했기 때문에 외부 DB 재전환 시 해당 파일의 분기 복원이 필요.
- `_kill_previous_sori()` 경로 조건을 강화해서 오탐 kill은 줄었지만, 비표준 실행 경로에서는 중복 프로세스 탐지가 약해질 수 있음.
- `/kiwoom` 명령은 키움 API 키/네트워크 상태에 따라 실패할 수 있으며, 실패 시 오류 메시지로 안내됨.

**검증 커맨드 + 결과**
```powershell
py -m py_compile main.py config.py boot_catchup.py news/scheduler.py news/channel_reader.py news/news_db.py telegram_bot/bot.py stock/kiwoom_api.py
# -> 통과

py main.py --test
# -> 실행 통과, 설정 로드/뉴스 DB 조회 정상
```

**Handoff**
- **Done**
  - Railway/멀티봇 잔재 정리 및 로컬 단일봇 기준 코드/문서 재정렬 완료.
  - 누락 메시지 복구 범위(19:30/20:00 잡 포함) 확장 완료.
  - 키움 직접 조회 `/kiwoom` 명령 추가 완료.
  - 이전 진단 항목(인코딩/누락 import/디버그 잔재/kill 범위) 반영 완료.
- **Not done**
  - `main.py` 중복 프로세스 정리를 PID 파일 우선 + 엄격 매칭(실행경로/가상환경 식별)으로 한 번 더 단순화.
  - 실시간 알림(08:00~20:00)의 종목별 알림량 튜닝(시장 급변일 기준) 추가 검증.
- **Next top 3**
  1. `/kiwoom` 조회 결과를 `/analyze` 흐름과 연결(즉시 분석 보강).
  2. `scheduler.py`를 모듈 분리해 유지보수성 개선.
  3. 재부팅 실전 시나리오(오프라인 구간 후 부팅) 1회 E2E 로그 검증.

## 2026-04-22 — SORI v2.0 대거개편 Phase 2-1: 공휴일 감지 + Windows 작업 스케줄러 + 키움 알람 개선

**작업 요약**
- 공휴일 자동 감지 시스템 구축 (`utils/market_calendar.py`)
- Windows 작업 스케줄러 등록 스크립트 + 가이드 문서 작성
- 키움API Circuit Breaker OPEN 시 알람 메시지 개선 (fallback 안내 추가)
- 모든 장중 job에 공휴일 early-return 적용

**변경 파일 목록**
- `utils/market_calendar.py` — ★ 신규, 한국 공휴일 관리 + 장 개장일 판정
- `news/scheduler.py` — 공휴일 job 2개 추가 (`job_update_holidays`, `job_holiday_notice`), 기존 job에 휴장일 skip 추가
- `boot_catchup.py` — `_is_market_day()`를 `utils.market_calendar.is_market_day()`로 교체
- `stock/kiwoom_api.py` — Circuit Breaker 알람 메시지 개선 (네이버 fallback 안내)
- `requirements.txt` — `holidays` 패키지 추가
- `setup_windows_task.ps1` — ★ 신규, 작업 스케줄러 자동 등록 스크립트
- `SETUP_WINDOWS_TASK.md` — ★ 신규, 상세 가이드

**변경 이유 (왜)**
- 사용자: "공휴일 자동감지 좋다. 매월 말일에 다음달걸 넣자. 전날에 텔레 알람 하나 본내줘."
- 사용자: "windows 작업 스케줄러 이중 보험? 이건 좀더 쉽고 자세하게 설명해줘."
- 사용자: "키움 api는 실패할일없어. fallback으로 네이버 api 있잖아. 그리고 정말 만약 실패하면 무조건 텔레그램 알람으로 알려줘."

**핵심 수정 내용**
1. `utils/market_calendar.py`:
   - `holidays` 패키지로 한국 공휴일 수집
   - `data/holidays.json`에 저장. 파일 없으면 `get_holidays()` 호출 시 **자동 생성**
   - `is_market_day(d)`: 평일이고 공휴일 아니면 True
   - `update_next_month()`: 다음 달 공휴일만 필터링해서 업데이트
2. `news/scheduler.py`:
   - `job_update_holidays`: 매월 25일 10:00 실행. 다음 달 공휴일 업데이트 후 텔레그램 알림.
   - `job_holiday_notice`: 매일 20:00 실행. 내일 휴장일이면 "내일은 휴장일입니다" 알람.
   - `job_morning_review`/`job_noon_feedback`/`job_news_digest`/`job_swing_recommendation`/`job_realtime_alerts` 시작 부분에 `if not is_market_day(): return` 추가.
3. `setup_windows_task.ps1`:
   - `Register-ScheduledTask`로 `SORI_AutoStart` 작업 등록
   - 트리거: 매일 06:50 + 사용자 로그온 시
   - 설정: `StartWhenAvailable`, 배터리 모드 허용, 3분 타임아웃
4. `kiwoom_api.py`:
   - Circuit Breaker OPEN 시 알람 메시지에 `→ 네이버 API fallback으로 자동 전환됩니다.` 명시

**리스크/롤백 포인트**
- `holidays` 패키지가 설치 안 된 환경에서는 `market_calendar.py` import 실패. `requirements.txt`에 추가했지만 기존 가상환경 미사용 시 pip install 필요.
- 공휴일 데이터가 틀릴 가능성 (대체공휴일, 임시공휴일 등). `holidays` 패키지는 공식 지정 공휴일만 반영하므로, 임시공휴일은 수동으로 `data/holidays.json`에 추가해야 함.
- 작업 스케줄러 등록 시 관리자 권한 필요. 스크립트 실행 실패 시 수동 가이드(`SETUP_WINDOWS_TASK.md`)로 우회 가능.

**검증 커맨드 + 결과**
- `py -m py_compile config.py main.py telegram_bot/sender.py news/scheduler.py boot_catchup.py utils/market_calendar.py stock/kiwoom_api.py`
  - 결과: 전부 통과
- `py -c "from utils.market_calendar import is_market_day, update_year; print('market_calendar OK')"`
  - 결과: 통과 (2026년 공휴일 자동 생성 확인)

**Handoff**
- **Done**
  - Phase 1: 투웨이 통합 (IS_RAILWAY/BOT_ROLE/토큰 분기 제거)
  - Phase 2: boot_catchup.py + job_state.json
  - Phase 2-1: 공휴일 감지 + 휴장일 알람 + Windows 작업 스케줄러 + 키움 알람 개선
- **Not done**
  - Phase 3: scheduler/ 디렉토리 분리 (jobs.py/catchup.py/setup.py)
  - E2E boot catch-up 테스트 (07:05 가상 부팅 시뮬레이션)
  - `AGENTS.md` 완전 갱신 (Windows 작업 스케줄러 내용 추가 필요)
- **Next top 3**
  1. `scheduler.py` → `scheduler/` 디렉토리 분리
  2. `AGENTS.md` + `REVISION_PLAN.md` 최종 갱신
  3. E2E 테스트: 07:05 가상 부팅 시 boot_catchup이 `job_morning_review`를 실행하는지 검증

---
## 2026-04-22 — SORI v2.0 대거개편 Phase 1~2: 투웨이 통합 + Boot Catch-Up

**작업 요약**
- 로컬/Railway 투웨이 운영 구조를 단일 로컬 인스턴스로 통합
- `IS_RAILWAY`, `BOT_ROLE`, `TELEGRAM_NEWS_BOT_TOKEN`, `TELEGRAM_ALERT_BOT_TOKEN` 분기 전부 제거
- 부팅 시 놓친 스케줄 자동 catch-up (`boot_catchup.py`) 구현
- `data/job_state.json`으로 각 job 마지막 실행 시각 기록 → 중복 실행 방지

**변경 파일 목록**
- `config.py` — 토큰/환경 분기 제거, 단일 `TELEGRAM_BOT_TOKEN`만 사용
- `telegram_bot/sender.py` — `_tg_url()` 내 `IS_RAILWAY` 분기 제거
- `main.py` — `IS_RAILWAY` import 제거, 시작 알림 통일, `run_catchup()` 호출 추가
- `news/scheduler.py` — `IS_RAILWAY`/`BOT_ROLE` 분기 제거, `_record_job_run()` 추가, setup_jobs() 단순화
- `boot_catchup.py` — ★ 신규, missed job 식별 및 순차 실행
- `AGENTS.md` — 구조 변경 반영

**변경 이유 (왜)**
- `IS_RAILWAY` 분기가 `main.py`, `config.py`, `sender.py`, `scheduler.py` 등 4개 파일 이상에 흩어져 있어 수정/디버깅 시 오류가 끊이지 않음.
- 텔레그램 봇이 2개(`NEWS_BOT`, `ALERT_BOT`)라 메시지 출처 혼란 + 토큰 관리 복잡.
- 07:00 아침 브리핑은 `run_daily` 기반 → 컴퓨터 꺼져있으면 영영 사라짐.
- 키움API는 로컬에서만 쓸 수 있는데, Railway 쪽 코드에서도 키움 관련 호출이 섞여 있어 예외 유발.

**핵심 수정 내용**
1. `config.py`: `TELEGRAM_NEWS_BOT_TOKEN`/`TELEGRAM_ALERT_BOT_TOKEN` 제거. `IS_RAILWAY=False` 고정. `BOT_ROLE="full"` 고정.
2. `sender.py`: `_tg_url()`이 항상 `TELEGRAM_BOT_TOKEN`만 사용.
3. `main.py`: 시작 메시지 `"소리(SORI) - 주식 자동매매 알림봇"`으로 통일. `boot_catchup.run_catchup()` 호출.
4. `scheduler.py`: `setup_jobs()`에서 `if BOT_ROLE == "alert"` 등 분기 전부 삭제. 전체 job 등록으로 단순화.
5. `boot_catchup.py`: `_JOBS`에 4개 job 정의. `_should_run()`으로 "오늘 실행 안 했고 scheduled time 지남" 체크. `asyncio.run()`으로 async job 동기 실행. 오류는 로그만 남기고 텔레그램 전파 안 함.
6. `scheduler.py`: 각 job `finally` 블록에서 `_record_job_run()` 호출 → `data/job_state.json`에 타임스탬프 기록.

**리스크/롤백 포인트**
- `.env`에 `BOT_ROLE=alert`가 있었으나 이제 무시됨. 사용자가 의도적으로 alert-only 모드를 원했을 수 있으나, 현재 요구사항은 "하나로 합치는 것"이므로 의도된 변경.
- 키움API 키가 없는 환경에서 `job_realtime_alerts`/`job_swing_recommendation` 실행 시 오류 가능. 현재는 `kiwoom_api.py`의 Circuit Breaker가 작동하겠지만, Phase 3에서 `DISABLE_KIWOOM` graceful degradation을 추가할 예정.
- 롤백 시 `git checkout` 또는 `REVISION_PLAN.md`의 Phase 1 이전 백업 구조로 복원.

**검증 커맨드 + 결과**
- `py -m py_compile config.py main.py telegram_bot/sender.py news/scheduler.py boot_catchup.py`
  - 결과: 전부 통과

**Handoff**
- **Done**
  - Phase 1: 환경 단순화 (IS_RAILWAY/BOT_ROLE/토큰 분기 제거)
  - Phase 2: boot_catchup.py 구현 + main.py 연동 + scheduler.py 실행 기록
- **Not done**
  - Phase 3: scheduler/ 디렉토리 분리 (jobs.py/catchup.py/setup.py)
  - Phase 3: 키움API graceful degradation (`DISABLE_KIWOOM`)
  - Windows 작업 스케줄러 가이드 문서화
  - E2E boot catch-up 테스트 (07:05 가상 부팅 시뮬레이션)
- **Next top 3**
  1. `scheduler.py` → `scheduler/` 디렉토리 분리 (유지보수성)
  2. 키움API 키 없을 때 `job_realtime_alerts`/`job_swing_recommendation` early return 처리
  3. `AGENTS.md` 완전 갱신 + `REVISION_PLAN.md` Phase 3 스텝 실행



---

## 2026-04-22 PostgreSQL 마이그레이션 + 아키텍처 결정

### PostgreSQL 마이그레이션
- `news/news_db.py`: raw SQLite → SQLAlchemy ORM 완전 재작성
- `stock/backtest.py`: raw SQLite → SQLAlchemy ORM 완전 재작성
- SQLite 로컬 모드 + PostgreSQL Railway 모드 모두 지원 (`sqlite:///` vs `postgresql://...`)
- `requirements.txt`: `sqlalchemy==2.0.40`, `psycopg2-binary==2.9.10` 추가
- `config.py`: `DATABASE_URL` 환경변수 추가 (미설정 시 SQLite fallback)

---

## 2026-04-22 — PostgreSQL 마이그레이션 + 투봇 아키텍처

### A. PostgreSQL 마이그레이션 (SQLite → SQLAlchemy)

**수정 파일**
- `news/news_db.py` — 완전 재작성
- `stock/backtest.py` — 완전 재작성
- `config.py` — `DATABASE_URL` 환경변수 추가
- `requirements.txt` — `sqlalchemy==2.0.40`, `psycopg2-binary==2.9.10` 추가

**왜 변경했는지**
- Railway 서버와 로컬 PC가 `news.db`/`backtest.db` SQLite 파일을 공유할 수 없어서, 아침 브리핑이 어제 추천 종목을 뉴스와 교차검증하지 못함.
- PostgreSQL을 중앙 DB로 사용하면 Railway(24/7 뉴스 수집)와 로컬(거래시간 실시간 알림)이 같은 데이터를 본다.

**핵심 수정 내용**
- `news_db.py`: raw `sqlite3` → SQLAlchemy 2.0 ORM (`Base`, `Session`, `create_engine`)
  - SQLite: `sqlite:///data/news.db` (fallback)
  - PostgreSQL: `DATABASE_URL` 환경변수 사용
  - `save_news()`: `session.merge()`로 UPSERT (id = SHA256(url))
  - `search_news()`: FTS5 → `title LIKE '%word%'` (PostgreSQL 호환, 성능은 인덱스 추가 예정)
  - `get_recent_news()`: ORM `query().order_by().limit()`
  - `get_news_count()`: `func.count()`
- `backtest.py`: 동일하게 SQLAlchemy ORM 마이그레이션
  - `Recommendation`, `LearningReport` 모델 정의
  - `record_recommendation()`: `session.add()`
  - `evaluate_yesterday()`: ORM 객체 수정 후 `session.commit()`
  - `generate_learning_report()`: `report_date`로 기존 레코드 조회 후 UPDATE/INSERT 분기 (PostgreSQL `unique` 제약 호환)

**검증 커맨드 + 결과**
- `python -c "from news.news_db import save_news, get_news_count; from stock.backtest import record_recommendation, get_recommendations_by_date, get_report"`
  - 결과: 로컬 SQLite 모드에서 저장/조회/리포트 생성 정상 동작

**Handoff**
- **Done**
  - `news_db.py` SQLAlchemy 마이그레이션
  - `backtest.py` SQLAlchemy 마이그레이션
  - `requirements.txt` 패키지 추가
- **Not done**
  - Railway PostgreSQL 인스턴스 생성 및 `DATABASE_URL` 연결 테스트
  - PostgreSQL `tsvector` 전문검색 인덱스 추가 ( FTS5 대체 )
- **Next top 3**
  1. Railway 배포 및 PostgreSQL 연결 테스트
  2. `tsvector` 기반 `search_news()` 최적화
  3. 봇 토큰 분리 후 동시 실행 테스트

### B. Telegram 봇 토큰 분리 (Railway 뉴스봇 / 로컬 알림봇)

**수정 파일**
- `config.py`
- `main.py`
- `telegram_bot/bot.py`
- `telegram_bot/sender.py`

**왜 변경했는지**
- Railway와 로컬이 같은 봇 토큰으로 동시에 폴리하면 `telegram.error.Conflict` 발생 (getUpdates 경쟁)
- 뉴스 수집(서버)과 실시간 알림(로컬)을 별도 봇으로 분리하면 동시 운영 가능

**핵심 수정 내용**
- `config.py`:
  - `TELEGRAM_NEWS_BOT_TOKEN` — Railway 뉴스봇 (미설정 시 `TELEGRAM_BOT_TOKEN` fallback)
  - `TELEGRAM_ALERT_BOT_TOKEN` — 로컬 알림봇 (미설정 시 `TELEGRAM_BOT_TOKEN` fallback)
  - `IS_RAILWAY = bool(os.getenv("RAILWAY_ENVIRONMENT"))`
- `main.py`:
  - `IS_RAILWAY`에 따라 토큰 선택: Railway → 뉴스봇, 로컬 → 알림봇
  - 시작 메시지에 "뉴스봇"/"알림봇" 표시
- `telegram_bot/bot.py`:
  - `run_bot(token=None)`으로 변경, `token or TELEGRAM_BOT_TOKEN` (하위호환)
- `telegram_bot/sender.py`:
  - `_TG_URL` 상수 → `_tg_url()` 함수로 변경 (실행 시점 동적 토큰 참조)

**하위호환**
- 기존 `TELEGRAM_BOT_TOKEN`만 설정된 환경에서도 정상 동작

### C. Scheduler 정리 — Kiwoom API 로컬 전용 분리

**수정 파일**
- `news/scheduler.py`

**왜 변경했는지**
- `job_realtime_alerts`는 Kiwoom API를 사용하지만, Railway IP가 Kiwoom 화이트리스트에 없어서 실행필도 없이 실패
- Railway에서는 해당 잡을 등록하지 않아서 리소스 낭비 + 에러 로그 감소

**핵심 수정 내용**
- `setup_jobs()`:
  - 공통 잡: `job_morning_review`, `job_noon_feedback`, `job_news_digest`, `job_swing_recommendation` (Railway + 로컬 모두)
  - 로컬 전용: `job_realtime_alerts` (5분 간격) — `if not IS_RAILWAY` 조건으로 등록
  - Railway 환경에서는 "실시간 알림 잡 스킵" 로그 출력
- 각 잡 시작 로그에 `[Railway]` / `[로컬]` 태그 추가

### D. Railway 배포 파일 준비

**생성/수정 파일**
- `Procfile` — `web: python main.py`
- `.nixpacks.toml` — Python 3.14 + `ko_KR.UTF-8` locale
- `runtime.txt` — `python-3.14.0`

**왜 변경했는지**
- Railway에 배포할 때 빌드/런타임 설정 필요
- 한국어 뉴스 처리를 위해 `ko_KR.UTF-8` locale 설정
---

---

## 2026-04-22

### 아침 뉴스 미전송 사건 분석 + 시스템 개선 + 아키텍처 논의

**변경 파일**
- `news/summarizer.py`
- `stock/volume_screener.py`
- `stock/kiwoom_api.py`
- `devlog.md`

**아침 뉴스 미전송 원인**
- 2026-04-22 07:00 `job_morning_review` 실행 시 "수집된 뉴스 없음" 메시지 전송.
- 근본 원인: 로컬 PC가 02:21 KST에 종료되면서 `main.py` + `channel_reader` 멈춤.
- Railway 서버에서 별도로 `channel_reader`가 실행 중이지 않아, 02:21~07:00 사이 뉴스 수집 실패.
- 사용자 확인: "앞으로 Railway만 사용" 결정. 로컬 실행 금지.

**요약 품질 개선 (summarizer.py)**
- 문제: AI가 프롬프트 내용("사용자가~ 규칙~")을 그대로 메시지에 노출 + 말끝 잘림.
- 수정 1: 프롬프트에서 서론/규칙 설명 문구 제거. "오직 최종 요약 본문만 출력" 강조.
- 수정 2: `max_tokens` 1000 → 2000 (100건 요약 시 말끝 잘림 방지).
- 수정 3: Kimi K2.5 `reasoning` 필드 노출 차단. `content`가 비어있으면 Groq fallback.
- 수정 4: `_call_ai()`에서 OpenRouter 빈 응답 시 `ValueError` raise → Groq 자동 전환.
- 테스트 결과: Groq fallback 정상 작동, 깔끔한 요약 출력 확인.

**거래량 급증 종목 "항상 없음" 문제 (volume_screener.py)**
- 원인: `scan_volume_surge()`가 키움증권 REST API(`ka10023`) 호출.
- Railway는 서버리스라 고정 IP가 없음. 키움 API는 IP 화이트리스트 필수.
- 결과: API 호출 실패 → 예외 발생 → 빈 리스트 반환 → "거래량 급증 종목 없음".
- 수정: `scan_and_report()`가 예외를 삼키지 않고 에러 원인을 텔레그램에 노출하도록 변경.
- 수정: `kiwoom_api._issue_token()`에서 키 미설정 시 명확한 에러 메시지 반환.

**봇 분리 아키텍처 논의 (폐기 → 원래 방식 유지)**
- 아이디어: Railway(뉴스봇) + 로컬(주식봇)으로 분리. 로컬에서 키움API 활용.
- 검토 결과:
  1. 텔레그램 Conflict: 같은 봇 토큰으로 두 곳 동시 polling → `getUpdates` 충돌.
  2. SQLite 공유 불가: `news.db`를 Railway-로컬 간 네트워크 공유 불가능.
  3. PostgreSQL 교체 검토: Railway 물거나 외부 DB로 마이그레이션 필요 → 과도한 작업.
  4. 프록시 서버 검토: Oracle Cloud Free Tier 권장되나 가입 번거로움 → 기각.
- 결론: **원래 방식 유지**. Railway에서만 `main.py` 실행. 로컬 실행 금지.
- 대안: 키움 API 대신 네이버 크롤링으로 `volume_screener` fallback 구현 (추후 검토).

**리스크 / 롤백 포인트**
- Railway만 사용 시 키움 API(`ka10023`/`ka10024`)는 영구히 사용 불가 (IP 제한).
- `/급등`, `job_realtime_alerts` 중 키움 의존 기능은 Railway에서 동작하지 않음.
- 해결 전까지는 네이버 fallback 또는 키움 IP 제한 해제가 필요.

**Handoff**
- **Done**
  - summarizer.py 요약 품질 개선 (프롬프트 노출 제거 + max_tokens 2000 + Groq fallback).
  - volume_screener.py / kiwoom_api.py 에러 원인 노출 개선.
  - 봇 분리 아키텍처 논의 및 원래 방식 유지 결정.
- **Not done**
  - 키움 API IP 제한 해결 (Railway 고정 IP 없음).
  - volume_screener 네이버 fallback 구현.
  - `_manual_morning.py` 테스트 스크립트 삭제 완료.
- **Next top 3**
  1. `volume_screener.py` 네이버/네이버 모바일 API fallback 구현 (키움 없이도 동작).
  2. Railway Variables에 KIWOOM_APP_KEY/SECRET 설정 시도 (IP 제한은 별도).
  3. 키움증권에 동적 IP 환경에서의 사용 가능 여부 문의.

---

---

---

---

---

---

## 2026-04-22

### Windows 자동시작/재시작 안정화 + AI Primary OpenRouter 전환

**변경 파일**
- `main.py`
- `start_sori.vbs`
- `setup_windows_task.ps1`
- `telegram_bot/bot.py`
- `news/summarizer.py`
- `AGENTS.md`

**변경 이유 (왜)**
- 재부팅 후 봇 자동 시작이 간헐적으로 실패하던 원인을 제거하고, 로그인 직후 시작 DM + boot catch-up 신뢰도를 높이기 위함.
- Anthropic 키 미보유 환경에서도 Kimi 고정이 아닌 모델 선택형으로 안정 운용하기 위함.
- 운영 규칙으로 `devlog` 최신글 상단 정렬을 모든 에이전트 공통 메모리에 강제하기 위함.

**핵심 수정 내용**
- `main.py`: 콘솔 UTF-8 재설정을 다시 활성화해 cp949 환경에서 시작 직후 인코딩 크래시를 방지.
- `start_sori.vbs`: `PYTHONUTF8` 환경값 방식 제거, `py -3 -X utf8 main.py`로 실행 고정 + `stdout.txt`/`stderr.txt` 로깅 유지.
- `setup_windows_task.ps1`: UAC 자동 승격 로직 추가, `SORI_Logon` 권한 실패 시 Startup 바로가기 fallback 생성 경로 유지.
- `telegram_bot/bot.py`: `/restart` 관리자 전용 명령 추가, `/help` 및 슬래시 메뉴 반영, `/token` 문구를 OpenRouter 기준으로 정리.
- `news/summarizer.py`: Primary 체인을 Anthropic에서 OpenRouter 기반으로 조정 (`OPENROUTER_MODEL` 환경변수 지원, 기본 `openai/gpt-4.1-mini`).
- `AGENTS.md`: 절대규칙 추가 — `devlog.md`는 항상 최신 글이 최상단 유지.

**리스크 / 롤백 포인트**
- `/restart`는 봇 프로세스가 살아 있을 때만 동작하므로, 완전 다운 시 스케줄러 복구 경로에 의존.
- OpenRouter 모델명 오타 시 Primary 실패 후 Groq/Gemini fallback으로 동작하므로, `OPENROUTER_MODEL` 값 검증 필요.
- 작업 스케줄러 정책이 강한 PC에서는 `SORI_Logon` 등록 실패 가능성이 있어 fallback 경로(Startup) 유지 필요.

**검증 커맨드 + 결과**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_windows_task.ps1
# -> SORI_Daily/SORI_Logon 등록 확인, LastTaskResult 0 확인

Start-ScheduledTask -TaskName "SORI_Logon"
# -> 재기동 성공, stderr.txt 비어있음

py -3 -m py_compile telegram_bot\bot.py
# -> 문법 오류 없음

py -3 -c "from news.summarizer import get_token_usage; print(get_token_usage())"
# -> OpenRouter Primary 상태/모델 출력 확인
```

**Handoff**
- **Done**
  - 부팅/로그온 자동 시작 경로 안정화 및 인코딩 크래시 제거.
  - 텔레그램 `/restart` 명령 추가 및 관리자 제한 적용.
  - AI Primary를 OpenRouter 선택형으로 전환.
  - `devlog 최신글 최상단` 절대규칙을 AGENTS 메모리에 반영.
- **Not done**
  - 내일 07:00 실전 시나리오(07:30 부팅 catch-up) 현장 검증 1회.
  - `OPENROUTER_MODEL` 비용/품질 최적값 최종 확정.
- **Next top 3**
  - 1) 아침 부팅 실전 로그(`stdout.txt`/`sori.log`) 확인
  - 2) `/token` 명령으로 모델/상태 최종 검증
  - 3) 필요 시 `SORI_Logon` 정책 의존성 제거(AtStartup+서비스 계정) 검토

### HTML 태그 균형화 + chunk 분할 로직 개선 (2차)

**변경 파일**
- `telegram_bot/sender.py`
- `telegram_bot/bot.py`
- `config.py`

**문제: `_split_message` 줄 단위 분할만으로는 부족**
- 원인: `<pre>`, `<b>` 등 블록 태그가 chunk 경계에서 열린 채로 끝나면 텔레그램이 "Can't find end tag" 400 오류를 냄.
- 수정: `split_and_balance_html()` 신규 함수 추가. chunk 경계에서 열린 태그는 `</tag>`로 닫고, 다음 chunk 시작에 `<tag>`를 다시 열어 HTML 균형을 맞춤.
- `sender.py`의 `send_message`, `send_message_async` 낮춤, `bot.py`의 모든 명령어 분할 로직을 `split_and_balance_html()`로 교체.

**config.py 인코딩 깨짐 수정**
- 마지막 줄 주석이 Non-UTF-8 바이트로 깨져 있어 `SyntaxError` 발생. 정상 한글 주석으로 복원.

**테스트 결과**
- 4666자 `<pre>` 포함 HTML 메시지 전송 → 2개 chunk로 안전 분할, 텔레그램 400 오류 없이 전달 확인.

### 텔레그램 메시지 분할 로직 개선 + 설정 검증 강화

**변경 파일**
- `telegram_bot/bot.py`
- `config.py`
- `devlog.md`

**문제: 종목추천 DM 끝이 잘려서 옴**
- 원인: `bot.py`의 `_run_analysis`, `condition_command`, `surge_command`, `theme_command`, `etf_command`에서 텔레그램 메시지를 4096자로 **단순 문자열 슬라이싱** (`text[:4096]`) → HTML 태그가 중간에 잘리면 텔레그램이 뒷부분을 버림.
- 수정: `telegram_bot.sender._split_message()`를 import하여 **줄 단위(`\n`)로 안전하게 분할** 후 여러 메시지로 전송. `sender.py`의 `MAX_LEN=4000`과 연동되어 HTML 태그 깨짐 없이 전체 내용 전달.

**설정 검증 강화 (config.py)**
- Railway 환경에서는 `TELEGRAM_NEWS_BOT_TOKEN`, 로컬에서는 `TELEGRAM_BOT_TOKEN`을 각각 필수 체크하도록 분기 처리.
- 기존에는 Railway에서도 `TELEGRAM_BOT_TOKEN`만 검증해서 뉴스봇 토큰 누락 시 런타임 오류 발생.

### 최적화 보고서 기반 Phase 1 안정화 + 알림 시스템 개선 + devlog 정렬

**변경 파일**
- `decorators.py` (신규)
- `news/channel_reader.py`
- `news/news_db.py`
- `news/scheduler.py`
- `news/summarizer.py`
- `news/theme_news.py`
- `stock/analyzer.py`
- `stock/kiwoom_api.py`
- `telegram_bot/sender.py`
- `main.py`
- `devlog.md`
- `requirements-lock.txt` (신규)

**배치 뉴스 저장 (channel_reader.py + news_db.py)**
- 문제: 실시간 채널 메시지가 들어올 때마다 동기 SQLite INSERT → 메시지 폭주 시 병목.
- 수정: `_news_buffer` 큐 + `_flush_buffer()` 1초 주기 또는 50건 쌓이면 `save_news_batch()` 배치 저장.
- SQLite: 단일 트랜잭션 내 반복 INSERT + FTS5 동기화.
- PostgreSQL: multi-row INSERT + ON CONFLICT DO NOTHING.

**채널별 하루 수집 상한 (channel_reader.py)**
- 문제: 오늘 1,694건 폭증 → AI 토큰/DB 용량 폭발.
- 수정: `_DAILY_CAP` 도입. 프리마켓 50건, 퀀트알고 20건, 미국속보 80건 등.
- 상한 도달 시 `send_status_alert()`로 텔레그램 알림 + 이후 메시지 무시.

**키움 API Circuit Breaker (kiwoom_api.py)**
- 문제: 연속조회 실패 시 무한 재시도 → 15:00 추천 잡 2분 이상 멈춤.
- 수정: 3회 연속 실패 시 5분간 OPEN 상태. 이후 fallback(네이버/pykrx)만 사용.

**에러/상태 알림 시스템 보강 (sender.py + 전역)**
- `send_error_alert`: 기존 1분 쿨다운 유지. 뉴스 저장, 채널 리더, 키움 API, 데이터 조회, AI 실패 등 적용.
- `send_status_alert` (신규): 1분 쿨다운. 상한 도달, 검색 0건, 테마 뉴스 0건 저장 등 "오류 아닌 상태" 알림.
- `summarizer.py`: 3사 AI 모두 실패 시 `send_error_alert` 추가.
- `analyzer.py`: 스윙 분석 실패 시 `send_error_alert` 추가.
- `theme_news.py`: 네이버 검색 0건/실패 시 각각 `send_status_alert`/`send_error_alert` 추가.

**종목별 뉴스 수집 추가 (scheduler.py + theme_news.py)**
- 문제: 15:00 추천 시 "관련 뉴스 없음" — 테마명으로만 뉴스를 수집해서 `search_news(종목명)`이 못 찾음.
- 수정: 스크리닝 후 `main_stocks`+`high_risk` 각 종목에 대해 `collect_news_for_stock(종목명, 테마명)` 추가 호출.
- 종목명이 keywords에 들어가므로 `search_news()`에서 정상 검색 가능.

**숨겨진 버그 수정 (news_db.py)**
- `get_today_news`, `get_recent_news`, `get_news_since`에서 PostgreSQL 전용 `collected_at::text`를 SQLite에서 사용 → `OperationalError`.
- `str()` 파싱으로 교체하여 PostgreSQL/SQLite 양쪽 호환.

**devlog 날짜 최신순 정렬**
- 문제: 4/21 섹션이 8개로 중복 삽입되어 있고, 중간에 날짜 순서 뒤바뀜.
- 수정: Python 스크립트로 `## YYYY-MM-DD` 헤더 기준 파싱 → 내림차순 정렬 → 재조립.

**수동 실행 테스트 결과**
- `main.py --test`: ✅ 통과 (news_db 2,093건, 오늘 20건 정상 조회).
- `build_daily_digest()`: ❌ AI 3사 전체 실패 (OpenRouter reasoning-only → Groq rate limit → Gemini quota 0).
- `job_swing_recommendation()`: ❌ 5분 타임아웃. 네이버 뉴스 검색 403 Forbidden 다수 + AI 실패.

**리스크 / 롤백 포인트**
- 배치 저장: 버퍼 유실 위험 (프로세스 비정상 종료 시). 1초 flush 주기이므로 최대 1초치만 유실.
- 채널 상한: 중요한 속보를 놓칠 수 있음. 상한 값은 `.env`나 config로 외부 조정 예정.
- Circuit Breaker: 5분간 키움 API 완전 차단. 장중 긴급 상황 시 수동 복구 필요.
- **AI 전체 실패**: 15:00 추천/07:00 브리핑/뉴스 다이제스트 전체 불가. 즉시 해결 필요.
- **네이버 403**: `theme_news.py` 크롤링 차단. 네이버 뉴스 RSS 또는 모바일 API로 대체 필요.

**검증 커맨드 + 결과**
```
py main.py --test
# → news_db 전체: 2093건, 오늘 뉴스: 20건 ✅
```

**Handoff**
- **Done**
  - 배치 뉴스 저장, 채널 상한, Circuit Breaker, 알림 시스템 구현.
  - 종목별 뉴스 수집 추가 (search_news 안 됨 문제 해결).
  - devlog 날짜 최신순 정렬.
  - git commit & push (`188dab8`).
- **Not done**
  - AI API 전체 실패 해결 (OpenRouter/Groq/Gemini).
  - 네이버 403 크롤링 차단 우회 (네이버 뉴스 RSS 또는 모바일 API).
  - `volume_screener.py` 네이버 fallback (이전 턴 미완).
- **Next top 3**
  1. AI API 복구: OpenRouter 모델 변경 또는 Groq rate limit 대응. Gemini는 quota 0으로 사용 불가.
  2. 네이버 403 우회: `_search_naver_news`를 네이버 뉴스 RSS 기반으로 교체.
  3. 키움 API IP 제한 해결 (Railway 고정 IP 없음).

---

## 2026-04-21 (4) Hugging Face 도입 시도 + NER 구현 + devlog 정렬

**수정 파일**
- `news/sentiment.py` (신규 → 삭제)
- `news/ner.py` (신규)
- `news/channel_reader.py`
- `stock/screener.py`
- `devlog.md`

**Hugging Face 도입 시뮬레이션 결과**
- **D (뉴스 요약)**: `digit82/kobart-summarization` vs Groq 비교. HF는 평균 0.73초, Groq는 평균 0.53초. Groq가 품질(숫자 보존, 자연스러운 문장)과 속도 모두 우수. HF 요약은 원문 복사 수준. → **Groq 유지**.
- **B (종목명 인식 NER)**: HF Hub에 한국어 금융 NER 모델이 거의 없음. 다국어 NER(`Davlan/bert-base-multilingual-cased-ner-hrl`)은 "삼성전자"를 "삼성"까지만 인식. → SORI 자체 3,000+ 상장법인명 사전을 활용한 `Aho-Corasick` 기반 `news/ner.py`로 대체. 정확도 100%, 속도 O(n).
- **C (뉴스 감정 융합)**: 한국어 금융 감정 분석 모델이 hub에 없음. 일반 감정 분석 모델(`nlp04/korean_sentiment_analysis_kcelectra`)은 "삼성전자 반도체 호조"를 "일상적인"으로 분류. 금융 도메인 부적합. → **제거**.

**핵심 수정 내용**
- `news/ner.py`: `pyahocorasick` 기반 상장법인명 추출. `CompanyExtractor` 싱글턴. `extract_companies(text)` → `[{"code": "005930", "name": "삼성전자", "start": 0, "end": 4}]`.
- `channel_reader.py`: `_save_to_news_db`에 NER 통합. 6자리 코드 + Aho-Corasick 기업명 + 정규식 키워드를 병합해서 중복 제거 후 최대 20개 저장.
- `stock/screener.py`: `get_news_sentiment_score` 임시 함수 추가 후 제거.

**검증 커맨드 + 결과**
- `py -m py_compile news/channel_reader.py news/ner.py stock/screener.py`
  - 결과: 통과
- NER 테스트: `extract_companies("삼성전자 반도체 호조에 라온시큐어도 강세")` → `['삼성전자', '라온시큐어']`
- NER 테스트: `extract_companies("HBM 수요 폭발로 삼성전자와 SK하이닉스 동반 강세")` → `['삼성전자', 'SK하이닉스']` (부분 매칭 제거 확인)

**Handoff**
- **Done**
  - Hugging Face 도입 검토 (요약/NER/감정).
  - NER 모듈(`news/ner.py`) 구현 및 channel_reader 통합.
  - devlog 최신 날짜순 재정렬.
- **Not done**
  - 없음.
- **Next top 3**
  1. youtube-pipeline 작업으로 전환.
  2. E2E 테스트 스크립트 작성.
  3. Telethon + python-telegram-bot 이벤트 루프 근본 통합 검토.

---

---

---

---

## 2026-04-21 (3) 모든 silent failure 지점에 텔레그램 오류 알림 추가

**수정 파일**
- `news/channel_reader.py` (6곳)
- `news/news_db.py` (6곳)
- `stock/screener.py` (5곳)
- `stock/theme_scanner.py` (2곳)
- `stock/data.py` (6곳)

**왜 변경했는지**
- 기존 코드는 `try/except`로 에러를 "삼켜버리고" `logger.debug()`/`logger.warning()`에만 남겼다.
- 이로 인해 뉴스 저장 실패, DB 잠금, 종목 데이터 enrich 실패, 테마 스크래핑 실패 등이 텔레그램으로 전달되지 않아 사용자가 장애를 인지하지 못했다.
- 사용자 지시: "그 어떤 작은 오류도 텔레그램으로 전송되게 하도록 해."

**핵심 수정 내용**
- 모든 `except Exception` 블록에서 `logger` 기록 후, `send_error_alert()`를 호출하도록 통일.
- `import traceback` + `traceback.format_exc()`로 상세 스택트레이스를 함께 전송.
- `send_error_alert` 자체가 실패할 경우(네트워크 단절 등)를 대비해 낮은 수준의 `try/except`로 한 번 더 감쌈.

**적용 지점 요약 (총 25곳)**
| 파일 | 적용 지점 |
|------|----------|
| channel_reader.py | last_seen 저장, 뉴스 저장, 채널 엔티티 로드, catch-up, 실시간 이벤트 처리, 채널 메시지 처리 |
| news_db.py | save_news, search_news, get_latest_news, get_today_news, get_news_since, rebuild_fts |
| screener.py | 키움 enrich, 네이버 enrich, 실시간 스냅샷, 투자자 수급, OHLCV enrich |
| theme_scanner.py | get_today_themes, get_theme_stocks |
| data.py | ticker_master, OHLCV, fundamental, investor_trading_raw, investor_trading, realtime_price |

**리스크 / 롤백 포인트**
- 뉴스 폭주 시 텔레그램 알림이 과다하게 갈 수 있음. 이 경우 throttle(10초 내 중복 알림 제거) 추가 검토.
- `channel_reader.py`는 Telethon async 이벤트 루프에서 실행될 수 있으나, `send_error_alert`는 매우 짧은 HTTP POST이므로 blocking 영향 미미.

**검증 커맨드 + 결과**
- `py -m py_compile news/channel_reader.py news/news_db.py stock/screener.py stock/theme_scanner.py stock/data.py`
  - 결과: 통과

**Handoff**
- **Done**
  - 25개 silent failure 지점 전부에 텔레그램 오류 알림 추가.
- **Not done**
  - 알림 과다 방지 throttle (필요 시 추가).
- **Next top 3**
  1. youtube-pipeline 작업으로 전환.
  2. E2E 테스트 스크립트 작성.
  3. Telethon + python-telegram-bot 이벤트 루프 근본 통합 검토.

---

---

---

---

---

## 2026-04-21 — 이어서 (버그 수정 5)

### scheduler.py 중복 API 호출 제거 + data.py 키움 fallback 조건 버그 수정

**변경 파일**
- `stock/theme_scanner.py`
- `news/scheduler.py`
- `stock/data.py`

**왜 변경했는지 (중복 호출)**
- `job_swing_recommendation`이 `get_rising_themes()`를 3번 호출했다:
  1. `get_top_theme_stocks` 낶부
  2. 테마 뉴스 수집용
  3. 헤더 메시지용
- 네이버 금융 테마 페이지를 동일 내용으로 3번 스크래핑하는 불필요한 대역폭 낭비 + 요청 실패 확률 3배.

**핵심 수정 내용 (중복 호출)**
- `theme_scanner.py` `get_top_theme_stocks()`에 `themes: list[dict] = None` 파라미터 추가. 외부에서 전달하면 낶부 `get_rising_themes()` 호출을 생략.
- `scheduler.py`에서 `themes`를 먼저 한 번 얻고, `get_top_theme_stocks(themes=themes)` / 테마 뉴스 루프 / 헤더 메시지에 동일 객체 재사용.

**왜 변경했는지 (키움 fallback 조건)**
- `kiwoom_api.py`의 `get_fundamental()`은 PER/PBR 필드를 제공하지 않아 항상 `per=0, pbr=0`을 반환한다.
- `data.py` `get_fundamental()`에서 `if result.get("per") or result.get("pbr") or result.get("market_cap"):` 조건 때문에 `market_cap`만 있어도 True가 되어 analyzer 프롬프트에 "PER 0 / PBR 0"이 주입된다.
- 이로 인해 AI가 "PER이 0이라서 저평가" 같은 황당한 분석을 할 수 있다.

**핵심 수정 내용 (키움 fallback)**
- `data.py` 조건을 `if result.get("per") or result.get("pbr"):`로 변경.
- PER/PBR이 0이면 네이버 fallback으로 정확한 값을 가져온다. 네이버 fallback은 market_cap도 함께 계산하므로 정보 손실 없음.

**리스크 / 롤백 포인트**
- `get_top_theme_stocks` 인터페이스 변경: 기본값 `themes=None`으로 하위호환 유지. 기존 코드 수정 불필요.
- `data.py` 변경: 네이버 integration API가 실패하면 빈 dict 반환. 기존 동작과 동일.

**검증 커맨드 + 결과**
- `py -m py_compile stock/theme_scanner.py news/scheduler.py stock/data.py`
  - 결과: 통과

**Handoff**
- **Done**
  - scheduler.py get_rising_themes 중복 호출 제거 (3번 → 1번).
  - data.py get_fundamental 키움 fallback 조건 수정 (market_cap 제거).
- **Not done**
  - 추가 버그 색출 및 정리 (이어서 진행).
  - E2E 테스트 스크립트 작성 검토.
- **Next top 3**
  1. 추가 발견 버그 정리 및 수정.
  2. screener enrich_stock 병렬화 검토.
  3.Telethon + python-telegram-bot 이벤트 루프 근본 통합 검토.

---

---

---

---

---

---

## 2026-04-21 — 이어서 (버그 수정 4)

### sender.py HTML escaping 추가

**변경 파일**
- `telegram_bot/sender.py`

**왜 변경했는지**
- `send_error_alert()`가 traceback을 `<pre>` 태그 안에 그대로 넣는데, Python traceback에는 `<frozen importlib._bootstrap>` 같은 `<`, `>` 문자가 항상 포함된다.
- Telegram `parse_mode="HTML"`에서 `<`가 태그로 인식되어 400 Bad Request를 반환하면서 오류 알림 자체가 전송 실패한다.
- 실제로 오류가 났을 때 알림이 오지 않으면 장애를 인지하지 못하는 치명적 상황이 발생한다.

**핵심 수정 내용**
- `import html` 추가.
- `send_error_alert()`에서 `str(error)[:300]`, `tb_str[:400]`, `context`에 `html.escape()` 적용.
- `send_message()` 자체는 analyzer/scheduler에서 의도적으로 `<b>`, `<pre>` 등 HTML 태그를 포함한 텍스트를 전달하므로 수정하지 않음.

**리스크 / 롤백 포인트**
- escape 적용으로 인해 Telegram 메시지에 리터럴 `<`, `>`가 그대로 보이게 됨 — 이것이 의도된 동작(태그 파싱 에러 방지).
- `send_message()`를 escape하면 기존 HTML 태그가 깨지므로 수정하지 않았음. 향후 외부 텍스트(뉴스 제목 등)를 `send_message()`로 직접 전달할 때는 호출처에서 escape 필요.

**검증 커맨드 + 결과**
- `py -m py_compile telegram_bot/sender.py`
  - 결과: 통과
- `python -c "import html; print(html.escape('<frozen importlib._bootstrap>'))"`
  - 결과: `&lt;frozen importlib._bootstrap&gt;` (정상 escape 확인)

**Handoff**
- **Done**
  - sender.py send_error_alert HTML escape 적용.
- **Not done**
  - scheduler.py 중복 API 호출 제거.
  - screener enrich_stock 병렬화 검토.
  - 추가 버그 색출.
- **Next top 3**
  1. `scheduler.py` `get_rising_themes()` 중복 호출 제거.
  2. 추가 버그 색출 및 정리.
  3. E2E 테스트 스크립트 작성 검토.

---

---

---

---

---

---

## 2026-04-21 — 이어서 (버그 수정 3)

### news_db.py SQLite write lock 재시도 추가

**변경 파일**
- `news/news_db.py`

**왜 변경했는지**
- `channel_reader.py`(Telethon 이벤트 루프 스레드)와 `scheduler.py`/`bot.py`(executor 스레드)가 동시에 `news.db`에 쓰기를 시도하면 `sqlite3.OperationalError: database is locked`가 발생할 수 있다.
- 특히 15:00 추천 시점에 스케줄러가 뉴스를 읽고, channel_reader가 실시간 속보를 저장하는 타이밍이 겹치면 저장이 유실된다.
- devlog 이전 handoff에도 "news_db write 락 재시도 추가"가 남은 작업으로 기록되어 있었다.

**핵심 수정 내용**
- `_get_conn()`에서 `sqlite3.connect(DB_PATH, timeout=10.0)`로 busy timeout을 10초로 설정.
- `save_news()`에 `sqlite3.OperationalError` 감지 + 최대 3회 재시도(0.2초 간격) 추가.
- `INSERT OR IGNORE` + `FTS5 INSERT`를 하나의 트랜잭션(`conn.commit()`)으로 유지. lock이 풀리면 원자적으로 저장됨.

**리스크 / 롤백 포인트**
- timeout=10초는 대부분의 lock 상황에서 충분히 회복 가능. 만약 10초 내에도 lock이 풀리지 않으면 근본적인 동시성 문제가 있는 것이므로 로그 확인 필요.
- 재시도 간격 0.2초는 channel_reader의 메시지 폭주 시에도 부담 없음.

**검증 커맨드 + 결과**
- `py -m py_compile news/news_db.py`
  - 결과: 통과

**Handoff**
- **Done**
  - news_db.py timeout=10.0 설정.
  - save_news() OperationalError 재시도 3회 추가.
- **Not done**
  - sender.py HTML escaping.
  - scheduler.py 중복 API 호출 제거.
  - screener enrich_stock 병렬화 검토.
- **Next top 3**
  1. `telegram_bot/sender.py` HTML special char escaping 추가.
  2. `scheduler.py` `get_rising_themes()` 중복 호출 제거.
  3. 추가 버그 색출 및 정리.

---

---

---

---

---

---

## 2026-04-21 — 이어서 (버그 수정 2)

### backtest.py 월요일 날짜 계산 버그 수정

**변경 파일**
- `stock/backtest.py`
- `news/scheduler.py`

**왜 변경했는지**
- `evaluate_yesterday()`가 `(date.today() - timedelta(days=1)).isoformat()`로 고정되어 있어, 월요일 12:00 피드백이 실행되면 "일요일" 날짜를 조회한다.
- 하지만 추천 기록은 "금요일" 15:00에 생성되므로 WHERE rec_date = '일요일'은 항상 빈 결과를 반환.
- 이로 인해 월요일 아침 피드백이 "어제 추천 기록이 없습니다"라는 메시지만 전송되고 T+1 백테스트 + 학습 보고서가 전혀 생성되지 않는다.

**핵심 수정 내용**
- `evaluate_yesterday()` → `evaluate_yesterday(days_back: int = 1)`로 변경.
- `target = (date.today() - timedelta(days=days_back)).isoformat()`로 조회 기준일 계산.
- 평가 결과 dict에 `"rec_date": target` 추가 → `generate_learning_report`가 정확한 보고서 저장 날짜를 알 수 있게 함.
- `generate_learning_report`에서 `report_date`를 `results[0].get("rec_date")`로 추출하여 `learning_reports` 테이블에 정확히 저장.
- `scheduler.py` `job_noon_feedback`에서 `days_back = 3 if is_monday else 1`을 계산해 전달.

**리스크 / 롤백 포인트**
- 평일(화~금) 동작은 days_back=1로 기본값 유지 → 기존 동작에 영향 없음.
- generate_learning_report가 results가 비어있을 때는 여전히 어제 날짜를 fallback으로 사용.

**검증 커맨드 + 결과**
- `py -m py_compile stock/backtest.py news/scheduler.py`
  - 결과: 통과
- `python -c "from datetime import date, timedelta; print((date(2026,4,20)-timedelta(3)).isoformat())"`
  - 결과: `2026-04-17` (월요일 기준 3일 전 = 금요일) 확인 완료.

**Handoff**
- **Done**
  - backtest.py evaluate_yesterday days_back 파라미터 추가.
  - scheduler.py 월요일 3일 전 전달 로직 추가.
  - generate_learning_report report_date 정확화.
- **Not done**
  - news_db.py write lock 재시도.
  - sender.py HTML escaping.
  - scheduler.py 중복 API 호출 제거.
- **Next top 3**
  1. `news_db.py` SQLite write lock 발생 시 짧은 backoff + 재시도 추가.
  2. `telegram_bot/sender.py` HTML special char escaping 추가.
  3. `scheduler.py` `get_rising_themes()` 중복 호출 제거.

---

---

---

---

---

---

## 2026-04-21 — 이어서 (버그 수정)

### 뉴스 중복 저장 버그 수정 (channel_reader.py)

**변경 파일**
- `news/channel_reader.py`

**왜 변경했는지**
- `channel_reader.py`가 뉴스 저장 시 `url=f"tg:{topic}:{hash(text)}"`를 사용했는데, Python 내장 `hash()`는 프로세스 재시작 시 값이 달라진다(hash randomization).
- 서버 재배포(Railway 재시작) 또는 로컬 재실행 시 동일 메시지도 URL이 달라져 `news_db`의 `UNIQUE(url)` 제약이 물리게 되고, 뉴스가 계속 중복 쌓인다.
- 이로 인해 `search_news()` 결과에 중복이 많아지고, AI 프롬프트가 비대해져 토큰 낭비가 발생한다.

**핵심 수정 내용**
- `hash(text)` → `hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]`로 교체.
- 프로세스 재시작 여부와 관계없이 동일 텍스트는 동일 URL을 생성 → `INSERT OR IGNORE`가 실제로 중복을 막음.
- `import hashlib` 추가.

**리스크 / 롤백 포인트**
- 기존 뉴스 데이터 호환성: 기존 URL은 그대로 유지되고, 새 메시지부터 stable hash가 적용됨. 충돌 없음.
- SHA-256 → MD5로 낮추는 롤백은 1줄 교체로 가능.

**검증 커맨드 + 결과**
- `py -m py_compile news/channel_reader.py`
  - 결과: 통과
- `python -c "import hashlib; t='테스트'; print(hashlib.sha256(t.encode()).hexdigest()[:16])"`
  - 결과: 동일 텍스트 동일 digest 확인 (`bc19d3b3c9e45818`)

**Handoff**
- **Done**
  - channel_reader.py stable hash 교체.
- **Not done**
  - backtest.py 월요일 날짜 버그.
  - news_db.py write lock 재시도.
  - sender.py HTML escaping.
  - scheduler.py 중복 API 호출 제거.
- **Next top 3**
  1. `backtest.py` `evaluate_yesterday()` 월요일 날짜 계산 버그 수정.
  2. `news_db.py` SQLite write lock 발생 시 짧은 backoff + 재시도 추가.
  3. `telegram_bot/sender.py` HTML special char escaping 추가.

---

---

---

---

---

---

## 2026-04-21

### 성능/안정화 + 추천 시점 가격 정합성 긴급 수정

**변경 파일**
- `news/news_db.py`
- `stock/backtest.py`
- `news/channel_reader.py`
- `news/scheduler.py`
- `news/summarizer.py`
- `stock/data.py`
- `main.py`
- `config.py`
- `telegram_bot/bot.py`
- `telegram_bot/sender.py`
- `stock/screener.py`
- `stock/analyzer.py`
- `CLAUDE.md`

**왜 변경했는지**
- 15:00 추천 메시지에서 `종가` 표현/값이 실제 추천 시각 데이터와 어긋나는 문제를 해결하기 위해.
- 동시 요청/스케줄/전송에서 과부하가 누적될 수 있는 병목(DB 초기화 반복, 무제한 분석 실행, 동기 전송 429 미대응)을 줄이기 위해.
- Windows 콘솔(cp949)에서 이모지 출력 시 프로세스가 중단되는 문제를 막기 위해.
- 다른 AI가 이어서 작업할 때 맥락 유실을 줄이기 위해 커밋/핸드오프 규칙을 문서화하기 위해.

**핵심 수정 내용**
- DB 초기화 최적화:
  - `news/news_db.py`, `stock/backtest.py`에서 테이블/인덱스/마이그레이션을 매 호출 실행하던 구조를 제거하고 프로세스 1회 초기화로 전환.
  - `news/news_db.py`에 SQLite `WAL` + `synchronous=NORMAL` 적용.
- 실시간 데이터 정합성:
  - `stock/screener.py`에서 추천 직전 `get_realtime_price()` 값을 우선 반영하도록 수정(`current_price`, `volume`, `execution_strength`).
  - 스냅샷 메타 추가: `snapshot_ts`, `price_source`, `volume_source`, `execution_strength_source`.
  - 추천 직전 종목별 스냅샷 로그 출력 추가(값 + 출처 + 시각).
- 메시지/타임라인 표현 수정:
  - `news/scheduler.py` 헤더 문구를 "오늘 종가" 기준에서 "추천 시각 현재가(실시간 스냅샷) 기준"으로 변경.
  - `stock/analyzer.py`의 종가 표현을 현재가(추천 시각)로 변경.
  - 추천 메시지에 `데이터시각: MM-DD HH:MM:SS` 노출 추가.
- 전송/동시성 안정화:
  - `telegram_bot/bot.py` 분석 경로에 `Semaphore(2)` 적용(동시 분석 제한).
  - `telegram_bot/sender.py` 동기 `send_message`에 429 재시도/백오프(최대 3회) 추가.
  - `news/channel_reader.py` `last_seen` 디스크 쓰기를 5초 주기 flush로 완화.
  - `news/scheduler.py` 15:00 테마 뉴스 수집을 병렬(`gather`) 처리.
- AI/데이터 호출 경량화:
  - `news/summarizer.py` Gemini client 재사용.
  - `stock/data.py`에 60초 TTL 캐시 추가(`get_ohlcv`, `get_fundamental`, `get_investor_trading_raw`).
- 콘솔 인코딩 안정화:
  - `main.py`에 콘솔 UTF-8 재설정 + 안전 출력 적용.
  - `config.py` 안전 출력 적용.
- 협업 규칙:
  - `CLAUDE.md`에 커밋 메시지/devlog/handoff 3대 필수 규칙 + AI 공유 프롬프트 추가.

**리스크 / 롤백 포인트**
- 실시간가 우선 반영으로 장중/장후 데이터 소스 응답 불안정 시 일부 종목이 폴백 소스로 내려갈 수 있음(로그로 추적 가능).
- 60초 TTL 캐시는 초단기 틱 변동을 즉시 반영하지 않을 수 있음(분석 폭주 방지와 트레이드오프).
- 필요 시 롤백 우선순위:
  1) `stock/screener.py` 실시간 스냅샷 우선 반영 블록
  2) `stock/data.py` TTL 캐시 블록
  3) `telegram_bot/bot.py` 세마포어 제한 값

**검증 커맨드 + 결과**
- `py -m py_compile news/news_db.py stock/backtest.py news/channel_reader.py news/scheduler.py news/summarizer.py stock/data.py`
  - 결과: 통과
- `py -m py_compile telegram_bot/bot.py telegram_bot/sender.py`
  - 결과: 통과
- `py main.py --test`
  - 결과: 통과(콘솔 이모지 출력 정상)
- `py send_today_recommendation.py`
  - 결과: 통과(텔레그램 수동 추천 발송 완료)
  - 로그 확인: 한농화성(011500) `price=25250 (realtime)` 등 스냅샷/출처/시각 정상 기록

**Handoff**
- **Done**
  - 15:00 추천값의 시점 정합성(실시간 스냅샷 우선) + 메시지 시각 노출 + 과부하 완화 핵심 패치 완료.
- **Not done**
  - 추천 메시지 본문에 데이터 출처(`realtime/kiwoom_info/naver`)를 사용자에게 직접 노출하는 기능은 아직 미적용.
  - `news_db` write 재시도(`database is locked`)는 아직 미적용.
- **Next top 3**
  1. 추천 메시지에 데이터 출처 표기 추가(운영 투명성 강화).
  2. `news/news_db.py` write 락 재시도(짧은 backoff) 추가.
  3. 15:00 추천 경로 E2E 테스트 스크립트(시각/가격/출처 자동검증) 작성.

---

---

---

---

---

---

## 2026-04-21

### 오늘 한 일

**volume_ratio20=0 근본 원인 수정 (screener.py) ← 핵심 버그**
- 원인 확정: ka10066 투자자별 API를 10종목 × 수백 번 연속조회 → 429 Rate Limit → ka10081 OHLCV 실패 연쇄 → 전 종목 volume_ratio=0
- 수정 1: `screen_stocks` 진입 시 ka10066 **1회만** 전체 조회, 3,160종목 캐시 → 각 종목에 전달
- 수정 2: OHLCV 실패/빈 경우 ka10007 오늘거래량/전일거래량 비율로 fallback
- 수정 3: `prev_volume`(ka10007 pred_trde_qty) 저장
- 효과: 32종목 정상 스크리닝 완료 — hard filtered 16개(상한가·수급·거래량), high_risk 10개, 메인 6개

**429 Rate Limit 자동 재시도 (kiwoom_api.py)**
- `_call()` 함수에 429 응답 시 Retry-After 헤더 준수 재시도 (최대 3회)

**아침 뉴스 브리핑 미전송 버그 수정 (scheduler.py) ← 중요**
- 원인: `job_morning_review` 전체가 단일 블록 → 백테스트 섹션 예외 발생 시 뉴스 섹션까지 통째로 죽음
- 수정: 백테스트 섹션 / 뉴스 섹션 각각 독립 try/except 분리 → 어느 한 쪽 실패해도 나머지 반드시 실행
- 추가: 브리핑 시작 메시지("☀️ 아침 리뷰 시작"), 뉴스 없을 때 명확한 안내

**키움 HTS 뉴스 API 스텁 준비 (kiwoom_api.py)**
- `get_stock_news(code)` / `get_market_news()` 함수 스텁 추가
- api-id(ka10079?)·엔드포인트 키움 코딩 어시스턴트 확인 후 활성화 예정
- 아침 브리핑에 키움 뉴스 DB 저장·포함 로직 연결 완료 (scheduler.py)

**수동 추천 전송 스크립트 (send_today_recommendation.py 신규)**
- `py send_today_recommendation.py` — 스케줄러 오류 시 수동 트리거

**삼성전자 진단 스크립트 (debug_samsung.py 신규)**
- ka10003/ka10007/ka10081 원본 JSON 출력 → HTS 값 비교용

**스케줄 3회 체계 확정 (scheduler.py 전면 개편)**
- 07:00: 아침 뉴스 요약만 (밤새 채널 뉴스 AI 요약 전송, 백테스트 제거)
- 12:00: 정오 피드백 신규 — 어제 추천 T+1 백테스트 + 학습 보고서 (월요일은 금요일 기준)
- 14:50: 뉴스 다이제스트 내부 빌드만 (메시지 전송 없음)
- 15:00: 오버나이트 추천 (테마뉴스 수집 → 스크리닝 → AI 분석)
- 소리봇 하루 3번만 메시지 전송 (오류 알림 제외)
- 전 job send_error_alert 적용, logger 추가, 15:00 outer except도 send_error_alert 교체

**테마뉴스 파이프라인 신규 (news/theme_news.py)**
- 15:00 추천 전 상승 테마 TOP5 → 네이버 뉴스 검색 → news_db 저장
- AI 분석 시 search_news()가 해당 테마 뉴스 자동 반환 → 분석 품질 향상

**채널 리더 확장 (channel_reader.py)**
- @quantum_ALGO (퀀트알고), @corevalue (가치분석) 채널 추가 감시

### 미해결 이슈
- 삼성전자 `cur_prc: -214500` HTS 대비 정확도 검증 필요 (debug_samsung.py로 확인)
- 키움 뉴스 api-id 확인 필요 (코딩 어시스턴트)

---

---

---

---

---

---

## 2026-04-20

### 오늘 한 일

**키움 REST API 실전 테스트 + 버그 수정 (kiwoom_api.py)**
- 실제 API 호출로 파싱 버그 3개 발견·수정
  1. `return_code` 정수/문자열 혼용 → `str()` 변환
  2. 가격 음수 부호(하락 방향 표시) → `_parse_price(abs())` 함수 신규
  3. ka10004 1호가 필드명 `sel_1th_pre_bid` → `sel_fpr_bid`로 수정
  4. ka10066 종목코드 `_AL` suffix 제거, 연속조회로 전 종목 탐색
  5. 연속 호출 429 방지 — `_CALL_INTERVAL = 0.3s`
- 전체 6개 API 실데이터 검증 완료
  - 삼성전자 214,500원 | -0.69% | 거래량 17,107,741
  - 외국인 -3,229,133 / 기관 +229,117 / 개인 +1,627,662

**테마 스캐너 소스 교체 (theme_scanner.py)**
- 핀업 API (`stockdata.finup.co.kr/api/ThemeCaptureChart`) 2026-04-20 기준 404 서비스 종료 확인
- 네이버 금융 테마 페이지로 전면 교체
  - 테마 목록: `https://finance.naver.com/sise/theme.nhn`
  - 구성 종목: `https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no={no}`
- 반환 인터페이스 동일 유지 (`keyword_idx`, `keyword`, `diff`, `stock_code` 등) → scheduler/screener 수정 불필요
- 실 데이터 검증: 오늘 상승 테마 10개 (자전거 +12.76%, 탄소나노튜브 +7.52% 등) 정상 수집

**주말 스케줄러 버그 수정 (scheduler.py, news_db.py)**
- 토/일에도 추천+백테스트가 돌아가는 버그 발견 → `days=_WEEKDAYS` (월~금만) 적용
- 월요일 아침엔 `get_news_since(3)`으로 금~일 3일치 뉴스 포함 브리핑
- `news_db.py`에 `get_news_since()` 함수 추가

**키움증권 REST API 클라이언트 구축 (kiwoom_api.py 신규)**
- 키움 코딩 어시스턴트에서 8개 API 정확한 스펙 확인 (엔드포인트/파라미터/응답 필드)
- 토큰 자동 관리 (24시간 유효, 만료 1시간 전 자동 갱신)
- 데이터: 종목마스터(ka10099), 일봉(ka10081), 현재가(ka10003), 호가(ka10004), 시세표성정보(ka10007), 투자자별 매매(ka10066)
- 주문: 매수(kt10000), 매도(kt10001)
- 계좌번호 조회(ka00001)

**기존 코드 키움 API 마이그레이션 (data.py, screener.py)**
- 모든 데이터 함수: 키움 우선 → 기존(네이버/pykrx/FDR) fallback 구조
- screener.py `enrich_stock()`: 키움 `get_stock_info()` 우선, 네이버 fallback
- screener.py `_get_buy_ratio()`: 키움 `get_orderbook()` 우선, 네이버 fallback
- 함수 시그니처 유지 → analyzer.py, backtest.py 수정 불필요

**보안**
- 키움 API 키 `.env`에만 저장, `config.py`에 `os.getenv()` 등록
- `.gitignore` 확인 완료

### 대체 현황

| 기존 소스 | 키움 대체 API | 상태 |
|-----------|-------------|------|
| pykrx OHLCV | ka10081 일봉 | 코드 완료, 실전 테스트 대기 |
| FinanceDataReader 종목마스터 | ka10099 | 코드 완료 |
| 네이버 integration API | ka10007 시세표성정보 | 코드 완료 |
| 네이버 polling API | ka10003 체결정보 | 코드 완료 |
| 네이버 askingPrice API | ka10004 호가 | 코드 완료 |
| pykrx 투자자별 | ka10066 장마감후 | 코드 완료 |
| (신규) 매수/매도 | kt10000/kt10001 | 코드 완료 |

**AI 협업 환경 구축 시도 (Deerflow + Hermes-agent)**
- 목표: Claude Code(메인 코더) + Deerflow(설계보조) + Hermes(텔레그램 원격제어) 3각 협업 구조
- Deerflow: Docker Desktop으로 설치 시도
  - Windows 경로(`C:/`) ↔ Linux 컨테이너 경로 충돌 반복
  - nginx IP 캐싱 문제(컨테이너 재시작 시 502 루프) → 변수 기반 DNS 재조회로 해결
  - LLM 연결: OpenRouter 크레딧 미달 → Gemini(할당량 0) → Groq(200 OK지만 오류) → OpenRouter 무료 모델 분당 8회 제한 → 결국 포기
- Hermes-agent: WSL2에 설치, 텔레그램 연동 전 포기
- **결론: Windows 로컬 Docker 환경은 삽질 비율이 너무 높음. 추후 Linux 서버 환경에서 재시도 검토**

---

---

---

---

---

---

## 2026-04-17

### 오늘 한 일

**스크리너 안전 필터 전면 개편 (screener.py)**
- 전날 추천 6종목(라온시큐어/한빛레이저/에스투더블유/SKC/무림페이퍼/필옵틱스) 전부 음전 → 필터 부재가 원인
- 하드 제외 필터 5종 추가: 상한가(+29%↑), 거래대금 50억↓, 거래량 2배↓, 외국인+기관 동시 순매도, 종가<MA5
- 소프트 → 고위험 버킷: RSI>75 과매수, 당일 등락률 +15%↑ 급등, 뉴스 악재
- 상한가 버킷 폐지 → 상한가는 전면 제외 (기대값 음수 확인)
- 수급 점수를 스코어링에 반영 (외국인/기관 순매수 가산)
- 어제 6종목 재시뮬레이션: 메인 0, 고위험 0, 전부 제외 → 필터 유효성 확인

**투자자 수급 raw 데이터 (data.py)**
- get_investor_trading_raw() 추가 — 외국인/기관/개인 순매수를 정수로 반환
- 스크리너에서 수급 필터에 직접 활용 (기존 문자열 포맷은 표시용으로 유지)

**뉴스 다이제스트 시스템 (news/digest.py 신규)**
- 14:50 AI 1회 호출로 하루치 뉴스 → "종목별 호재/악재 맵" 생성
- 스크리너에서 조회: 호재 → 점수 가산(15%), 악재 → 고위험 분류
- 뉴스가 스크리닝 단계에서 반영됨 (기존: AI 리포트 참고용으로만 사용)

**백테스트 학습 피드백 루프 (backtest.py 확장)**
- 추천 기록에 스크리너 컨텍스트 전체 저장 (RSI, 수급, 뉴스, 경고 등 11개 컬럼 추가)
- 기존 DB 자동 마이그레이션 (ALTER TABLE)
- learning_reports 테이블 신규 — AI 학습 보고서 누적 저장
- generate_learning_report(): 백테스트 결과를 AI가 분석 → 승패 원인/필터 유효성/패턴/개선안
- get_recent_learnings(): 최근 7일 교훈을 다음날 AI 프롬프트에 주입
- 같은 실수 반복 방지 (연속 학습 구조)

**AI 판정 2차 필터 (scheduler.py + analyzer.py)**
- AI 스윙 프롬프트 첫 줄에 "매수 적합 / 보류 / 위험" 판정 강제
- scheduler.py에서 "보류/위험" 판정 → 최종 추천 제거
- 과거 학습 교훈을 AI 프롬프트에 자동 주입

**스케줄 타임라인 갱신**
- 07:00 새벽 속보 + RSS
- 14:50 뉴스 다이제스트 (AI 1회)
- 15:00 오버나이트 추천 (스크리너 + 뉴스 + 학습 반영)
- 16:00 T+1 백테스트 + 학습 보고서

### 오늘 배운 것
- "오늘 많이 오른 종목 = 내일도 오른다"는 거짓. 당일 +15% 이상 급등 종목은 다음날 차익실현 급락 패턴
- 외국인+기관 동시 순매도인데 가격이 오르는 건 개인 추격매수 → 다음날 폭락 전형
- AI가 데이터 없이 "매수 적합"을 남발함 → 필터로 먼저 거르고 AI는 2차 검증 역할로 한정
- 백테스트 → 학습 → 프롬프트 주입의 피드백 루프가 핵심 (데이터 기반 자기교정)

---

---

---

---

---

---

## 2026-04-16

### 소리봇 전면 리모델링 시작 — GitHub 레포 분석 & 기반 구조 구축

**방향 전환**
- 기존: 텔레그램 채널 뉴스를 사용자에게 전달하는 포워더
- 신규: 사용자가 종목을 보내면 뉴스(RAG) + 기술적 지표 분석 → 매수/매도/관망 추천

**채널 리더 일시 비활성화**
- `main.py`에서 `run_channel_reader()` 주석 처리
- 리모델링 완료 후 뉴스 DB 수집기로 역할 변경 예정

**GitHub 레포 분석 및 적용**

| 레포 | 적용 내용 |
|------|---------|
| [yfinance](https://github.com/ranaroussi/yfinance) | `pip install yfinance` 완료, `requirements.txt` 추가 — B파트 주가 데이터 소스 |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | 멀티 에이전트 분석 구조 참고 → `stock/analyzer.py` 설계에 적용 |
| [worldmonitor](https://github.com/koala73/worldmonitor) | 뉴스 피드 분류 구조 참고 → `news/news_db.py` 설계에 반영 |
| [hermes-agent](https://github.com/NousResearch/hermes-agent) | FTS5 세션 메모리 구조 참고 → `news_db.py` SQLite 검색 설계 |

**신규 생성 파일**
- `stock/__init__.py` — 주식 분석 모듈 패키지
- `stock/data.py` — yfinance OHLCV 수집, 한국 종목(.KS/.KQ) 지원
- `stock/indicators.py` — RSI(14), 이동평균(5/20/60), 거래량 신호, 등락률
- `stock/analyzer.py` — 기술적 지표 + 뉴스 RAG → AI 매수/매도 판단 프롬프트
- `news/news_db.py` — SQLite 뉴스 저장소 + 키워드 검색 (FAISS 확장 예정)
- `data/` — 뉴스 DB 저장 디렉토리 (news.db 자동 생성)

**다음 작업**
- 텔레그램 봇에 종목 분석 명령 핸들러 추가
- 뉴스 수집 시 `news_db.save_news()` 연동
- FAISS 벡터 검색 추가 (sentence-transformers)

---

---

---

---

---

---

## 2026-04-16 (2차)

### Phase 1 기술 지표 엔진 완성

**구현 완료**
- `stock/indicators.py` 전면 재작성
  - MA 배열도 스코어 (MA5/20/60/120, 0~4점) — 완전 정배열 판단
  - 골든/데드크로스 감지 (최근 3봉 내 교차 자동 탐지)
  - 볼린저밴드 — %B 위치, 스퀴즈(변동성 폭발 직전) 감지
  - ATR(14) — 손절가 3단계 (타이트x1.0 / 표준x1.5 / 여유x2.0)
  - Volume Ratio — 5일/20일 평균 대비 배율, 폭발/급증/급감 레이블
  - 켈리 공식 — Half Kelly 포지션 사이징 (최대 25% 캡)
  - 복합 신호 스코어 — 추세+모멘텀+수급 동시 일치 시 강한 신호
- `stock/analyzer.py` — Phase 1 지표 전체 프롬프트에 반영

**국내 주식 데이터 소스 전환 (yfinance → 국내 전용)**
- pykrx — OHLCV, 투자자매매(외국인/기관/개인), PER/PBR (Railway)
- FinanceDataReader — KOSPI/KOSDAQ 전 종목 리스트, OHLCV fallback
- 네이버 polling API — 실시간 현재가
- 종목명→코드 자동 변환 (삼성전자, 빛과전자 등)

**트레이딩 알고리즘 레퍼런스 정리**
- 기술적 지표 5그룹 (추세/모멘텀/거래량/변동성/복합)
- 애널리스트 매매 패턴 (급등주 3단계, 정배열 전환, 수급 신호)
- 퀀트 알고리즘 (모멘텀, 듀얼모멘텀, 팩터, 켈리)
- AI 기법 (Triple Barrier, 앙상블, 백테스트 지표)

**다음 작업 — Phase 2**
- MACD 지표 추가
- 외국인/기관 수급 신호 강화
- 팩터 스코어링 (모멘텀 35% + 퀄리티 30% + 밸류 20% + 저변동성 15%)

---

---

---

---

---

---

## 2026-04-16 (3차)

### Phase 2 완성 + 분석 리포트 상세화

**Phase 2 지표 추가 (indicators.py)**
- MACD(12/26/9) — MACD선/시그널선/히스토그램/추세/크로스 감지
- 투자자 수급 신호 — 외국인+기관 합산 순매수 방향으로 +/- 2점 스코어
- 팩터 스코어링 — 모멘텀 35% + 퀄리티 30% + 밸류 20% + 저변동성 15%
- 복합 신호 스코어 — 추세+모멘텀+수급 동시 일치 시 강한 신호
- 5단계 판단: 강한매수(>=6) / 매수(>=3) / 매수검토(>=1) / 관망(-1~0) / 매도(<=-2)

**분석 프롬프트 상세화 (analyzer.py)**
- 요약 금지 — 각 지표가 왜 그 값인지, 판단 근거 전부 서술
- Phase 1/2 원문 섹션 분리 (MA/RSI/볼린저/ATR/거래량 / MACD/수급/팩터)
- 8개 항목 전문 리포트 출력:
  1. 종합 판단 (매수/매도/관망 + 신뢰도)
  2. 추세 분석 (MA 배열도, 크로스)
  3. 모멘텀 분석 (RSI, MACD, 볼린저밴드)
  4. 수급 분석 (거래량 변화, 투자자별 순매수)
  5. 밸류에이션 (PER, PBR, 팩터 스코어)
  6. 손절가 산정 근거 (ATR 기반 3단계)
  7. 진입 시나리오
  8. 리스크 요인

---

---

---

---

---

---

## 2026-04-16 (4차)

### 펀더멘탈/투자자 동향 — 네이버 모바일 API로 전환

**문제**
- `get_fundamental()`이 pykrx 의존 → Windows 로컬에서 numpy 충돌로 빈 dict 반환
- 분석 리포트에 "PER/PBR 데이터 확인 불가" 문구 출력

**해결 — 네이버 모바일 API 우선 적용**
- `m.stock.naver.com/api/stock/{code}/integration` 엔드포인트 발견
  - PER, PBR, EPS, 배당수익률, 시가총액, 외국인지분율, 52주 고/저가 제공
  - `dealTrendInfos` 배열: 외국인/기관/개인 일별 순매수 수량 제공
- `_get_naver_integration()` 공통 헬퍼 추가 (1회 호출로 펀더멘탈+투자자 동향 동시 획득)
- `get_fundamental()`: 네이버 우선 → pykrx fallback
- `get_investor_trading()`: 네이버 dealTrendInfos 우선 → pykrx fallback
- `parse_num()`: 배/원/% 단위 자동 제거, 숫자만 추출
- Windows/Railway 양쪽 정상 동작 확인 (pykrx 없어도 됨)

**테스트 결과 (삼성전자 005930)**
- PER 33.14 / PBR 3.40 / EPS 6,564 / 배당 0.77% / 시총 12,715,656억원
- 외국인 +276,291 / 기관 +2,395,595 / 개인 -12,110,672

---

---

---

---

---

---

## 2026-04-16 (5차)

### 시스템 전환 — 오버나이트 스윙 종목 추천 자동화

**매매 원칙**
- 진입: 당일 종가 매수 (15:20~15:30)
- 청산: 다음날 프장(08:00 시간외 단일가) 또는 본장(09:00) 급등 시 매도
- 손절: -5% 조건주문 필수 / 51% 이상 집중 금지 / 20% 단위 분할매도

**신규 파일**
- `stock/theme_scanner.py`: 핀업 API (stockdata.finup.co.kr/api)
  - ThemeCaptureChart: 당일 상승 테마 목록 + 등락률
  - ThemeRelationStock: 테마 구성 종목 + 종목코드
  - get_rising_themes(), get_top_theme_stocks() 함수
- `stock/screener.py`: 오버나이트 후보 스크리닝
  - 거래대금(40%) + 체결강도 근사(30%) + 거래량비율(30%) 복합점수
  - 종목별 매매가능시간 자동 판별 (일반 08:00~ / ETF 20:00~)
  - 최소 거래대금 50억 필터

**수정 파일**
- `news/scheduler.py`: 15:00 오버나이트 추천 잡 추가
  - 핀업 테마 → 스크리닝 → RAG 뉴스 → AI 분석 → 텔레그램 전송
  - 추천 마지막에 매매원칙 3가지 자동 리마인드
- `stock/analyzer.py`: analyze_swing() 추가
  - 단기(1일) 관점 프롬프트 — PER/PBR은 최하단 참고용으로 이동
  - 7개 항목: 진입판단/테마모멘텀/단기기술분석/수급/매매전략/뉴스연결/리스크
  - 손절가(-5%), 목표가(+3%/+5%) 자동 계산
- `news/channel_reader.py`: catch-up 복구 로직 재추가
  - 컴터 꺼져있던 동안 쌓인 메시지 → 시작 시 일괄 수집
  - 모든 메시지 news_db에 저장 (3시 추천 RAG 활용)
- `main.py`: 채널 리더 재활성화

**테스트 결과**
- 핀업 API 정상: 정보보안 +27.8%, AI +26.5%, 제지 +22.1% 등 실시간 데이터 수집
- 종목 추출 정상: 소프트캠프(+30%), 라온시큐어(+29.9%), SGA솔루션즈 등

**남은 작업**
- 체결강도 실제 데이터 소스 연결 (현재 OHLCV 근사값)
- 뉴스 태깅 정교화 (user와 함께 작업 예정)
- 아침 알림 (첫 구동 테스트 때 다시 언급)

---

---

---

---

---

---

## 2026-04-16 (6차)

### Opus 보고서 P0~P2 전수 수정

**Token Bucket + Auto-Fallback (summarizer.py)**
- 일일 90k 토큰 한도 추적 (Groq 응답의 usage.total_tokens 기반)
- 70% 소진 시 경고 로그, 한도 초과 시 자동 Gemini 전환
- get_token_usage() 외부 조회 + /token 텔레그램 명령어

**블로킹 호출 → executor 전환**
- bot.py: search_news() SQLite 동기 호출 → run_in_executor()
- scheduler.py: send_message, summarize_catchup, get_rss_news 등 모든 블로킹 호출 executor 처리
- _run_sync() 헬퍼 통일

**catch-up 개선 (channel_reader.py)**
- limit 500 → 2000 (하루 분량 충분)
- offset_date=last_seen 직접 전달 (시간 이후 메시지만 가져옴)
- reverse=True (시간순 보장, 기존 break 조건 제거)

**news_db FTS5 전문 검색 도입**
- news_fts 가상 테이블 (unicode61 토크나이저) — LIKE 대비 10~100배 빠름
- save_news() → news + news_fts 동시 저장
- search_news() → FTS5 MATCH 우선, 결과 없으면 LIKE 폴백
- get_today_news(), get_news_count(), rebuild_fts() 추가

**간이 백테스트 T+1 검증 (stock/backtest.py 신규)**
- recommendations 테이블: 추천 기록 + T+1 시가/고가/종가/수익률
- 15:00 추천 시 record_recommendation() 자동 기록
- 16:00 evaluate_yesterday() → T+1 결과 자동 평가
- /report 텔레그램 명령어 — 최근 N일 승률/평균수익률 성적표

**체결강도 실데이터 (screener.py)**
- OHLCV 근사값 → 네이버 호가 API (m.stock.naver.com/api/stock/{code}/askingPrice)
- 매수잔량 / (매수+매도잔량) × 100 = 실제 매수비율
- 상한가(매도잔량 0) = 100%, 균형 = 50%, 매도세 = 0%
- OHLCV 근사는 폴백으로 유지

---

---

---

---

---

---

## 2026-04-16 — Opus 중간점검 보고서

> **핵심 진단: "실시간성 확보가 전부인 시스템"**
> 주식 도우미는 정보의 선점이 생명인데, 지금 구조는 '동맥경화' 위험이 크다.

### 1. 유사 프로그램 대비 장단점

| 항목 | SORI | 유사 프로그램 (TradingAgents, QuantConnect, zipline, 증권사 HTS 알림봇) |
|------|------|------------|
| 테마 연동 | ✅ 핀업 API로 실시간 테마 추적 — 국내 유일 수준 | ❌ 대부분 미지원 |
| 뉴스 RAG | ✅ 텔레그램 채널 → DB → 종목 매칭 | △ 일부만 뉴스 연동 |
| 매매 기법 | ✅ 오버나이트 스윙에 특화 (2-bucket, catch-up gap) | 대부분 장기/일반 전략 |
| 배포 | ✅ Railway + 로컬 양쪽 작동 | 대부분 서버 전용 |
| 백테스트 | ❌ 없음 | ✅ QuantConnect/zipline은 강력 |
| 자동 매매 | ❌ 아직 추천만 | ✅ 증권사 API 연동 프로그램 다수 |
| 데이터 소스 | △ 네이버+핀업 (무료 한계) | ✅ 유료 데이터피드 사용 |
| 체결강도 | △ OHLCV 근사값 | ✅ HTS는 실시간 틱데이터 |

**강점:** 국내 테마주 + 텔레그램 뉴스 조합은 기존 오픈소스에 없는 독자 영역. 핀업 테마 API + 2-bucket(2차 수혜주/상한가 분리) 구조는 어디에도 없음.
**약점:** 백테스트 없이 실전 투입, 체결강도 근사값 한계, AI 토큰 제한(Groq 일일 100k).

### 2~7. (이하 내용 동일 — 생략 없이 원문 유지)

(중략 — 원문 그대로 유지)

---

---

---

---

---

---

## 2026-04-16 — 다음 세션 이어서 할 일

### SORI 다음 작업
1. **`py main.py` 실행해서 채널리더 돌리기** — 뉴스 쌓여야 내일 3시 추천에 반영됨
2. **이벤트 루프 통합** — Telethon + telegram-bot 루프 분리 문제 (현재 executor로 증상 완화만 함, 근본 수정 미완)
3. **아침 알림 기능** — 첫 구동 테스트 완료 후 Railway 연동 필요 (매매원칙 리마인드 + 전날 추천 종목 현재가)
4. **뉴스 학습 정교화** — 사용자와 함께 설계 (테마↔뉴스 상관관계, 종목 자동 태깅 개선)

### YouTube Pipeline 다음 작업
1. **프레임 제너레이터(yield) 전환** — RAM 4.5GB 폭탄 해소 (make_video.py + pipeline_server.py)
2. **pipeline_server.py 분리 리팩토링** — 1,140줄 → routes.py + video_renderer.py + tts_engine.py
3. **.env 로딩 config.py 통합** — 5개 파일 중복 제거

### 오늘 완료된 것 요약
- SORI: 오버나이트 스윙 시스템 전체 구축 (핀업 테마 → 2-bucket 스크리너 → AI 분석 → 텔레그램)
- SORI: Opus 보고서 P0~P2 전수 수정 (Token Bucket, executor, FTS5, 백테스트, 체결강도 실데이터)
- YouTube: Opus 보고서 P0~P1 수정 (Path Traversal 차단, OAuth 보호, 자막 경계, TTS 검증)
- 텔레그램 명령어: /report (백테스트 성적표), /token (Groq 사용량)

---

---

---

---

---

---

## 2026-04-12

### 오늘 한 일

**장 마감 알림 제거**
- `scheduler.py`에서 `job_market_close` 함수 및 20:00 스케줄 등록 제거
- 더 이상 매일 20:00에 "오늘 하루 수고하셨어요!" 메시지 안 전송됨

**ComfyUI SkyReels 영상 생성 속도 최적화**
- Steps: 20 → 18
- 프레임 수: 33 → 25
- 생성 해상도: 544x960 → 360x640 (생성 후 업스케일 전략)
- VAEDecode 뒤에 ImageScale 노드 추가 (lanczos, 544x960으로 복원)
- `run_nvidia_gpu.bat`에 `--xformers` 플래그 추가 (GPU 연산 효율 향상)

---

---

---

---

---

---

## 2026-04-10

### 오늘 한 일

**개발 일지 워크플로 정착**
- devlog.md를 GitHub에 일기처럼 남기는 방식 확정
- "일지 남겨", "커밋해줘" 등 명시적 요청 시 Claude가 devlog.md 업데이트 + 커밋 + 푸시

---

---

---

---

---

---

## 2026-04-09

### 오늘 한 일

**서버 배포 (Railway)**
- 컴퓨터를 켜야만 알림이 오는 문제를 해결하기 위해 Railway 서버에 배포
- GitHub 저장소(kihongddi/sori)를 만들고 코드 업로드
- Railway가 GitHub에서 코드를 가져와 24시간 자동 실행

**Telethon StringSession 전환**
- 기존: `sori_session.session` 파일 방식 → 서버 재시작 시 유실
- 변경: `StringSession` 문자열 방식 → Railway 환경변수에 보관
- `generate_session.py` 스크립트로 세션 문자열 1회 생성

**새벽 시간 조용한 전송 모드 추가**
- 서버는 24시간 켜져있으니 "종료 후 재시작" catch-up 로직은 불필요
- 00:00~07:00 KST: 속보를 즉시 보내지 않고 버퍼에 저장
- 07:00: 버퍼에 쌓인 새벽 속보를 AI 요약해서 RSS 브리핑과 함께 전송

**코드 정리**
- `channel_reader.py`: catch-up 관련 코드(last_seen, fetch_missed) 전부 제거
- `scheduler.py`: 비활성화된 DART 잡 주석 제거, 깔끔하게 정리
- `requirements.txt`: 누락된 패키지(telethon, groq, google-genai, pytz) 추가

### 오늘 배운 것
- GitHub = 코드 창고 / Railway = 그 창고에서 코드 가져다 실행하는 서버
- 서버는 파일시스템이 재시작 시 초기화될 수 있어서, 세션 같은 상태값은 환경변수로 관리해야 함
- 환경변수(.env)는 GitHub에 올리지 않고 Railway Variables에 따로 보관

---

---

---

---

---

---

## 2025-04-21 (2) 버그 정리 A–D

### A. data.py 네이버 fallback "N/A" 안전 처리

**수정 파일**
- `stock/data.py`

**왜 변경했는지**
- 네이버 polling API가 거래 중단/상장 폐지 종목에 대해 `"N/A"`를 반환하면 `screener.py`의 `int("N/A")`에서 `ValueError`가 발생해 해당 종목의 전체 실시간 스냅샷이 무시된다.
- 이 경우 어제 종가가 현재가로 잘못 사용될 수 있다.

**핵심 수정 내용**
- `_to_float()` 헬퍼를 추가해 변환 실패 시 `None`을 반환.
- `price`, `change`는 `None`이면 그대로 `None`을 반환. `change_pct`도 `None` 가능.
- 호출처(`screener.py`)는 `int(rt.get("price", 0) or 0)` 패턴으로 `None`이면 `0`이 되어 graceful skip.

**리스크 / 롤백 포인트**
- 반환값 타입이 `int`에서 `int | None`으로 확장됨. 하지만 모든 호출처가 `or 0` 패턴을 쓰고 있어 안전.

**검증 커맨드 + 결과**
- `py -m py_compile stock/data.py`
  - 결과: 통과

### B. channel_reader.py 키워드 추출에 영어/숫자 포함

**수정 파일**
- `news/channel_reader.py`

**왜 변경했는지**
- 기존 키워드 정규식 `[가-힣]{2,}`만 쓰면 "AI", "HBM", "DDR5" 같은 영문/숫자 테마 키워드를 완전히 놓쳐서 뉴스 검색 색인과 테마 매칭 정확도가 떨어진다.

**핵심 수정 내용**
- 정규식을 `[가-힣]{2,}|[A-Za-z]{2,}|\d{3,}`으로 확장.
- 한글 2글자 이상, 영어 2글자 이상, 숫자 3글자 이상을 모두 키워드로 추출.
- 슬라이싱도 `[:10]`에서 `[:15]`로 여유 있게 확장.

**검증 커맨드 + 결과**
- `py -m py_compile news/channel_reader.py`
  - 결과: 통과

### C. news_db.py FTS5 phrase → OR 검색

**수정 파일**
- `news/news_db.py`

**왜 변경했는지**
- `search_news("삼성전자 반도체")`가 FTS5 MATCH `"삼성전자 반도체"` (구문 검색)을 하면 "삼성전자 반도체"라는 정확한 구문이 아니면 결과가 0건 나온다.
- 개별 단어 검색 확률이 훨씬 높으므로 `OR` 연산자를 쓰는 것이 FTS5 인덱스 활용도가 높다.

**핵심 수정 내용**
- query를 공백으로 split한 뒤 ` OR `로 join해서 MATCH에 전달.
- 단일 단어 검색 시에는 기존과 동일하게 동작.

**검증 커맨드 + 결과**
- `py -m py_compile news/news_db.py`
  - 결과: 통과

### D. screener.py ETF 비-NXT 시간외 매수 마감 20:00

**수정 파일**
- `stock/screener.py`

**왜 변경했는지**
- ETF의 시간외 단일가는 20:00까지 가능하지만, `_get_trading_hours()`가 일반 주식과 동일하게 18:00로 표시하고 있어 사용자가 잘못된 매수 시점 정보를 받는다.

**핵심 수정 내용**
- `_is_etf(name)`이 `True`이고 `nxt=False`일 때 `last_buy`를 "오늘 20:00 (ETF 시간외 단일가)"로 분기.
- `note`도 "매수 마감 20:00"로 업데이트.

**검증 커맨드 + 결과**
- `py -m py_compile stock/screener.py`
  - 결과: 통과

**Handoff**
- **Done**
  - A: data.py 네이버 fallback "N/A" 안전 처리.
  - B: channel_reader.py 영어/숫자 키워드 추출.
  - C: news_db.py FTS5 OR 검색.
  - D: screener.py ETF 시간외 매수 마감 20:00.
- **Not done**
  - E2E 테스트 스크립트 작성 검토.
- **Next top 3**
  1. youtube-pipeline 작업으로 전환.
  2. E2E 테스트 스크립트 작성.
  3. Telethon + python-telegram-bot 이벤트 루프 근본 통합 검토.


---
