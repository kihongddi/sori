# SORI 개발 일지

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
