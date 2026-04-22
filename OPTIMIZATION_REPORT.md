# SORI 프로젝트 최적화 보고서

> 분석 일시: 2026-04-22  
> 대상: `C:\Users\k1203\OneDrive\Desktop\sori` 전체 코드베이스  
> 버전 기준: main.py (4391 bytes), scheduler.py (25735 bytes), screener.py (26049 bytes) 등

---

## 1. 프로젝트 구조 개요

```
sori/
├── main.py                 # 진입점 (로깅, 인코딩, 봇 실행)
├── config.py               # 환경변수 로드 (.env)
├── requirements.txt        # 의존성
├── news/                   # 뉴스 수집·요약·스케줄링
│   ├── channel_reader.py   # Telethon 실시간 채널 감시 → news_db 저장
│   ├── collector.py        # RSS + DART 브리핑 조립
│   ├── rss.py              # RSS 파싱 (한국경제, 연합뉴스)
│   ├── dart.py             # DART 공시 (현재 비활성)
│   ├── news_db.py          # SQLite/PostgreSQL RAG 저장소 (FTS5)
│   ├── summarizer.py       # AI 폭백 체인 (Kimi→Groq→Gemini)
│   ├── digest.py           # 뉴스 다이제스트 (AI 종목별 감성분석)
│   ├── scheduler.py        # 평일 자동 스케줄 (07:00/12:00/14:50/15:00)
│   ├── ner.py              # Aho-Corasick 상장법인명 추출
│   └── theme_news.py       # 테마별 뉴스 수집
├── stock/                  # 주식 데이터·분석·매매
│   ├── data.py             # 데이터 수집 중앙 (키움→pykrx→FDR→네이버)
│   ├── kiwoom_api.py       # 키움 REST API (토큰, 시세, 주문, 조건검색)
│   ├── indicators.py       # 기술적 지표 (RSI, MA, BB, MACD, ATR 등)
│   ├── screener.py         # 오버나이트 스윙 스크리너 (2-Bucket 필터)
│   ├── analyzer.py         # AI 종목 분석 (일반 + 스윙 프롬프트)
│   ├── backtest.py         # T+1 백테스트 + 학습 보고서 DB
│   ├── theme_mapper.py     # 테마그룹 검색 + catch-up 분석
│   └── [기타]              # etf_nav, short_squeeze, volume_screener 등
├── telegram_bot/
│   ├── bot.py              # 명령어 핸들러 (/analyze, /condition 등)
│   └── sender.py           # 메시지 전송 (동기/비동기 분리)
└── data/
    ├── news.db             # 뉴스 RAG (FTS5) — 현재 ~4MB
    └── backtest.db         # 백테스트 + 학습 리포트
```

---

## 2. 핵심 데이터 흐름

```
[텔레그램 채널] ──→ channel_reader ──→ news_db (SQLite/PostgreSQL)
                                              ↑
[RSS] ──→ collector ──→ summarizer ────────┤
                                              ↓
[사용자] ──→ bot.py ──→ analyzer ──→ AI(OpenRouter/Groq/Gemini)
                         ↑    ↓
                    data.py  news_db.search_news(RAG)
                         ↑
              [키움 API] ──→ kiwoom_api.py

[15:00 스케줄] ──→ theme_mapper ──→ screener ──→ analyzer ──→ sender
                         ↑                              ↓
                    data.py (OHLCV)              backtest.db
```

---

## 3. 심각도별 최적화 제안

### 🔴 Critical (즉시 조치 권장)

#### 3.1 동기/비동기 경계 혼란 (`bot.py` ↔ `stock` 모듈)
**문제:** `bot.py`는 async지만 `analyzer.analyze_stock()`, `screener.screen_stocks()` 등 거의 모든 비즈니스 로직이 동기. 매 호출마다 `loop.run_in_executor(None, ...)`을 반복하며 코드가 지저분하고 실수하기 쉬움.

**증거:**
```python
# bot.py (라인 95-96)
news_snippets = await loop.run_in_executor(None, search_news, query, 5)
result = await analyze_stock(query, news_snippets)

# analyzer.py (라인 130-135)
df, fund, investor, realtime = await asyncio.gather(
    loop.run_in_executor(None, lambda: get_ohlcv(code, days=90)),
    ...
)
```

**영향:**
- 이벤트 루프 블로킹 위험 (특히 키움 API 0.3초 지연 + 연속조회 시 수초 대기)
- 동시 분석 요청 2개(`_ANALYSIS_SEMAPHORE`)만 허용하는데, 실제로는 thread pool이 늘어나 메모리/DB 연결 고갈 가능

