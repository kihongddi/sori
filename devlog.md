# SORI 개발 일지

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

## 2026-04-10

### 오늘 한 일

**개발 일지 워크플로 정착**
- devlog.md를 GitHub에 일기처럼 남기는 방식 확정
- "일지 남겨", "커밋해줘" 등 명시적 요청 시 Claude가 devlog.md 업데이트 + 커밋 + 푸시

---

## 2026-04-12

### 오늘 한 일

**장 마감 알림 제거**
- `scheduler.py`에서 `job_market_close` 함수 및 20:00 스케줄 등록 제거
- 더 이상 매일 20:00에 "오늘 하루 수고하셨어요!" 메시지 안 전송됨

**ComfyUI SkyReels 영상 생성 속도 최적화**
- Steps: 20 → 18
- 프레임 수: 33 → 25
- 생성 해상도: 544×960 → 360×640 (생성 후 업스케일 전략)
- VAEDecode 뒤에 ImageScale 노드 추가 (lanczos, 544×960으로 복원)
- `run_nvidia_gpu.bat`에 `--xformers` 플래그 추가 (GPU 연산 효율 향상)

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

### 2. 코드 컨디션 점검

**🔴 P0 — AsyncIO '동맥경화' (이벤트 루프 통합)**

AsyncIO의 핵심은 '양보'다. Telethon과 telegram-bot이 루프를 각자 돌리는 건 서로 CPU를 점유하려고 싸우는 꼴.

- `main.py` → `channel_reader.py`: Telethon이 자기 이벤트 루프 생성
- `bot.py`: telegram-bot이 또 다른 이벤트 루프 생성
- 둘이 `sender.py`의 aiohttp 세션을 공유하는데, aiohttp.ClientSession은 스레드 안전하지 않음
- 수정: `asyncio.gather()`나 `create_task()`를 활용해 **하나의 루프에서 관리**
- aiohttp 세션 공유 시 발생하는 Lock 이슈는 운영 중 Connection Error → **알림이 씹히는 원인**

**🔴 P0 — Blocking Call은 독 (Executor 활용)**

`search_news()` 같은 DB 쿼리나 AI API 호출이 `await` 없이 돌아가는 건, 프로그램 전체를 '일시정지' 시키는 것과 같다.

- `bot.py:52` — `search_news()` SQLite 동기 호출이 봇 전체를 멈춤
- `scheduler.py:29-31` — `summarize_catchup()` (AI API) + `send_message()` 연속 블로킹 3개
- 수정: `loop.run_in_executor(None, ...)`를 사용해 무거운 작업은 별도 스레드로 던질 것
- **메인 루프는 항상 '알림'과 '수집'을 위해 깨어 있어야 한다**

**🟡 중요 (순차 수정)**

- **catch-up 한계** (`channel_reader.py`): 채널당 500개 메시지 제한 → 하루 600개면 100개 유실. limit 증가 + `offset_date=last_seen` 직접 전달 필요
- **news_db 검색 비효율** (`news_db.py`): 세 컬럼에 `LIKE '%keyword%'` → 인덱스 못 탐. 뉴스 1만건 넘으면 느려짐. SQLite FTS5 도입 필요

**🟢 경미**

- `_load_ticker_map()` lru_cache — 상장/폐지 반영 안 됨 (프로세스 재시작 시만 갱신)
- 로깅 불일치: `bot.py`는 print(), 나머지는 logger 사용
- `requirements.txt`에 plotly 있는데 코드에서 안 쓰임

### 3. 전반적 진행 점검

**잘 하고 있는 것:**
- 아키텍처 방향 명확: 뉴스수집 → 테마분석 → 스크리닝 → AI분석 → 알림
- 2-bucket 구조(메인/상한가 분리)는 실전 매매 관점에서 훌륭한 설계
- 네이버 API 통합으로 pykrx 의존성을 줄인 것 좋음
- devlog 습관 + `.env`/`.gitignore` 보안 기본기 잘 되어 있음

**우려되는 점:**
- 백테스트 없이 실전 매매 → 전략 검증이 "직접 해보면서" 방식
- async/sync 경계 미정리 → 운용 중 간헐적 먹통 예상
- AI 토큰 관리 없이 Groq 무한 호출 → 어느 날 갑자기 추천 불가

### 4. 앞으로의 코딩 방향

