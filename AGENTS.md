# SORI 프로젝트 — 에이전트 지침서

## 프로젝트 개요
주식 매매 보조/알림봇 "소리(SORI)".
**현재 목표:** 뉴스/공시 수집 → 종목 분석 → AI 추천 → 추천 결과 복기/학습 → 실제 매매 기록 피드백까지 수행하는 투자 보조 시스템.
**중요 방향:** 실제 매수·매도 판단과 실행은 앞으로도 사용자가 직접 한다. SORI는 토스·키움 API로 시장 데이터와 실제 체결 기록을 읽어 추천, 알림, 성과 분석, 원칙 준수 여부와 매도 품질 점검만 수행하며 자동매매나 실제 주문은 운영하지 않는다.

**실행:** `cd "C:/Users/k1203/OneDrive/Desktop/sori" && py main.py`
**테스트:** `py main.py --test`
**로그:** `Get-Content sori.log -Wait -Tail 30`

---

## 전체 로드맵 (대목차)

### 1번 파트 — 투자 정보 센터
| 파트 | 이름 | 설명 | 상태 |
|------|------|------|------|
| A | 뉴스 & 이슈 수집기 | 텔레그램 채널, DART, RSS, 네이버/구글 뉴스 수집 → DB 저장 → 요약/검색 활용 | 🔍 실제 수집·저장·사용 경로 재점검 필요 |
| B | 차트 & 기술적 지표 | OHLCV, 이동평균, RSI, 볼린저밴드, ATR, 거래량 배율, 분봉/틱 데이터 기반 분석 | ✅ 1차 완료 / 고도화 중 |
| C | 테마 & 종목 스캐너 | 키움 테마, 테마 구성종목, 거래량 급증, 조건검색, 스크리너 점수화 | 🔄 일부 운영 중 / 일부 미연동 |
| D | AI 정리 & 요약 | 뉴스 요약, 종목별 이슈 분류, AI 종목 분석, 학습 리포트 생성 | 🔍 실제 호출·결과 사용 경로 재점검 필요 |
| E | 뉴스/감성 분석 | 뉴스 기반 호재/악재/중립 분류와 종목명 추출은 구현. 커뮤니티 감성분석은 미구현 | 🔍 구현 범위·추천 반영 여부 재점검 필요 |
| F | 텔레그램 알림 | 아침/정오/오후/야간/월말 리포트, 명령어, 테스트 실행, 토큰 조회 | ✅ 운영 중 / 안정화 필요 |
| G | AI 종목 피커 | 15:00 오버나이트 추천, 19:30 야간 신호, 점수표, 백테스트 피드백 반영 | 🔄 1차 운영 중 / 품질 검증 중 |
| H | 종목 상세 분석 | 텔레그램에서 종목명 입력 시 뉴스+차트+수급+AI 분석 응답 | ✅ 운영 중 |

### 2번 파트 — 시장 데이터·매매 기록 연동 ⭐ (토스 Open API + 키움 REST API 기반)
토스 Open API와 키움 REST API를 함께 사용한다. 실제 매매는 사용자가 직접 하며, SORI는 **시장 데이터와 사용자의 실제 주문·체결 기록을 읽어 추천 결과와 매매 품질을 복기하는 역할만** 담당한다.
- 토스 Open API 클라이언트 구축 완료 (`stock/toss_api.py`)
- 키움 REST API 클라이언트 구축 완료 (`stock/kiwoom_api.py`)
- 국내 주식 데이터는 토스 우선, 실패 시 키움·기존 소스로 대체 (`stock/data.py`)
- 토스: 종목정보, 현재가, 호가, 체결, 일봉·분봉, 거래일, 보유종목, 주문·체결내역 조회 구현
- 키움: 시세, 차트, 수급, 테마, 조건검색, 계좌·잔고 조회와 토스 실패 시 보조 데이터 경로 구현
- 토스 공식 주문·체결 기록을 추천 종목과 연결하는 추적 기능 구현 (`stock/toss_order_tracker.py`, `stock/trade_review.py`) — 실제 운영 상태와 누락 사례는 추가 점검 필요
- 현재 우선 목표: 모든 추천 종목 기준 V2 재계산 → 장기 통계 분석 → V3 기준 확정 및 V2·V3 비교

### 3번 파트 — 테스트 시스템
백테스트와 일부 자동 테스트는 구현됨.
- 추천 종목 T+1 평가, 09~10시 고점/저점/수익률 평가 구현
- `/report`, 정오 피드백, 월말 리포트 구현
- 단위 테스트는 일부만 존재하므로 확대 필요

### 4번 파트 — 복기 & 학습 시스템
추천 종목 기준 복기/학습은 1차 구현됨. 토스 공식 주문·체결 기록과 사용자 확인 기록을 추천 종목에 연결하는 복기는 부분 구현되어 있으며 실제 운영 정확도는 재점검이 필요하다.
- 추천 기록 저장
- 다음날 성과 평가
- 학습 리포트 생성
- 가중치 조정 로직 구현
- 다음 목표: 모든 추천 종목 기준 V2 장기 성과 재계산과 V3 비교 검증

