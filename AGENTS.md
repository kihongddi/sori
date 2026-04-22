# SORI 프로젝트 — 에이전트 지침서

## 프로젝트 개요
주식 자동매매 알림봇 "소리(SORI)".
**최종 목표:** 뉴스/공시 수집 → 종목 분석 → AI 추천 → 자율 매매까지 수행하는 완전 자동화 투자 시스템.

**실행:** `cd "C:/Users/k1203/OneDrive/Desktop/sori" && py main.py`
**테스트:** `py main.py --test`
**로그:** `Get-Content sori.log -Wait -Tail 30`

---

## 전체 로드맵 (대목차)

### 1번 파트 — 투자 정보 센터
| 파트 | 이름 | 설명 | 상태 |
|------|------|------|------|
| A | 뉴스 & 이슈 수집기 | DART, 한경, Reuters 등 자동 수집 → 요약 → 속보 대응 | ✅ 완료 |
| B | 차트 & 기술적 지표 | 급등 신호 — 거래량, 캔들, 이동평균선, RSI 등 | 🔄 진행 중 |
| C | 테마 & 종목 스캐너 | 거래량 급증, 상한가/하한가, 테마별 묶음, 수급 | ⏳ 대기 |
| D | AI 정리 & 요약 | A~C 정보 종합해서 쉬운 말로 정리 | ⏳ 대기 |
| E | 커뮤니티 감성분석 | 언급량 추적 + 키워드 긍정/부정 판단 | ⏳ 대기 |
| F | 텔레그램 알림 | 아침 브리핑 + 장중 속보 + 매매 알림 + 마감 보고 | ⏳ 대기 |
| G | AI 종목 피커 | A~F 분석 후 카테고리별 종목 추천 + "오늘은 쉬자" | ⏳ 대기 |
| H | 종목 상세 분석 | 텔레그램에서 "A전자 분석해줘" → 종합 분석 답변 | ⏳ 대기 |

### 2번 파트 — 매매 로봇 ⭐ (키움 REST API 기반)
전략 + 안전장치 + 서버/인프라. **자율 매매 실행 파트.**
- 키움 REST API 클라이언트 구축 완료 (`stock/kiwoom_api.py`)
- 데이터 수집 키움 전환 완료 (data.py, screener.py — 키움 우선 + 기존 fallback)
- 주문 API (매수 kt10000 / 매도 kt10001) 구현 완료, 실전 연동 대기

### 3번 파트 — 테스트 시스템
백테스트 + 모의투자

### 4번 파트 — 복기 & 학습 시스템
성적표 + 성공/실패 분석 + 전략 수명 관리 + 로봇 진화

---

## 현재 파일 구조
- `main.py` — 진입점, 로깅 설정, 시작🟢/종료🔴 전송, boot catch-up 호출
- `config.py` — .env에서 설정 로드 (단일 토큰, 환경 분기 제거)
- `boot_catchup.py` — ★ 부팅 시 놓친 스케줄 자동 실행 (07:00/12:00/14:50/15:00)
- `telegram_bot/bot.py` — 텔레그램 봇 실행
- `telegram_bot/sender.py` — send_message(동기) / send_message_async(비동기) / send_photo_async / close_session
- `news/channel_reader.py` — Telethon 채널 실시간 감시
- `news/collector.py` — RSS 수집 + 신문 형식 브리핑
- `news/rss.py` — RSS 파싱 (한국경제, 연합뉴스 활성)
- `news/summarizer.py` — AI 요약 (simplify_batch로 1회 호출 처리)
- `news/scheduler.py` — 스케줄러 (평일만: 07:00 브리핑 + 12:00 피드백 + 14:50 다이제스트 + 15:00 추천 + 5분마다 실시간 알림)
- `news/dart.py` — DART 공시 (비활성화 중)
- `stock/kiwoom_api.py` — 키움증권 REST API 클라이언트 (토큰 자동관리 + 시세/호가/투자자/주문)
- `data/last_seen.json` — Telethon catch-up용 마지막 접속 시간
- `data/job_state.json` — ★ 스케줄별 마지막 실행 기록 (boot catch-up 중복 방지)
- `devlog.md` — 개발 일지 (작업 마무리마다 자동 업데이트)

---

## AI 폴백 체인
Groq → Gemini → 원문
- Groq: llama-3.3-70b-versatile, 하루 100k 토큰 (자정 리셋)
- Gemini: gemini-2.0-flash-lite (⚠️ limit:0 문제 미해결)
- simplify_batch()로 RSS 제목 전체를 1회 호출 처리 (토큰 절약)

---

## 감시 채널
- @FastStockNews — 국내 속보
- @moneythemestock — 테마주
- @FastStockNewsUSA — 미국 속보
- @bornlupin — 속보
- @insidertracking — 프리마켓 뉴스

---

## 절대 하면 안 되는 것
- API 키, 토큰 등 시크릿 값 코드 하드코딩 금지 (.env만 사용)
- sender.py 동기/비동기 함수 역할 혼용 금지 (channel_reader=비동기, 스케줄러=동기)
- 운영 중인 감시 채널 목록 임의 수정 금지 (사용자 확인 필수)
- `--test` 플래그 없이 운영 봇 직접 실행해서 테스트 금지

---

## 미완료 이슈
- Gemini 할당량 문제 (limit:0)
- catch-up `limit=100` → `iter_messages` 교체 필요
- RSS 중복 체크 URL 기반으로 개선 필요
- 키움API 없는 환경 graceful degradation (Phase 3)
- scheduler/ 디렉토리 분리 (Phase 3)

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
   - **삽입 위치**: 기존 마지막 `## 날짜 — 제목` **위**에 새 항목을 넣는다
   - **구분선 유지**: 새 항목 앞뒤로 `---`가 정확히 하나씩 있어야 함
   - **절대규칙**: `devlog.md`는 항상 **최신 글이 가장 위**에 와야 함 (역순 정렬 유지)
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
   - **작성 위치**: 기존 마지막 항목 **위**에 삽입 (`append` 금지)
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
