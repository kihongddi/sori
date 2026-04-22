# SORI 대거개편 계획서 (v2.0)

> 작성: 2026-04-22
> 목표: 로컬/Railway 투웨이 → 단일 로컬 인스턴스 통합, 부팅 시 missed job catch-up, 오류 제로화

---

## 1. 현재 문제 진단

| 문제 | 위치 | 심각도 |
|------|------|--------|
| `IS_RAILWAY` 분기가 4개 파일 이상 흩어짐 | main.py, config.py, sender.py, scheduler.py | 🔴 높음 |
| 봇 토큰 2개(NEWS/ALERT) 혼란 | .env, config.py | 🔴 높음 |
| 07:00 브리핑 = 컴퓨터 꺼지면 영영 사라짐 | scheduler.py | 🟡 중간 |
| `BOT_ROLE` (news/alert/full) 가독성 저하 | scheduler.py, config.py | 🟡 중간 |
| 키움API 호출 실패 시 전체 봇 다운 위험 | stock/kiwoom_api.py | 🟡 중간 |
| `last_seen.json` ↔ `data/last_seen.json` 중복 | 루트, data/ | 🟢 낮음 |

---

## 2. 개편 큰 그림 (3단계)

### Phase 1 — 환경 단순화 (토큰/분기 제거)
- **단일 봇 토큰**: `TELEGRAM_BOT_TOKEN`만 남기고 `TELEGRAM_NEWS_BOT_TOKEN`, `TELEGRAM_ALERT_BOT_TOKEN` 제거
- **`IS_RAILWAY` 완전 삭제**: 더 이상 Railway 환경에서 봇을 실행하지 않음 (뉴스 수집도 로컬에서 Telethon 세션으로 처리)
- **`BOT_ROLE` 제거**: `full`만 남기고, 대신 `DISABLE_KIWOOM=1` 플래그로 키움 없는 환경 대응
- **`.env` 정리**: 불필요한 변수 주석 처리 및 템플릿 단순화

### Phase 2 — Missed Job Catch-Up (아침 브리핑 보장)
- **`data/job_state.json` 신규**: 각 스케줄별 마지막 실행 시각 기록
  ```json
  {
    "job_morning_review": "2026-04-22T07:00:05+09:00",
    "job_noon_feedback": "2026-04-22T12:00:03+09:00",
    "job_swing_recommendation": "2026-04-22T15:00:07+09:00"
  }
  ```
- **`boot_catchup.py` 신규**: main.py 시작 직후 실행
  1. `job_state.json` 읽기
  2. 오늘 날짜 기준 지나간 스케줄 중 **미실행** 것 식별
  3. 단, 07:00~09:00 사이 부팅이면 "장 시작 전" → 브리핑 즉시 실행
  4. 15:00 이후 부팅이면 오버나이트 추천은 **skip** (시간 의미 없음)
  5. 주말/공휴일 체크 (평일만)
- **오류 없이 진행**: catch-up 실패핏 텔레그램 알림 대신 로그만 기록 (반복 알림 방지)

### Phase 3 — 스케줄러 리팩토링 & 안정화
- **`scheduler.py` 분리**:
  - `scheduler/jobs.py` — 각 job 함수
  - `scheduler/catchup.py` — missed job 로직
  - `scheduler/setup.py` — JobQueue 등록
- **키움API Graceful Degradation**:
  - 키움 키 없으면 `KiwoomAPIUnavailable` 예외 → 실시간 알림/추천 job은 등록하지 않음
  - 뉴스 브리핑/분석 명령어는 정상 동작
- **Telethon 세션 안정화**: `channel_reader.py` 예외 시 30초 후 재연결 (무한 재시도)

---

## 3. 세부 실행 스텝

### Step 1 — config.py 정리
- [ ] `TELEGRAM_NEWS_BOT_TOKEN`, `TELEGRAM_ALERT_BOT_TOKEN` 제거
- [ ] `IS_RAILWAY` 제거
- [ ] `BOT_ROLE` 제거 (또는 남겨두되 기본값 `full` 고정)
- [ ] `check_config()`에서 토큰 분기 로직 단순화
- [ ] `DISABLE_KIWOOM` 환경변수 추가 (선택)

### Step 2 — sender.py 정리
- [ ] `_tg_url()` 내 `IS_RAILWAY` 분기 제거 → `TELEGRAM_BOT_TOKEN`만 사용
- [ ] `send_error_alert`, `send_status_alert` 쿨다운 유지

### Step 3 — main.py 단순화
- [ ] `IS_RAILWAY` import 제거
- [ ] `active_token = TELEGRAM_BOT_TOKEN` 고정
- [ ] `channel_reader` 스레드 시작 전 `boot_catchup.run()` 호출 추가
- [ ] 시작 메시지에 환경 표시 제거 ("뉴스봇/알림봇" → "소리(SORI)" 통일)