**최적화 방안:**
1. `stock/` 하위 모든 IO 함수를 `async` 네이티브로 마이그레이션 (aiohttp + aiopg/aiosqlite)
2. 혹은 `ThreadPoolExecutor`를 중앙에서 관리하고 크기 제한 (현재는 default executor 사용)
3. `data.py`의 `@lru_cache`를 `async_lru`로 교체

---

#### 3.2 뉴스 DB 저장 병목 (`channel_reader.py` + `news_db.py`)
**문제:** 실시간 채널 메시지가 들어올 때마다 `_save_to_news_db()`가 동기 실행. 낮에는 초당 수십 건의 속보가 쏟아질 수 있음.

**증거:**
```python
# channel_reader.py (라인 78-108)
def _save_to_news_db(text: str, topic: str):
    # 정규식 + NER + DB INSERT 매번 실행
    codes = re.findall(r'\b\d{6}\b', text)
    companies = extract_companies(text)  # Aho-Corasick (비싸지 않지만)
    save_news(title=text[:200], body=text, ...)  # SQLite 동기 쓰기
```

**영향:**
- 메시지 폭주 시 channel_reader 루프 블로킹 → 텔레그램 이벤트 놓침
- `last_seen.json`은 5초마다만 flush하지만, DB는 매번 씀

**최적화 방안:**
```python
# 배치 큐 도입
_news_queue: asyncio.Queue = asyncio.Queue()

async def _batch_writer():
    while True:
        batch = []
        try:
            while len(batch) < 50:
                item = await asyncio.wait_for(_news_queue.get(), timeout=1.0)
                batch.append(item)
        except asyncio.TimeoutError:
            pass
        if batch:
            await _bulk_save_news(batch)  # executemany 또는 INSERT OR IGNORE 배치
```
- SQLite `PRAGMA journal_mode=WAL;` 이미 활성 중이므로 배치 INSERT + `BEGIN IMMEDIATE` 트랜잭션으로 충분히 빠름
- NER도 배치 처리: `extract_companies_batch(texts: list[str])` 구현

---

#### 3.3 키움 API Rate Limit 연쇄 실패 (`kiwoom_api.py` + `screener.py`)
**문제:** 키움 API는 `_CALL_INTERVAL = 0.3`초로 보호하지만, **연속조회** 시 `_call_all()`이 루프를 돌며 각 호출마다 0.3초씩 누적. 100페이지 연속조회 = 30초 이상 대기.

**증거:**
```python
# kiwoom_api.py (라인 164-184)
def _call_all(api_id, endpoint, data, list_key="list"):
    while True:
        body = _call(api_id, endpoint, data, ...)  # 0.3초 sleep each
        ...
        if body.get("cont-yn") == "Y": continue else: break

# screener.py (라인 448-473)
# ka10066 전 종목 사전 로드 → 연속조회로 수천 건 가져옴
_items = kw._call_all("ka10066", ..., list_key="opaf_invsr_trde")
```

**영향:**
- 15:00 추천 잡 실행 시 키움 API만 30초~2분 소요 → 텔레그램 봇 heartbeat 실패 → Railway 재시작
- `aiohttp`가 아닌 동기 `requests` 사용 중

**최적화 방안:**
1. 키움 API 전용 `asyncio.Semaphore(1)` + `aiohttp` 기반 비동기 클라이언트 구축
2. 연속조회를 병렬화할 수는 없으므로, **캐싱 주기 최적화**:
   - `ka10066` 전 종목 데이터는 장중 1회만 로드, 이후는 메모리 캐시
   - 현재 `data.py`의 `_investor_cache` TTL이 `_TTL_SHORT = 60`초인데, 장중(09:00~15:30)에는 300초로 늘림
3. 키움 API 실패 시 **Circuit Breaker** 패턴 도입 (3회 연속 실패 → 5분간 fallback만 사용)

---

### 🟠 High (단기 개선 권장)

#### 3.4 중앙화되지 않은 캐싱 전략
**문제:** 캐시가 모듈별로 흩어져 있고 TTL 정책이 제각각.

| 모듈 | 캐시 변수 | TTL | 문제 |
|------|----------|-----|------|
| `data.py` | `_ohlcv_cache` | 60초 | tuple 키, 수동 만료 체크 |
| `data.py` | `_fund_cache` | 60초 | 동일 |
| `data.py` | `_investor_cache` | 60초 | 동일 |
| `kiwoom_api.py` | `_master_cache` | 86400초 | 재시작 시 초기화 |
| `kiwoom_api.py` | `_program_cache` | 3600초 | 동일 |
| `digest.py` | `_digest_cache` | 당일 | 프로세스 메모리 |
| `summarizer.py` | `_token_count` | 자정 리셋 | 프로세스 메모리 |