---

## 현재 파일 구조 (로컬 단일봇 기준)
- `main.py` — 진입점, 로깅, 시작/종료 전송, boot catch-up 실행
- `config.py` — .env 설정 로드 (로컬 단일 토큰)
- `boot_catchup.py` — 부팅 시 놓친 잡 자동 실행
- `telegram_bot/bot.py` — 텔레그램 명령 핸들러(`/ping`, `/restart`, `/test`, `/runtests*`, `/report`, `/theme`, `/token`) + 종목 분석
- `telegram_bot/sender.py` — 동기/비동기 텔레그램 전송
- `news/channel_reader.py` — 채널 수집 + catch-up + DB 배치 저장
- `news/news_db.py` — SQLite 뉴스 저장/검색(FTS5)
- `news/digest.py` — 당일 뉴스 종목별 이슈/감성 분류 캐시
- `news/theme_news.py` — 테마/종목 관련 네이버·구글 뉴스 보강 수집
- `news/scheduler.py` — 스케줄러 등록부(07:00/12:00/14:50/15:00/19:30/20:00/월말 + 실시간 알림)
- `news/scheduler_state.py` — 스케줄러 상태 파일 저장/로드(job_state, 추천 JSON, 월말 보고 상태)
- `news/realtime_alerts.py` — ETF NAV, 공포지수, 쇼트스퀴즈 실시간 알림
- `news/ops_guardrails.py` — 운영 카운터와 마감 가드레일 요약
- `news/summarizer.py` — OpenRouter 중심 AI 요약/분석 체인 + Groq fallback
- `stock/kiwoom_api.py` — 키움 REST/WebSocket 클라이언트
- `stock/toss_api.py` — 토스 Open API 클라이언트(시세·차트·계좌·주문/체결 조회)
- `stock/toss_order_tracker.py` — 추천 종목의 토스 공식 주문·체결 기록 추적
- `stock/data.py` — 종목 코드, OHLCV, 기본정보, 수급, 실시간 가격 조회
- `stock/indicators.py` — RSI, 이동평균, 볼린저밴드, ATR, 거래량 등 기술 지표
- `stock/overnight_technical.py` — 종가 매수 → 다음날 개장 초반 매도 전략 전용 4축 기술분석 엔진
- `stock/sori_discipline.py` — 기존 점수는 유지하면서 추격 여부, 관찰 자리, 전고점 확인, 수익 구간 정리 문장을 붙이는 판단 레이어
- `stock/theme_mapper.py` — 키움 테마/테마 구성종목/2차 수혜주 탐색
- `stock/screener.py` — 테마 후보 종목 보강, 필터링, 점수화
- `stock/strategy_score.py` — 뉴스/수급/퀀트/테마/리스크 점수 계산
- `stock/analyzer.py` — 종목 상세 분석 및 스윙 추천 AI 프롬프트 구성
- `stock/backtest.py` — 추천 기록, T+1 평가, 정오/월말 피드백, 학습 리포트
- `stock/trade_review.py` — 실제 체결 기록 저장 골격 + 09~10시 매도 품질 계산
- `stock/account_monitor.py` — 계좌 감시/자동 매도 함수가 있으나 현재 운영 연결 금지
- `data/last_seen.json` — 채널 마지막 읽은 시각
- `data/job_state.json` — 잡 마지막 실행 시각
- `devlog.md` — 개발 일지

---

## AI 폴백 체인
OpenRouter 모델 체인 → Groq fallback → 빈 응답/원문 유지
- OpenRouter: `OPENROUTER_MODEL` → `OPENROUTER_FALLBACK_1~4` 순서로 시도
- OpenRouter 일일 토큰 예산은 `OPENROUTER_DAILY_LIMIT`로 관리
- Groq: OpenRouter 실패 또는 예산 소진 시 외부 fallback으로 사용
- Gemini 체인은 현재 운영 코드에 연결되어 있지 않음
- AI 응답 캐시(`AI_CACHE_TTL_SEC`)와 `simplify_batch()`로 반복 호출/토큰 사용 절감

---

## 감시 채널
- @FastStockNews — 국내 속보
- @moneythemestock — 테마주
- @FastStockNewsUSA — 미국 속보
- @bornlupin — 속보
- @insidertracking — 프리마켓 뉴스
- @quantum_ALGO — 퀀트/알고리즘 신호
- @corevalue — 가치투자 분석

---

## 절대 하면 안 되는 것
- API 키, 토큰 등 시크릿 값 코드 하드코딩 금지 (.env만 사용)
- sender.py 동기/비동기 함수 역할 혼용 금지 (channel_reader=비동기, 스케줄러=동기)
- 운영 중인 감시 채널 목록 임의 수정 금지 (사용자 확인 필수)
- 자동 매매/실제 주문 실행 흐름은 앞으로도 연결·사용 금지 (실제 매매는 사용자 직접 수행)
- `--test` 플래그 없이 운영 봇 직접 실행해서 테스트 금지

---