### Step 4 — boot_catchup.py 작성
- [ ] `data/job_state.json` 읽기/쓰기 함수
- [ ] `_get_missed_jobs()` — 오늘 지나간 job 중 실행 안 된 것 반환
- [ ] `run_catchup()` — missed job 순차 실행 (동기 래핑)
- [ ] 실행 완료 후 `job_state.json` 업데이트
- [ ] 예외 처리: 실패핏 로그만, 텔레그램 알림 안 함

### Step 5 — scheduler.py → 디렉토리 분리
- [ ] `scheduler/__init__.py`
- [ ] `scheduler/jobs.py` — `job_morning_review`, `job_noon_feedback`, `job_news_digest`, `job_swing_recommendation`, `job_realtime_alerts`
- [ ] `scheduler/catchup.py` — `boot_catchup` 관련 (Step 4와 연동)
- [ ] `scheduler/setup.py` — `setup_jobs()`
- [ ] 각 job 실행 완료 후 `job_state.json`에 타임스탬프 기록

### Step 6 — scheduler/jobs.py 난부 정리
- [ ] `IS_RAILWAY` 참조 전부 제거
- [ ] `job_morning_review`: env_label 제거, "아침 브리핑" 통일
- [ ] `job_realtime_alerts`: 키움 키 없으면 early return
- [ ] `job_swing_recommendation`: 키움 키 없으면 "키움 API 미설정" 메시지 전송 후 return

### Step 7 — 키움API 안정화 (kiwoom_api.py)
- [ ] `_issue_token()` 실패 시 `KiwoomAuthError` 커스텀 예외
- [ ] `get_token()`에서 예외 발생핏 False 반환하도록 변경 (graceful)
- [ ] Circuit Breaker 유지, 로깅 강화

### Step 8 — Windows 부팅 연동
- [ ] `start_sori.vbs` 수정: working directory 명시, 로그 경로 절대경로
- [ ] Windows 작업 스케줄러 등록 가이드 문서화 (선택)
    - 트리거 1: 매일 07:00 (장 시작 전)
    - 트리거 2: 시스템 부팅 시 (단, 07:00~15:30 사이 부팅에만有意)
    - 조건: 네트워크 연결 후 1분 대기

### Step 9 — AGENTS.md 업데이트
- [ ] 파일 구조 변경 반영
- [ ] 실행 명령어 동일 (`py main.py`)
- [ ] Railway 관련 내용 제거 또는 "레거시" 표시
- [ ] Missed Job Catch-Up 설명 추가

### Step 10 — 통합 테스트
- [ ] `py main.py --test` 통과
- [ ] 가상 시간으로 boot_catchup 테스트 (07:05 부팅 시 브리핑 발송 확인)
- [ ] 키움 키 없이 시작핏 뉴스 브리핑만 정상 동작 확인
- [ ] 텔레그램 메시지 수신 확인 (시작/브리핑/추천)

---

## 4. 파일 변경 예상 맵

```
sori/
├── config.py                 # 단순화
├── main.py                   # boot_catchup 호출 추가
├── telegram_bot/
│   ├── bot.py               # 변경 없음 (단일 토큰만 사용)
│   └── sender.py            # IS_RAILWAY 분기 제거
├── news/
│   ├── scheduler.py         # → scheduler/ 로 이동 후 제거
│   └── ...
├── scheduler/               # ★ 신규 디렉토리
│   ├── __init__.py
│   ├── jobs.py              # (기존 scheduler.py 난부)
│   ├── catchup.py           # ★ missed job 로직
│   └── setup.py             # JobQueue 등록
├── stock/
│   └── kiwoom_api.py        # 예외 처리 강화
├── data/
│   ├── job_state.json       # ★ 신규 (스케줄 실행 기록)
│   └── last_seen.json       # 기존 유지 (Telethon용)
├── start_sori.vbs           # 수정
└── REVISION_PLAN.md         # 본 파일
```

---

## 5. 아이디어 보관함 (나중에)

- **공휴일 자동 감지**: `pykrx`나 한국천문연구원 API 연동 → 주말 외 공휴일도 skip
- **Telegram Thread ID**: 메시지가 많아질 때 topic 구분 (브리핑/추천/알림)
- **키움 WebSocket fallback**: REST API 지연 시 실시간 시세 우회
- **Docker-compose 로컬**: 의존성 격리 + 재시작 정책 (restart: unless-stopped)

---

## 6. Handoff Block

- **Done**: 현재 구조 분석, 문제 진단, 큰 그림/스텝 문서화 (`REVISION_PLAN.md`)
- **Not done**: 실제 코드 수정 (Phase 1~3 미실행)
- **Next top 3**:
  1. Phase 1 실행: `config.py` → `sender.py` → `main.py` 단순화 (IS_RAILWAY/BOT_ROLE 제거)
  2. `scheduler/` 디렉토리 생성 + `scheduler.py` 분리
  3. `boot_catchup.py` 작성 + `data/job_state.json` 연동