**최적화 방안:**
```python
# cache_manager.py — 중앙 캐시 관리자
from functools import wraps
import time

class CacheManager:
    def __init__(self):
        self._store: dict[str, tuple[float, any]] = {}
    
    def get(self, key: str, ttl: float):
        if key in self._store:
            ts, val = self._store[key]
            if time.time() - ts < ttl:
                return val
            del self._store[key]
        return None
    
    def set(self, key: str, val):
        self._store[key] = (time.time(), val)

# 사용
cache = CacheManager()

def cached(ttl: float):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            key = f"{fn.__name__}:{args}:{sorted(kwargs.items())}"
            hit = cache.get(key, ttl)
            if hit is not None:
                return hit
            result = fn(*args, **kwargs)
            cache.set(key, result)
            return result
        return wrapper
    return decorator
```
- Redis 도입 시 Railway/로컬 겸용으로 TTL 일관성 확보 가능 (단, 추가 의존성)

---

#### 3.5 AI 토큰 낭비 및 순차 처리
**문제:** `summarizer.py`는 동기 호출이며, 15:00 추천 시 종목별로 순차적으로 AI를 호출. 5개 종목 × 2.5초 = 12.5초 순수 대기.

**증거:**
```python
# scheduler.py (라인 406-409)
for i, stock in enumerate(main_stocks, 1):
    ok = await _analyze_and_send(stock, f"[메인 {i}/{len(main_stocks)}]")
    if ok:
        approved_main += 1
```

**최적화 방안:**
```python
# AI 호출 병렬화 (semaphore로 동시 호출 제한)
async def _analyze_parallel(stocks, max_concurrent=2):
    sem = asyncio.Semaphore(max_concurrent)
    async def _with_sem(stock):
        async with sem:
            return await _analyze_and_send(stock, ...)
    return await asyncio.gather(*[_with_sem(s) for s in stocks])
```
- OpenRouter/Groq API 자체가 비동기를 지원하므로 `aiohttp` 기반 클라이언트로 교체 시 훨씬 빠름
- 프롬프트 캐싱: 동일 종목이 재분석 요청될 때 (예: /analyze 커맨드) 이전 결과를 5분간 캐싱

---

#### 3.6 에러 핸들링 코드 중복 ("보일러플레이트 지옥")
**문제:** 거의 모든 함수에서 아래 패턴이 반복됨 (약 30여 곳).

```python
try:
    ...
except Exception as e:
    logger.warning("...")
    try:
        import traceback
        from telegram_bot.sender import send_error_alert
        send_error_alert("...", e, traceback.format_exc())
    except Exception:
        pass
```

**최적화 방안:**
```python
# decorators.py
import functools
import traceback
import logging

logger = logging.getLogger("sori.decorators")

def safe_alert(context: str, alert: bool = True):
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                logger.warning("%s 실패: %s", context, e)
                if alert:
                    try:
                        from telegram_bot.sender import send_error_alert
                        send_error_alert(context, e, traceback.format_exc())
                    except Exception:
                        pass
                raise  # 필요 시 재발생, 또는 기본값 반환
        return wrapper
    return decorator

# 사용
@safe_alert("screener enrich 실패")
def enrich_stock(stock: dict, ...) -> dict:
    ...
```
- 200줄 이상의 중복 코드 제거 가능

---

#### 3.7 프롬프트 하드코딩 → 유지보수 악몽
**문제:** `analyzer.py`의 `build_prompt()`와 `build_swing_prompt()`는 각각 100줄 이상의 f-string으로 하드코딩되어 있음. 지표가 추가될 때마다 프롬프트도 수정해야 하며, 실수로 중괄호 `{}`를 하나 빠뜨리면 런타임 오류.

**최적화 방안:**
```
prompts/
├── system/
│   ├── analyst.txt
│   └── swing_trader.txt
├── templates/
│   ├── stock_analysis.j2
│   └── swing_analysis.j2
└── partials/
    ├── indicators_table.j2
    └── risk_reminder.j2
```
```python
from jinja2 import Environment, FileSystemLoader

_env = Environment(loader=FileSystemLoader("prompts"))
def render_prompt(name: str, **ctx) -> str:
    return _env.get_template(name).render(ctx)
```
- Jinja2는 이미 `requirements.txt`에 없지만 추가 시 프롬프트 버전 관리 및 A/B 테스트 용이

---