## 미완료 이슈
- 토스 공식 주문·체결 추적은 구현되어 있으나 운영 로그 기준 누락·오류와 추천 종목 연결 정확도 재점검 필요
- 실제 체결내역과 분봉 매도 구간 연결은 구현되어 있으나 예외 상황과 데이터 누락 시 처리 검증 필요
- `news/scheduler.py` 추가 모듈 분리(아침/정오/오후/월말 작업별 가독성 개선)
- 실제 운영 로그 기준 키움 fallback 품질 점검 필요
- 단위 테스트 확대 필요

---

## 부팅 시 Missed Job Catch-Up (v2.0)
- `boot_catchup.py`가 `main.py` 시작 직후 실행됨
- `data/job_state.json`에 각 job 마지막 실행 시각 기록
- 07:00 브리핑을 놓쳤는데 07:05에 부팅 → 즉시 catch-up 실행
- 06:50에 부팅 → 07:00까지 대기, 정상 스케줄로 실행
- 실패핏 로그만 남기고 텔레그램 전파 안 함 (오류 누적 방지)

## AI 고도화 로드맵 (수츠케버 논문 기반)
- [단기] 임베딩 기반 중복 뉴스 필터 (faiss + SQLite)
- [단기] RAG 맥락형 요약 (과거 뉴스 + 주가 흐름 함께 전달)
- [중기] 태스크별 모델 분기 (복잡도에 맞는 모델 선택)
- [중기] 시간대별 채널 동적 가중치

---

## 작업 워크플로
1. 작업 후: `devlog.md` **기존 마지막 항목 위**에 날짜 항목 삽입 → `git add devlog.md && git commit && git push`
   - **절대 `WriteFile(mode="append")` 금지**: EOF에 붙이면 `---` 구분선이 꼬임
   - **삽입 위치(강제)**: 파일 상단의 첫 `## YYYY-MM-DD` 헤더 **위**에 새 항목을 넣는다
   - **구분선 유지**: 새 항목 앞뒤로 `---`가 정확히 하나씩 있어야 함
   - **절대규칙**: `devlog.md`는 항상 **최신 글이 가장 위**에 와야 함 (역순 정렬 유지)
   - **검증 필수**: 저장 직후 `devlog.md` 첫 날짜 헤더가 오늘 작업 날짜인지 확인
2. 실수 발생 시: 아래 목록에 즉시 추가

### 커밋 규칙 (AI 공통, 항상 적용)
아래 3가지는 **모든 커밋에서 필수**:
1. **커밋 메시지 규칙 고정**  
   - 형식: `<type>: <what and why>`  
   - 예시: `perf: limit analysis concurrency and add Telegram 429 retries`
2. **devlog 템플릿 고정**  
   - 날짜/작업 요약
   - 변경 파일 목록
   - 변경 이유 (왜)
   - 리스크/롤백 포인트
   - 검증 커맨드 + 결과
   - **작성 위치**: 문서 최상단(첫 날짜 헤더 위)에 삽입 (`append` 금지)
3. **다음 AI용 handoff 블록 필수**  
   - 이번 턴에서 한 것
   - 이번 턴에서 안 한 것
   - 다음 우선순위 3개

### AI에게 그대로 붙여넣는 공유 프롬프트
```
앞으로 이 저장소에서 커밋할 때는 아래 규칙을 항상 지켜.

[1] Commit message rule (required)
- 형식: <type>: <what and why>
- 예: perf: limit analysis concurrency and add Telegram 429 retries

[2] devlog rule (required)
- 커밋 전 devlog.md에 아래 5개를 반드시 기록:
  1) 날짜/작업 요약
  2) 변경 파일 목록
  3) 변경 이유(왜)
  4) 리스크/롤백 포인트
  5) 검증 커맨드 + 결과

[3] Handoff block (required)
- devlog 마지막에 반드시 추가:
  - Done:
  - Not done:
  - Next top 3:

위 3개가 누락되면 커밋하지 말고 먼저 문서를 보완해.
```

---

## 커밋 후 작업 설명 규칙 (필수)
- **커밋 & 푸시가 끝난 후**, 반드시 이번에 한 **모든 작업을 비전문가도 이해할 수 있는 쉬운 단어**로 풀어서 설명할 것.
- 전문 용어(`OperationalError`, `hashlib`, `fallback` 등)는 되도록 피하고, **일상 비유**를 사용할 것.
- `devlog.md`에는 기술적 상세 내용을 기록하되, **대화 응답에서는 쉬운 설명을 병행**할 것.
- 설명 구조 예시:
  1. 무엇을 고쳤는지 (한 문장)
  2. 왜 문제였는지 (비유)
  3. 어떻게 고쳤는지 (쉬운 말)

## 하지 않을 것 (실수 누적 목록)
<!-- 실수가 생길 때마다 여기에 한 줄씩 추가 -->
- `git diff --check`를 다른 명령과 `;`로 이어서 경고가 있어도 커밋이 진행되게 하지 말 것. 검사 종료코드를 확인한 뒤 별도 명령으로 커밋할 것.