| 우선순위 | 작업 | 이유 |
|---------|------|------|
| 1 | 이벤트 루프 통합 (gather/create_task) | 두 루프가 CPU 점유 싸움 → 알림 씹힘 |
| 2 | 모든 동기 블로킹 → executor 감싸기 | 봇 전체 일시정지 방지 |
| 3 | catch-up limit 증가 + offset_date | 뉴스 유실 방지 |
| 4 | Groq Token Bucket + Auto-Fallback | 토큰 소진 시 자동 Gemini 전환 |
| 5 | news_db FTS5 | 뉴스 쌓이면 검색 느려짐 |
| 6 | 간이 백테스트 (T+1 검증) | "추천 시점 대비 T+1 종가" 쿼리 한 줄이 최고의 유닛 테스트 |
| 7 | 체결강도 실데이터 | OHLCV 근사보다 정확한 소스 확보 |

### 5. 전략의 객관화 — 간이 백테스트

> "내가 보기에 수익 날 것 같다"는 건 개발자의 감일 뿐이다.

SQLite에 쌓인 과거 뉴스 데이터와 주가 데이터를 조인해서, **"추천 시점 대비 T+1 종가"**를 뽑아내는 쿼리 하나만 짜두면 그게 가장 확실한 유닛 테스트가 된다. 추천 기록 테이블을 만들고 매일 다음날 결과를 자동 기록하는 구조가 필요.

### 6. Groq 토큰 관리 — "한정된 자원의 스케줄링"

SORI와 YouTube Pipeline이 Groq 100k 토큰을 공유. **Priority Queue** 개념으로 접근:

| 우선순위 | 작업 | 할당 전략 |
|---------|------|----------|
| High | SORI 실시간 분석 | 장 중(09:00~15:30) 토큰의 70% 우선 배정 |
| Medium | YouTube 스크립트 생성 | SORI 비활성 시간(오전/밤)에 배치 처리 |
| Low | YouTube 태그/설명 생성 | 토큰 부족 시 Ollama 로컬 모델 또는 Gemini Fallback |

**구현 방향:** 공통 모듈에 Token Bucket 로직을 만들어 API 요청 전에 "오늘 남은 토큰이 있는가?" 체크 → 부족하면 즉시 Gemini API로 Auto-Fallback.

### 7. 추가 보고

- Gemini fallback 사실상 사망 (CLAUDE.md에 "limit:0 미해결"). Groq 죽으면 AI 분석 전체 불가. 대안 AI 추가하거나 Gemini 이슈 해결 필수.
- DART 공시 비활성화 상태. 공시 데이터는 테마주 매매에 도움 가능 (감사보고서 지연, 대규모 계약 등).
- Railway 트라이얼 ~24일 후 만료. Oracle Cloud Free Tier나 fly.io 무료 플랜 검토 필요.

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
- 핀업 API 정상: 정보보안 +27.8%, AI +26.5%, 제지 +22.1% 등 실시간 데이터 수집 ✅
- 종목 추출 정상: 소프트캠프(+30%), 라온시큐어(+29.9%), SGA솔루션즈 등 ✅

**남은 작업**
- 체결강도 실제 데이터 소스 연결 (현재 OHLCV 근사값)
- 뉴스 태깅 정교화 (user와 함께 작업 예정)
- 아침 알림 (첫 구동 테스트 때 다시 언급)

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
- PER 33.14 / PBR 3.40 / EPS 6,564 / 배당 0.77% / 시총 12,715,656억원 ✅
- 외국인 +276,291 / 기관 +2,395,595 / 개인 -12,110,672 ✅

---

## 2026-04-16 (2차)

### Phase 1 기술 지표 엔진 완성

**구현 완료**
- `stock/indicators.py` 전면 재작성
  - MA 배열도 스코어 (MA5/20/60/120, 0~4점) — 완전 정배열 판단
  - 골든/데드크로스 감지 (최근 3봉 내 교차 자동 탐지)
  - 볼린저밴드 — %B 위치, 스퀴즈(변동성 폭발 직전) 감지
  - ATR(14) — 손절가 3단계 (타이트×1.0 / 표준×1.5 / 여유×2.0)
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

## 2026-04-16 (3차)

### Phase 2 완성 + 분석 리포트 상세화

**Phase 2 지표 추가 (indicators.py)**
- MACD(12/26/9) — MACD선/시그널선/히스토그램/추세/크로스 감지
- 투자자 수급 신호 — 외국인+기관 합산 순매수 방향으로 ±2점 스코어
- 팩터 스코어링 — 모멘텀 35% + 퀄리티 30% + 밸류 20% + 저변동성 15%
- 복합 신호 스코어 — 추세+모멘텀+수급 동시 일치 시 강한 신호
- 5단계 판단: 강한매수(≥6) / 매수(≥3) / 매수검토(≥1) / 관망(-1~0) / 매도(≤-2)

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