#### 3.8 SQLite Write 집중 및 WAL 관리
**문제:** `data/news.db-wal`이 4.1MB로 커짐. `news_db.py`는 매 `save_news()`마다 `session.commit()`을 호출. WAL 모드에서 checkpoint가 자동으로 일어나지만, 너무 잦은 commit은 fsync 비용 증가.

**증거:**
```python
# news_db.py (라인 117-165)
with Session(engine) as session:
    try:
        ...
        session.commit()  # ← 매번
        return last_id or -1
    except Exception as e:
        ...
```

**최적화 방안:**
1. **배치 INSERT**: channel_reader의 메시지를 큐에 모았다가 1초에 1회 `executemany`로 처리
2. **WAL 자동 checkpoint**: `_init_db()`에 `PRAGMA wal_autocheckpoint=100;` 추가 (100페이지마다 자동 체크포인트)
3. PostgreSQL 사용 시 `COPY FROM` 또는 `execute_batch`로 대체

---

### 🟡 Medium (중기 개선)

#### 3.9 종목 마스터 로드 중복 (`data.py` vs `kiwoom_api.py`)
**문제:** `_load_stock_master()`가 `data.py`와 `kiwoom_api.py`에 각각 구현되어 있고 서로 다른 전략 사용.
- `data.py`: 키움 실패 시 FDR fallback, NXT 근사 로직 포함
- `kiwoom_api.py`: 순수 키움 API, `name_to_code` / `code_to_name` 제공

**최적화 방안:**
- `stock/master.py`로 통합. `kiwoom_api.py`는 순수 API 클라이언트 역할만 하고, 상위 추상화는 `master.py`에서 관리.
- FDR fallback은 `kiwoom_api.py`가 아닌 `data.py` 계층에서만 수행.

---

#### 3.10 스크리너 점수 계산 마법의 숫자
**문제:** `screener.py`의 점수 공식에 하드코딩된 가중치와 임계값이 많음.

```python
# screener.py (라인 553-559)
score = (
    supply_score * 0.30 +
    max(0, gap) * 0.20 +
    min(100, tv / 1_000_000_000) * 0.25 +
    min(100, vr * 20) * 0.15 +
    es * 0.10
)
```

**최적화 방안:**
```python
# scoring_config.py
SCREEN_WEIGHTS = {
    "supply": 0.30,
    "catchup_gap": 0.20,
    "trading_value": {"weight": 0.25, "max": 100, "divisor": 1_000_000_000},
    "volume_ratio": {"weight": 0.15, "max": 100, "multiplier": 20},
    "execution_strength": 0.10,
}

HARD_FILTERS = {
    "min_trading_value": 5_000_000_000,
    "sanghan_threshold": 29.0,
    "min_volume_ratio": 2.0,
    "max_rsi_main": 75.0,
    "high_daily_gain": 15.0,
}
```
- 백테스트 결과를 통해 가중치를 자동 튜닝하는 옵션 추가 (grid search 또는 베이지안 최적화)

---

#### 3.11 의존성 버전 고정 및 보안
**문제:** `requirements.txt` 일부 패키지 버전 미고정.

```
pykrx                  # 버전 미고정
finance-datareader     # 버전 미고정
plotly                 # 버전 미고정
pandas                 # 버전 미고정
numpy                  # 버전 미고정
```

**최적화 방안:**
```bash
pip freeze > requirements-lock.txt
```
- CI/CD 환경(Railway)에서는 `requirements-lock.txt` 사용
- `dependabot` 또는 `pip-audit`으로 보안 취약점 주기적 검사

---

#### 3.12 로깅 및 모니터링
**문제:** `sori.log`가 3.2MB로 커짐. 로그 레벨이 전부 `INFO`이며, 구조화된 로깅(메트릭)이 없어 Railway 대시보드에서 장애 원인 파악이 어려움.

**최적화 방안:**
1. JSON 포맷 로깅 옵션 추가 (Railway 환경에서 파싱 용이)
2. Prometheus metrics 노출 (선택사항): `/metrics` 엔드포인트에 뉴스 수집 속도, AI API 지연시간, 키움 API 성공/실패 카운터 노출
3. 로그 로테이션: 현재 5MB×3개로 설정되어 있으나, Railway의 ephemeral disk에서는 불필요. stdout만 사용하도록 분기.

---

#### 3.13 백테스트 DB 스키마 확장성
**문제:** `backtest.db`는 SQLite로 로컬에만 존재. Railway 서버와 로컬 간 데이터 동기화 불가. `learning_reports` 테이블에 `key_lessons`만 TEXT로 저장되어 있어 쿼리로 분석하기 어려움.

**최적화 방안:**
1. `backtest.db`도 PostgreSQL 지원 (`config.py`의 `DATABASE_URL` 공유)
2. `key_lessons`를 정규화된 테이블로 분리:
   ```sql
   CREATE TABLE lessons (
       id INTEGER PRIMARY KEY,
       report_date TEXT,
       category TEXT,  -- 'filter', 'pattern', 'risk'
       lesson TEXT,
       confidence REAL  -- AI가 판단한 확신도 (추후)
   );
   ```

---

### 🟢 Low (선택적 개선)

#### 3.14 `__pycache__` 및 `.pyc` 파일 버전 관리
**문제:** `__pycache__/`가 Git에 커밋되어 있음. `news/__pycache__/`에 Python 3.14 바이트코드가 저장됨.

**조치:**
```bash
git rm -r --cached __pycache__
echo "__pycache__/" >> .gitignore
echo "*.pyc" >> .gitignore
```

---

#### 3.15 Telethon 세션 파일 (`sori_session.session`)
**문제:** SQLite 기반 `.session` 파일이 Git에 포함될 위험. 현재 `.gitignore`에 있지만 확인 필요.

**조치:**
- `.gitignore`에 `*.session` 명시
- Railway 환경에서는 `StringSession` 사용 (이미 구현됨) → 파일 없이 환경변수로 관리

---

#### 3.16 미사용 파일 정리
**문제:** `archive/` 디렉토리에 과거 스크립트가 그대로 남아 있음. `groq_summary_test.json`, `hf_summary_test.json`, `ner_test.json`, `sentiment_test.json` 등 임시 파일이 루트에 존재.

**조치:**
```bash
mkdir tests/fixtures/
mv *_test.json tests/fixtures/
# archive/는 git history에 남기고 삭제, 또는 archive/README.md로 이력 문서화
```

---

## 4. 아키텍처 개선 로드맵

### Phase 1: 안정화 (1~2주)
1. **에러 데코레이터** 도입 → 30+ 곳 중복 제거
2. **배치 뉴스 저장** → channel_reader 지연 시간 90% 감소
3. **키움 API Circuit Breaker** → 연쇄 실패 방지
4. **requirements-lock.txt** 생성

### Phase 2: 성능 (2~4주)
1. **중앙 캐시 관리자** → Redis 또는 싱글톤 메모리 캐시
2. **AI 비동기 클라이언트** → aiohttp 기반 OpenRouter/Groq 호출
3. **스크리너 병렬 enrich** → `asyncio.gather` + semaphore
4. **프롬프트 Jinja2 템플릿화**

### Phase 3: 확장성 (1~2개월)
1. **PostgreSQL 통일** → news_db + backtest_db 동일 DB 사용
2. **구조화 로깅/메트릭** → JSON 로그 + Prometheus exporter
3. **스코어 자동 튜닝** → 백테스트 결과 기반 가중치 최적화
4. **종목별 알림 설정** → 사용자가 관심 종목 등록 시 실시간 push

---

## 5. 예상 효과 정량화

| 지표 | 현재 | 개선 후 (예상) | 방법 |
|------|------|---------------|------|
| 15:00 추천 잡 실행 시간 | 30~120초 | 10~30초 | AI 병렬 + 키움 캐시 TTL 확장 |
| 뉴스 저장 처리량 | ~10건/초 | ~200건/초 | 배치 INSERT + WAL 최적화 |
| 메모리 사용량 | 불명확 (모듈별 캐시) | 예측 가능 | 중앙 캐시 관리자 |
| 코드 중복률 | ~15% (에러 핸들링) | ~3% | 데코레이터 + 템플릿 |
| AI API 비용 | 100% | 70~80% | 프롬프트 캐싱 + 배치 simplify |
| 장애 복구 시간 | 수동 재시작 | 자동 fallback | Circuit Breaker |

---

## 6. 위험도 및 롤백 계획

| 변경 | 위험도 | 롤백 방법 |
|------|--------|----------|
| 에러 데코레이터 | 낮음 | 데코레이터 제거, 원래 코드 복원 |
| 배치 뉴스 저장 | 중간 | `_save_to_news_db` 원래 로직 유지, 플래그로 전환 |
| AI 비동기 마이그레이션 | 높음 | `summarizer.py`를 별도 브랜치에서 개발, 기존 동기 함수는 `_sync` 접미사로 유지 |
| PostgreSQL 통일 | 중간 | SQLite fallback 로직 유지 (이미 구현됨) |

---

*보고서 작성 완료. 구현 우선순위나 특정 항목의 상세 설계가 필요하면 추가 분석 진행 가능.*
