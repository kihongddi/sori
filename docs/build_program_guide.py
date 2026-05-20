# -*- coding: utf-8 -*-
"""
소리(SORI) 프로그램 가이드 HTML 생성기.
실행: 저장소 루트에서  py docs/build_program_guide.py
산출: docs/sori-program-guide.html (Mermaid 인라인·오프라인 단일 파일), 가능 시 docs/sori-program-guide.pdf
"""
from __future__ import annotations

import ast
import html
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "sori-program-guide.html"
PDF_OUT = ROOT / "docs" / "sori-program-guide.pdf"
MERMAID_VENDOR = ROOT / "docs" / "vendor" / "mermaid.min.js"
MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@10.6.1/dist/mermaid.min.js"
SKIP_REL = frozenset({"docs/build_program_guide.py"})
DOC_DATE = date.today().isoformat()

ROOT_ORDER = (
    "main.py",
    "config.py",
    "boot_catchup.py",
    "decorators.py",
    "pre_shutdown.py",
)

# 부 시작 시 폴더 문맥(한 페이지급 블록 중 짧지만 밀도 있게).
PART_BLUEPRINT: dict[int, str] = {
    2: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 프로그램을 켤 때 제일 먼저 거치는 부분입니다.
<code>main.py</code>가 시작·종료·로그·시험 모드를 고르고, <code>config.py</code>가 이름표만 읽으며,
<code>boot_catchup.py</code>가 잠결에 놓친 알람을 메꿉니다.</p>
</div>
""",
    3: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 뉴스·공시·채널·RSS를 모아 장부에 적고 요약 테이블까지 만듭니다.
<code>news/scheduler.py</code>가 하루 일정의 중심이고, 다른 파일은 자료를 모으고, 저장하고, 요약하고, 알림으로 보내는 역할로 나뉩니다.
<a href="#part-9">제9부(종목 추천)</a>는 특히 테마 수집·다이제스트·스크리너 순서와 맞물립니다.</p>
</div>
""",
    4: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 밖에서 오는 문자를 받고 답합니다. <code>/ping</code> 같은 명령은 <code>bot.py</code>가 처리하고,
메시지 쪼개기와 실제 전송은 <code>sender.py</code>가 맡습니다.</p>
</div>
""",
    5: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 가격표·표식·테마 정보를 엮어 점표를 만들고 AI가 쓸 글 재료를 만든 뒤
추천 기록까지 장부 파일에 남깁니다. <a href="#part-9">제9부</a>의 필드 사전은 거의 여기 출력물입니다.</p>
</div>
""",
    6: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> “오늘이 장 열리는 날인가”처럼 달력·휴일 판별을 다른 파일이 공통으로 불러옵니다.</p>
</div>
""",
    7: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 예전 코드·연구 도구·한번 쓰는 스크립트가 모입니다. 실제 매일 돌아가는 루프에서는 덜 타는 폴더입니다.</p>
</div>
""",
    8: """
<div class="part-blurb">
<p><strong>이 부 묶음이 하는 일:</strong> 자동 점검용 작은 장면 재현입니다. 화면에 안 보여도 기능이 깨졌을 때 종소리처럼 울립니다.</p>
</div>
""",
}

# 파일별 추가 설명. 시크릿 값 금지.
EXTRA_GUIDE: dict[str, str] = {
    "main.py": """
  <div class="guide-extra">
  <h4>더 읽기 (참고)</h4>
  <p>프로그램은 보통 <code>py main.py</code>로 시작합니다. 끝날 때 텔레그램 “종료” 메시지도 몇 번 다시 시도하고,
  로그에 비밀번호 같은 값이 새지 않게 가립니다. 운영과 시험을 섞지 말라는 규칙 때문에 시험은 <code>--test</code>만 쓰라고 되어 있어요.</p>
  </div>
""",
    "config.py": """
  <div class="guide-extra">
  <h4>더 읽기 (참고)</h4>
  <p>비밀 값은 변수 이름만 코드에 두고, 실제 내용은 <code>.env</code>에만 두세요.</p>
  </div>
""",
    "boot_catchup.py": """
  <div class="guide-extra">
  <h4>더 읽기 (참고)</h4>
  <p><code>data/job_state.json</code> 과 대조해 놓친 시각표를 따라잡습니다.</p>
  </div>
""",
    "decorators.py": """
  <div class="guide-extra"><h4>더 읽기</h4><p>에러가 났을 때 다시 시도하거나 알림만 보내게 감싸는 패턴입니다.</p></div>
""",
    "pre_shutdown.py": """
  <div class="guide-extra"><h4>더 읽기</h4><p>종료 전 정리 헬프 스크립트입니다.</p></div>
""",
    "news/scheduler.py": """
  <div class="guide-extra">
  <h4>등록된 잡 — 매일 고정 시각</h4>
  <ul class="dense">
    <li><code>job_morning_review</code></li>
    <li><code>job_noon_feedback</code></li>
    <li><code>job_news_digest</code></li>
    <li><code>job_swing_recommendation</code> ← 15:00 (<a href="#part-9">제9부</a>)</li>
    <li><code>job_swing_recommendation_evening</code> ← 19:30</li>
    <li><code>job_close_issue_check</code></li>
    <li><code>job_update_holidays</code> · <code>job_holiday_notice</code></li>
    <li><code>job_month_end_report</code></li>
  </ul>
  <h4>반복 잡 (간격으로 돌아감)</h4>
  <ul class="dense">
    <li><code>job_realtime_alerts</code> — 함수 정의는 <code>news/realtime_alerts.py</code>, <code>setup_jobs</code>에서 약 120초마다 등록. 평일·장 여는 날·08:00~20:00(KST)에서만 안쪽 로직이 돕니다.</li>
    <li><code>job_missed_schedule_catchup</code> — 10분(600초)마다 놓친 일일 잡을 메웁니다. 첫 실행은 약 120초 후부터입니다.</li>
  </ul>
  </div>
""",
    "news/channel_reader.py": """
  <div class="guide-extra"><p>텔레그램 채널 글을 읽어서 <code>data/last_seen.json</code>과 <code>data/news.db</code>에 넣습니다.</p></div>
""",
    "news/news_db.py": """
  <div class="guide-extra"><p>SQLite + 검색용 색인(FTS) 관리입니다.</p></div>
""",
    "news/digest.py": """
  <div class="guide-extra"><p>종목별로 오늘 뉴스 이슈를 묶어둔 캐시입니다. 스크리너의 <code>lookup_news_digest</code>와 짝입니다.</p></div>
""",
    "news/scheduler_state.py": """
  <div class="guide-extra"><p><code>data/daily_recommendations.json</code>·<code>data/job_state.json</code> 등 스케줄·추천과 붙는 JSON 읽기·쓰기와 월말 플래그를 모읍니다.</p></div>
""",
    "news/summarizer.py": """
  <div class="guide-extra"><p>외부 AI를 부르는 부분과, 하루 쓸 분량 제한·잠깐 기억(캐시)·실패 시 다른 모델로 넘어가기까지 한 묶음입니다.</p></div>
""",
    "news/theme_news.py": """
  <div class="guide-extra"><p>테마·종목 이름으로 네이버·구글 뉴스를 더 긁어 <code>data/news.db</code>에 넣습니다.</p></div>
""",
    "news/realtime_alerts.py": """
  <div class="guide-extra"><p><code>job_realtime_alerts</code>가 ETF 괴리, 공포지수, 숏 관련 신호 등을 돌려 봅니다.</p></div>
""",
    "stock/screener.py": """
  <div class="guide-extra"><p><strong>핵심 흐름:</strong> <code>enrich_stock</code> → 버킷 나누기 → <code>select_with_theme_diversify</code>까지.
환경 설정 이름 <code>SCREENER_MIN_VOLUME_RATIO</code>도 여기서 씁니다.</p></div>
""",
    "stock/analyzer.py": """
  <div class="guide-extra">
  <h4>분석·예측·추천 줄이 만나는 네 군데</h4>
  <p><strong>1) 사람이 채팅에서 종목 이름만 던질 때 (<code>analyze_stock</code>)</strong><br/>
  일봉·재무·수급·지금 가격을 동시에 챙기고, 차트 재료 상자(<code>get_all_indicators</code>)와 오버나이트 4방 점표(<code>analyze_overnight_setup</code>)를 붙인 뒤
  <code>build_prompt</code> 로 “긴 레포트용 카드”를 만듭니다. 토론 프로그램이 답하면, 맨 위에 가격·등락·4방 요약 줄을 덧씌워 돌려줍니다. 시간표와 상관없이 쓰는 길입니다.</p>
  <p><strong>2) 오후 세 시 추천이 종목 카드마다 부를 때 (<code>analyze_swing</code>)</strong><br/>
  스크리너가 채운 종목 사전(<code>stock</code>)을 받아 다시 일봉을 읽고 재료 상자를 깝니다. 카드에 없던 4방 결과를 덮어 써 넣고(<code>overnight_technical</code>·점·판정),
  <code>build_swing_prompt</code> 에 맞춰 “오늘 사서 내일 아침·장 초반에 팔 준비” 질문만 하는 짧은 카드를 만듭니다. 토론 프로그램 호출은 글 길이 상한이 더 짧고(<code>max_tokens=700</code>), 실패하면 규칙만으로 짧은 카드(<code>_build_swing_fallback_report</code>)를 대신 씁니다.</p>
  <p><strong>3) 카드 안에 박아 두는 첫 줄 규칙</strong><br/>
  <code>build_swing_prompt</code> 는 반드시 첫 줄을 <code>오버나이트 진입 판단: …</code> 형식으로 쓰라고 시킵니다. 스케줄러는 채팅에 붙는 카드 맨 앞 300글자 안에
  <code>보류</code>·<code>위험</code>·<code>매수 부적합</code>·<code>진입 부적합</code> 이 있는지 봐서, 있으면 장부에 안 남기고 “보류 사유” 메시지만 보냅니다. (사람이 이름만 보낸 긴 분석 글은 이 필터 안 탑니다.)</p>
  <p><strong>4) 카드에 들어 가는 숫자 줄</strong><br/>
  테마 등락·종목 등락 차이, 거래대금·거래량·20일 대비 배수, 체결강도, 버킷 이름, <code>screen_score</code> 와 뉴스/수급/퀀트/테마/리스크 네 칸, 4방 점표 문자열, 과거 교훈 문단까지 한 번에 실어 보냅니다. 자세한 항목 순서는 같은 문서 제9부 D)와 소스의 <code>build_swing_prompt</code> 를 같이 보세요.</p>
  </div>
""",
    "stock/theme_mapper.py": """
  <div class="guide-extra"><p><code>get_rising_themes</code>·<code>get_top_theme_stocks</code>로 15:00과 19:30 추천 무대가 열립니다.</p></div>
""",
    "stock/kiwoom_api.py": """
  <div class="guide-extra"><p>증권사 로그인 토큰, 시세 요청망(REST), 실시간, 조건검색 같은 연결 기능을 한곳에 모았습니다.</p></div>
""",
    "stock/backtest.py": """
  <div class="guide-extra"><p><code>record_recommendation</code>으로 <code>data/backtest.db</code>에 남기고, 다음날 결과·월말·가중치 조정 같은 복기도 여기 있습니다.</p></div>
""",
    "telegram_bot/bot.py": """
  <div class="guide-extra"><p>텔레그램에서 오는 신호 처리 루프와 <code>/ping</code> 같은 사용자 명령을 모아 두는 허브입니다.</p></div>
""",
    "telegram_bot/sender.py": """
  <div class="guide-extra"><p><code>send_message</code>(기다렸다가 보냄)과 <code>send_message_async</code>(바로 비동기)를 섞어 쓰지 말라고 나뉘어 있습니다.</p></div>
""",
}

# 어떤 파일이든 안내가 빈약할 때 쓸 짧은 설명 (시크릿·경로값 금지)
FILE_FALLBACK_EXACT: dict[str, str] = {
    "main.py": "소리 프로그램의 전원 스위치에 가깝습니다. 시작·종료 안내를 보내고, 테스트 모드 따로 받고, 놓친 스케줄을 따라잡는 부품을 여기서 먼저 돌립니다.",
    "config.py": ".env 에 적어 두신 이름표를 읽어와서 온도 조절기처럼 전역 설정을 맞춥니다. 비밀번호 본문은 코드에 안 넣습니다.",
    "boot_catchup.py": "컴퓨터를 껐다 켜서 알람을 놓쳤을 때, 수첩에 적힌 마지막 실행 시각을 보고 ‘지나간 일’을 메꿉니다.",
    "decorators.py": "같은 실수를 반복하지 않게, ‘한 번 더 시도’ ‘조용히 알림만’ 같은 공통 동작을 덮어씌우는 테이프입니다.",
    "pre_shutdown.py": "끄기 직전에 창문 닫듯 짧게 정리하는 작은 스크립트입니다.",
    "news/__init__.py": "news 폴더를 한 덩어리 패키지로 인식시키는 표지입니다.",
    "news/channel_reader.py": "텔레그램 채널에서 새 글이 올라오면 읽어서 수첩(데이터베이스)에 붙여 넣고, 어디까지 읽었는지 책갈피를 갱신합니다.",
    "news/collector.py": "속보·RSS 등 여러 입구에서 글을 모아 한곳으로 보내는 수집기입니다.",
    "news/dart.py": "공시(기업이 제출하는 보고) 쪽 자료를 다루는 부분입니다.",
    "news/digest.py": "오늘 하루 종목별로 뉴스를 한 줄 이슈로 묶어 두는 ‘당일 요약 노트’를 만듭니다. 스크리너가 종목을 볼 때 여기를 먼저 엿봅니다.",
    "news/ner.py": "긴 글 속에서 회사 이름·종목 이름 같은 덩어리만 골라 꺼내는 보조 도구입니다.",
    "news/news_db.py": "뉴스를 칸막이 창고(SQLite)에 넣고, 나중에 단어로 찾을 수 있게 색인을 겁니다.",
    "news/ops_guardrails.py": "알림이 너무 자주 울리거나 숫자가 이상할 때 운영용 카운터·요약을 모읍니다.",
    "news/realtime_alerts.py": "ETF 괴리, 공포지수 등 정해진 조건을 주기적으로 훑어서 조용할 때도 중요한 일만 짧게 알립니다.",
    "news/rss.py": "웹에 올라온 RSS 피드 주소를 정해진 틈에 읽어 옵니다.",
    "news/scheduler.py": "하루 시계표의 본체입니다. 아침·정오·뉴스 묶음·오후 세 시 추천·저녁·마감·월말 등 시간에 맞춰 무엇을 돌릴지 정하지요.",
    "news/scheduler_state.py": "스케줄 상태·추천 JSON 같은 걸 디스크에 남길 때 이름과 형식만 정리합니다.",
    "news/summarizer.py": "외부 AI에게 ‘이걸 줄이고 저걸 줄이게’ 부탁합니다. 호출 순서와 한도 초과 처리가 여기 들어 있습니다.",
    "news/theme_news.py": "테마나 종목 이름으로 검색해서 뉴스를 더 모아 채워 넣습니다. 오후 세 시 추천 직전에 화분에 물 주듯 많이 채워 둡니다.",
    "telegram_bot/__init__.py": "텔레그램 봇 폴더를 패키지로 만드는 이름표입니다.",
    "telegram_bot/bot.py": "사람이 채팅으로 보낸 말줄기를 받아 명령이면 처리하고, 아니면 종목 분석 같은 긴 작업으로 넘깁니다.",
    "telegram_bot/sender.py": "텔레그램 방으로 문자를 넣습니다. 긴 글은 잘게 쪼개고, ‘기다렸다가 보내기’와 ‘바로 나가게 보내기’를 섞어 쓰지 않도록 나뉘어 있습니다.",
    "stock/__init__.py": "stock 폴더 패키지 표지입니다.",
    "stock/data.py": "종목번호 찾기, 일봉 캔들, 실제 지금 값, 재무 블록, 투자자 매매처럼 증권사·웹 네트워크에서 값을 들고 오는 기본 진열대입니다.",
    "stock/indicators.py": "여러 종류의 차트 재료들을 같은 포맷으로 계산해서 한 상자로 모읍니다. 분석 호출에서는 이 상자를 주로 깝니다.",
    "stock/strategy_score.py": "뉴스 말 줄기·거래 활발함·테마 속도처럼 서로 다른 맛을 각각 숫자로 받아서 종합점으로 합합니다. 오후 세 시 버킷과 저녁 점표에 함께 쓰입니다.",
    "stock/overnight_technical.py": "‘오늘 저녁에 샀을 때 내일 아침이 어떨 것 같나’ 같은 짧은 관점만 봐서 네 번호(추세·힘·들쭉날쭉·거래 붐)로 점을 매깁니다. 스크리너와 스윙 분석 글머리 둘 다에 씁니다.",
    "stock/screener.py": "테마 따라 올라온 후보 종목에게 숫자를 붙이고, ‘너무 위험’ ‘조심’ ‘평소 추천’ 통로로 나눕니다.",
    "stock/theme_mapper.py": "증권사 테마표에서 테마 순위와 구성 종목 줄을 들고 와 표에 올린 뒤, 후보 종목 카드 초안을 채웁니다.",
    "stock/theme_diversify.py": "같은 테마만 줄줄이 고르지 않게, 이미 많이 골라진 테마는 가짜로 점을 깎는 방식입니다.",
    "stock/analyzer.py": "종목 이름만 부르면 길게 보는 레포트(일반 장기 관점 분석과 짧게 보는 저녁·다음날 새벽 진입 레포트)를 만듭니다. 외부 AI가 불릴 때 글 줄거리를 재료 상자처럼 꾸립니다.",
    "stock/backtest.py": "‘그때 그 추천’이 다음날·다음달에 어땠는지 점표로 남기고, 패턴 교훈을 조금 고칩니다.",
    "stock/condition_search.py": "증권사 검색 도구 결과를 프로그램 쪽 형식으로 맞춥니다.",
    "stock/account_monitor.py": "모의통장·실계좌 흔적을 들여다보는 줄기가 모여 있습니다. 현재 안전 때문에 자동 매도는 사용자 확인 전에 안 붙도록 되어 있을 때가 많습니다.",
    "stock/trade_review.py": "내가 매매한 줄을 들고 와 규칙을 지켰나 자동으로 짚어보려는 골격이 여기 들어 있습니다.",
    "stock/etf_nav.py": "ETF 순자산 같은 값을 챙깁니다. 실시간 알림 줄과 함께 쓰이기도 합니다.",
    "stock/short_squeeze.py": "공매도·커버링 관련 신호를 모읍니다.",
    "stock/volume_screener.py": "거래량이 들쭉날쭉한 종목 후보 찾기를 돕습니다.",
    "stock/supply_tracker.py": "수급 따라가 보는 보조 모듈입니다.",
    "stock/walkforward_daily_swing.py": "예전 장면을 순서대로 다시 플레이해서 전략이 일관되는지 검사합니다.",
    "stock/kiwoom_api.py": "증권사 회선에 로그인하고, 종목 장부 줄, 시계열, 조건 검색 줄을 프로그램이 읽기 좋게 감싼 큰 줄기입니다.",
    "utils/market_calendar.py": "내일 장이 열리는 날인지, 휴일인지 달력으로 판합니다. 스케줄러 전체가 숨을 고르는 데 참고합니다.",
}


# 심볼 설명 줄이 비어 있을 때도 덮어쓸 수 있는 수동 노트 (짧게, 쉬운 말)
SYMBOL_GUIDE: dict[str, dict[str, str]] = {
    "stock/analyzer.py": {
        "_get_learning_context": "최근 며칠 동안 저장해 둔 추천·결과 교훈 문단을 문자로 묶어 줍니다. 오버나이트(AI 글머리) 맨 아래에 붙여, 과거 실패 패턴을 다시 따라가지 않게 상기합니다.",
        "build_prompt": "텔레그램에서 종목 분석 같은 ‘긴 레포트’를 부를 때 바깥 토론 프로그램(Prompt)에게 넘기는 카드 문자를 만듭니다. 차트 재료·복합 신호·뉴스 목록·손절 구간까지 한 덩어리로 정리합니다.",
        "analyze_stock": "사람이 종목 이름만 적으면, 일봉·재무·수급·지금값·관련 뉴스 줄을 채워 위 카드 문자를 만들고, 토론 프로그램 답변에 오버나이트 4방 점 요약 줄을 더해 채팅으로 돌려줍니다. (추천 스케줄과 무관하게 수동 명령용)",
        "build_swing_prompt": "오후 세 시 스케줄이 불러 쓰는 ‘오버나이트(오늘 사서 내일 일찍 팔 준비)’ 전용 카드입니다. 테마 속도와 종목 속도 차이·거래대금·거래량 배수·체결 흐름·매매 가능 시각 안내·종합 숫자표와 4방 점·뉴스·교훈 문단 순서까지 정해 놓습니다.",
        "analyze_swing": "스크리너가 던진 종목 카드 하나에 대해 다시 차트 블록을 깔아 위 카드 문자를 만들고 토론 프로그램을 부릅니다. 답변이 비면 규칙만으로 요약 카드를 깝니다. 맨 주변에 종목 카드 줄·시점·테마 줄을 헤더로 붙입니다. (스케줄 안에서 통과 여부 검사까지 이어 감)",
    },
    "stock/strategy_score.py": {
        "detect_risk_keywords": "글 안에 ‘소송 파산 같은 자극적인 말줄기가 들어있는지 훑어봐 숫자로 반영합니다.",
        "normalize_weights": "뉴스·수급·퀀트·테마 배분 다섯 줄을 정해 놓았다가 과거 패턴 줄에 맞게 살살 재조립합니다.",
        "score_stock": "한 종목에 대해 숫자 뭉치(거래 활발함·외국 줄·종합 기술 점·테마 속도 들)와 뉴스 문자 줄을 받아 종합점과 네 덩어리 점차를 종이에 적듯 돌려줍니다.",
        "issues_to_news_texts": "다이제스트에서 꺼낸 이슈 줄을 문자열 줄로 깔끔히 바꿉니다.",
    },
    "stock/overnight_technical.py": {
        "analyze_overnight_setup": "종가 들어가 다음날 아침 줄을 노릴 때 쓸 일봉만 보고 네 축 줄로 점을 매긴 다음 ‘적합 조건부 소액 위험 보류’ 줄을 하나로 찍습니다.",
        "format_overnight_card": "위 네 줄 결과를 카톡에 붙여 넣기 좋은 번호 목록 줄로 줄입니다.",
    },
    "news/scheduler.py": {
        "job_swing_recommendation": "오후 세 시에 테마 줄을 가져오고 뉴스를 더 채우고 스크린을 돌린 뒤 AI 스윙 분석 줄을 순서대로 보냅니다. 승인 줄만 채워 추천 수첩에 남습니다.",
        "job_swing_recommendation_evening": "저녁 일곱 시 반에 더 느슨한 테마 줄로 종목 줄을 많이 깔아 점수표만 돌리고 문자로 요약 줄을 줍니다.",
        "job_news_digest": "오후 두 시 오십 분에 종목 줄 이슈 묶음을 다시 깝니다.",
        "job_close_issue_check": "저녁 여덟 시 근처에 그날 세 시 추천 줄에 새 악재 뉴스가 안 붙었는지 간단 줄을 깝니다.",
        "job_realtime_alerts": "본문 처리는 <code>news/realtime_alerts.py</code>에 있습니다. "
        "<code>setup_jobs</code>에서 약 120초마다 돌도록 붙으며, 평일·장 여는 날·08:00~20:00(KST)에서만 안쪽 로직이 실행됩니다.",
    },
    "news/scheduler_state.py": {
        "load_daily_recommendations": "디스크의 <code>data/daily_recommendations.json</code> 통째를 읽어 같은 날 추천 목록과 부가 정보를 돌려줍니다.",
        "save_daily_recommendations": "추천 JSON 통째를 디스크에 덮어씁니다.",
        "save_today_recommendations": "오늘 날짜 키 아래 종목 카드 목록만 병합·저장해 20시 재점검 등이 읽습니다.",
        "load_monthly_report_state": "월말 리포트용 상태 JSON을 읽습니다.",
        "save_monthly_report_state": "월말 리포트 상태를 디스크에 남깁니다.",
        "is_month_end_kst": "한국 달력 기준 말일인지 판별합니다.",
        "record_job_run": "어떤 잡이 마지막으로 언제 돌았는지 <code>data/job_state.json</code> 형태의 이력에 적습니다.",
    },
}


def _folder_fallback_sentence(rel: str) -> str:
    if rel.startswith("tests/") or rel.startswith("archive/tests/"):
        return "자동 회귀 점검 줄입니다. 배포 전이나 수정 후에 같은 장면 재생으로 ‘예전처럼 돌까?’ 확인합니다."
    if rel.startswith("archive/"):
        return "보관 줄입니다. 옛 물건 연구·실험·한번 진단 스크립트가 모여 매일 줄기에서는 덜 타는 경우가 많습니다."
    return "이 저장소의 한 조각 줄입니다. 위 표와 아래 줄 이름을 따라가며 역할 줄을 까보세요."


def _guess_symbol_memo(rel: str, kind: str, name: str) -> str:
    """독스트링이 없을 때 이름 패턴으로 쉽게 짧게."""
    ln = name.lower()
    if name.startswith("test_"):
        return "자동 점검: 정해 둔 입력으로 돌렸을 때 기대 결과가 깨졌나 확인합니다."
    if kind == "클래스":
        return f"연관 상태·메서드를 하나의 이름({name})으로 묶은 틀입니다."
    manual = SYMBOL_GUIDE.get(rel, {}).get(name)
    if manual:
        return manual
    if "analyze_swing" in ln or ln == "analyze_swing":
        return "스크리너 통과 카드와 뉴스를 받아 오버나이트 관점 분석 문자를 만듭니다. 채팅에서 종목만 던질 때 쓰는 일반 분석은 다른 함수입니다."
    if "analyze_" in ln and "swing" not in ln:
        return "데이터를 채워 판단·요약 문자를 만듭니다."
    if "prompt" in ln or (ln.startswith("build_") and "prompt" in ln):
        return "바깥 토론용으로 넘길 긴 카드 문자를, 정해 둔 순서대로 만듭니다."
    # load/save는 get 과 섞지 않음 (잘못 붙던 '증권사에서 가져옴' 방지)
    if ln.startswith("save_today_") or ln.startswith("save_daily") or ln.startswith("save_monthly") or ln.startswith("save_job") or ln.startswith("save_state"):
        return "JSON·상태 같은 형태로 디스크에 남깁니다."
    if ln.startswith("save_"):
        return "디스크나 설정 파일에 값을 씁니다."
    if ln.startswith("load_") or ln.startswith("read_") or ln.startswith("open_state"):
        return "디스크에 저장된 내용을 읽어 구조체로 돌려줍니다."
    if "dedupe" in ln or "dedup" in ln:
        return "같은 키·같은 종목이 겹치지 않게 목록을 정리합니다."
    if "exit" in ln or ln.startswith("_on_") or ln.startswith("on_signal") or "shutdown" in ln:
        return "프로그램 종료 시·시그널 수신 시 짧게 정리하거나 알리는 줄입니다."
    if "last_seen" in ln or "job_state" in ln:
        return "수첩(상태 파일)을 읽거나 갱신해 다음 실행과 이어 붙입니다."
    if ln.startswith("_") and ln != "__init__":
        if "parse" in ln:
            return "문자열·기록 한 덩어리를 날짜나 값으로 바꿉니다."
        return f"같은 파일 안에서만 쓰는 보조 함수({name})입니다. 누가 부르는지 따라가면 역할이 잡힙니다."
    if ln.startswith("job_"):
        return "스케줄에 이름이 붙은 잡입니다. 매일 고정 시각 또는 반복 간격으로 호출됩니다."
    if ln.startswith("format_"):
        return "숫자·사전 묶음을 사람이 읽기 좋은 문자로 바꿉니다."
    if ln.startswith("get_") or ln.startswith("fetch"):
        return "외부 저장소·증권사·웹에서 값을 가져옵니다."
    if "screen" in ln or ln.startswith("score") or ln == "score_stock":
        return "후보 종목에 조건을 적용해 순위·판정 숫자로 돌립니다."
    if "enrich" in ln:
        return "종목 카드에 채울 숫자·설명을 한 번 더 붙입니다."
    if ln.startswith(("handle_", "on_", "_run_", "run_", "dispatch")):
        return "밖에서 들어온 신호나 이벤트를 순서에 맞게 처리합니다."
    return f"`{name}`은 같은 파일 안 연결 관계를 따라가면 역할을 잡을 수 있습니다."


def _symbol_memo_final(rel: str, kind: str, name: str, node: ast.AST) -> str:
    raw = ast.get_docstring(node, clean=False)
    if raw:
        parts: list[str] = []
        for line in raw.splitlines():
            s = line.strip()
            if s:
                parts.append(s)
            if len(parts) >= 4:
                break
        memo = " ".join(parts)
        memo = " ".join(memo.split())
        if len(memo) > 360:
            return memo[:357] + "…"
        return memo
    return _guess_symbol_memo(rel, kind, name)


def _file_intro_esc(rel: str, part_label: str, meta: dict[str, object]) -> str:
    md = str(meta["module_doc"] or "").strip()
    head = str(meta["headline"] or "").strip()
    if md:
        chunk = md[:540] + ("…" if len(md) > 540 else "")
    elif head:
        chunk = head[:620] + ("…" if len(head) > 620 else "")
    else:
        chunk = FILE_FALLBACK_EXACT.get(rel) or _folder_fallback_sentence(rel)
    tail = (
        f"「{part_label}」 기능 묶음의 한 조각입니다. 아래 이름 표를 따라가면 무엇부터 읽으면 되는지 잡히기 시작합니다."
    )
    if rel.startswith("stock/"):
        tail += " 종목 추천 순서까지 보고 싶으면 같은 문서 제9부를 펼치세요."
    return e(chunk + "\n\n" + tail)


def _fmt_code_list(xs: list[str]) -> str:
    return ", ".join(f"<code>{e(x)}</code>" for x in xs) if xs else ""


def _imports_expl_html(rel: str, imports: list[str]) -> str:
    if imports:
        return _fmt_code_list(imports)
    if "__init__.py" in rel:
        return "(대부분의 <code>__init__.py</code> 파일은 비어 있거나 아주 짧아서, 폴더를 한 덩어리로 인식시키는 이름표 역할만 합니다.)"
    return "(맨 위에서 다른 모듈을 <code>import</code> 하지 않는 편입니다. 같은 파일 안에서만 돌거나, 문자열 이름으로 간접 부르는 경우가 많습니다.)"


def _env_expl_html(rel: str, envs: list[str]) -> str:
    if envs:
        return _fmt_code_list(envs)
    return "(이 안에서는 설정 이름표를 거의 직접 열어보지 않습니다. 비밀이 아니라 이름만 다른 파일에서 읽거나, 프로그램이 켜질 때 한번만 챙기는 경우가 많습니다.)"


def _paths_expl_html(rel: str, paths: list[str]) -> str:
    if paths:
        return _fmt_code_list(paths)
    return "(글 안에서 <code>data/...</code> 처럼 저장 위치 문자열을 박아 두지 않아서 검색 패턴에 잘 안 걸립니다. 보통 변수로 넘기거나 공통 헬퍼 한곳만 기억하게 맡깁니다.)"


def _calls_expl_html(rel: str, calls: list[str]) -> str:
    if calls:
        return _fmt_code_list(calls)
    if rel.startswith(("tests/", "archive/tests/")):
        return "(자동 검사 코드는 문자열 패턴 검색으로 잘 안 잡히는 호출이 많습니다. 어떤 상황을 재현하는지 테스트 이름부터 읽어보면 됩니다.)"
    if rel.startswith(("stock/analyzer.py", "stock/screener.py")) or "strategy_score" in rel:
        return "(추천·점수는 한 파일 안 문자열보다 ‘이름표’ 규칙이 중심이라, 자동 패턴에 나오는 호출 목록은 짧을 수 있습니다. 아래 이름 표가 진짜 지도 역할입니다.)"
    return "(자동 패턴으로 잡힌 일반적인 함수 호출 이름이 거의 없습니다. 이름 표 안의 순서와 제9부 흐름을 같이 보는 편이 정확합니다.)"


def e(s: object) -> str:
    return html.escape(str(s), quote=True)


def section_with_memo(
    section_id: str,
    context_label: str,
    inner_html: str,
    *,
    section_classes: str = "chapter-with-memo",
) -> str:
    """본문 왼쪽 + 메모 칸 오른쪽(좁으면 아래로). section_id 가 앵커·저장 키로 쓰입니다."""
    return (
        f'<section id="{e(section_id)}" class="{e(section_classes)}" '
        f'data-context-label="{e(context_label)}">\n'
        f"  <div class=\"chapter-body\">\n{inner_html}\n  </div>\n"
        '  <aside class="chapter-memo-col" aria-label="이 구역 메모">\n'
        '    <div class="memo-col-header">메모</div>\n'
        f'    <textarea class="guide-memo" rows="10" spellcheck="true" '
        "placeholder=\"여기 적은 글은 왼쪽 이 구역과 한 쌍입니다. 위쪽 버튼으로 전부 복사하면 문맥이 붙은 채로 붙여 넣기 할 수 있습니다.\" "
        f'data-memo-key="{e(section_id)}"></textarea>\n'
        f'    <p class="memo-id-hint">이 구역 주소 <code>#{e(section_id)}</code></p>\n'
        "  </aside>\n"
        "</section>\n"
    )


def file_anchor(rel: str) -> str:
    return "file-" + rel.replace("/", "-").replace(".py", "")


def classify(rel: str) -> tuple[int, str]:
    if rel in ROOT_ORDER or ("/" not in rel and rel.endswith(".py")):
        return 2, "프로젝트 루트"
    if rel.startswith("news/"):
        return 3, "뉴스·수집·스케줄"
    if rel.startswith("telegram_bot/"):
        return 4, "텔레그램"
    if rel.startswith("stock/"):
        return 5, "주식·분석·추천"
    if rel.startswith("utils/"):
        return 6, "유틸"
    if rel.startswith("archive/"):
        return 7, "보관 코드"
    if rel.startswith("tests/"):
        return 8, "자동 점검"
    return 2, "기타"


def collect_files() -> list[str]:
    xs: list[str] = []
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if "__pycache__" in p.parts or rel.startswith(".venv"):
            continue
        if rel in SKIP_REL:
            continue
        xs.append(rel)

    def sort_key(r: str) -> tuple:
        pn, _ = classify(r)
        if r in ROOT_ORDER:
            return (pn, 0, ROOT_ORDER.index(r), r)
        return (pn, 1, r)

    return sorted(xs, key=sort_key)


def top_level_symbols(rel: str) -> list[tuple[str, str, str]]:
    path = ROOT / rel
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return [("오류", "(문법 오류)", "파일 맨 앞이 깨져서 목록을 못 읽었습니다.")]
    rows: list[tuple[str, str, str]] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            memo = _symbol_memo_final(rel, "클래스", node.name, node)
            rows.append(("클래스", node.name, memo))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = "비동기 함수" if isinstance(node, ast.AsyncFunctionDef) else "함수"
            memo = _symbol_memo_final(rel, kind, node.name, node)
            rows.append((kind, node.name, memo))
    return rows


def _headline_comments(text: str) -> str:
    lines = text.splitlines()[:40]
    buf: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#!"):
            continue
        if stripped.startswith("#"):
            buf.append(stripped.lstrip("#").strip())
            if sum(len(x) for x in buf) > 450:
                break
        elif buf:
            break
    return " · ".join(buf).strip()


def analyze_file(rel: str) -> dict[str, object]:
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")

    headline = _headline_comments(text)
    try:
        tree = ast.parse(text)
        module_doc = (ast.get_docstring(tree) or "").strip()
    except SyntaxError:
        tree = None
        module_doc = ""

    imports: list[str] = []
    async_cnt = class_cnt = fn_cnt = test_fn = 0
    if tree is not None:
        for node in tree.body:
            if isinstance(node, ast.Import):
                for n in node.names:
                    imports.append(n.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")[0]
                if mod:
                    imports.append(mod)
            elif isinstance(node, ast.ClassDef):
                class_cnt += 1
            elif isinstance(node, ast.AsyncFunctionDef):
                fn_cnt += 1
                async_cnt += 1
                if node.name.startswith("test_"):
                    test_fn += 1
            elif isinstance(node, ast.FunctionDef):
                fn_cnt += 1
                if node.name.startswith("test_"):
                    test_fn += 1

    imports_unique = sorted(set(imports))[:18]

    envs = sorted(
        set(re.findall(r'(?:os\.)?getenv\s*\(\s*["\']([A-Za-z0-9_]+)["\']', text))
        | set(re.findall(r'environ\[["\']([A-Za-z0-9_]+)["\']', text))
    )

    paths = sorted(
        set(re.findall(r'(?:data|docs|archive|tests|news|stock|telegram_bot|utils)/[\w./@-]+', text))
        | set(re.findall(r'["\'](data/[^"\'\\\n]+)["\']', text))
        | set(re.findall(r'Path\(["\']([^"\']+)["\']', text))
    )

    important_call = (
        r"\b(run_bot|send_message(?:_async)?|record_recommendation|screen_stocks|analyze_swing|"
        r"build_swing_prompt|enrich_stock|build_daily_digest|collect_news_|get_rising_themes|get_top_theme_stocks|"
        r"setup_jobs|evaluate_yesterday|get_realtime_price|job_\w+)\b"
    )
    calls = sorted(set(re.findall(important_call, text)))[:26]

    return {
        "headline": headline,
        "module_doc": module_doc,
        "imports": imports_unique,
        "paths": paths[:26],
        "envs": envs[:24],
        "calls": calls,
        "async_count": async_cnt,
        "class_count": class_cnt,
        "fn_count": fn_cnt,
        "test_fn_count": test_fn,
    }


def file_chapter(rel: str, part_label: str) -> str:
    sym = top_level_symbols(rel)
    extra = EXTRA_GUIDE.get(rel, "")
    meta = analyze_file(rel)
    ri = meta["imports"]
    re_ = meta["envs"]
    rp = meta["paths"]
    rc = meta["calls"]
    imports_html = _imports_expl_html(rel, list(ri))
    env_html = _env_expl_html(rel, list(re_))
    paths_html = _paths_expl_html(rel, list(rp))
    calls_html = _calls_expl_html(rel, list(rc))

    fid = file_anchor(rel)

    show_sym_table = len(sym) > 0

    rows = "".join(
        f'<tr id="{e(f"{fid}-s{i}")}"><td>{e(k)}</td>'
        f'<td><a href="#{e(f"{fid}-s{i}")}"><code>{e(n)}</code></a></td>'
        f"<td>{e(m)}</td></tr>"
        for i, (k, n, m) in enumerate(sym[:130])
    )
    if len(sym) > 130:
        rows += f"<tr><td colspan=\"3\">… 나머지 {len(sym) - 130}개는 원본 파일을 직접 보세요.</td></tr>"

    sym_block = ""
    if show_sym_table:
        sym_block = (
            '  <h4>4) 대표 함수·클래스 표</h4>\n'
            f'  <table class="sym"><thead><tr><th>종류</th><th>이름</th><th>역할 요약</th></tr></thead><tbody>{rows}</tbody></table>\n'
        )

    # 표가 없으면 아래 항목 번호를 한 칸씩 당김
    n_after_calls = 5 if show_sym_table else 4
    n_paths = n_after_calls + 1
    n_sched = n_after_calls + 2
    n_debug = n_after_calls + 3
    n_test = n_after_calls + 4

    test_note = ""
    if rel.startswith("tests/") or rel.startswith("archive/tests/"):
        test_note = (
            f"<h4>{n_test}) 테스트 파일로 읽을 때</h4>"
            f"<p>이 파일 안 <code>test_</code> 로 시작하는 테스트 함수: <strong>{meta['test_fn_count']}</strong>개.</p>"
        )

    inner = f"""
  <h3><a href="#{fid}" class="file-title-link"><code>{e(rel)}</code></a></h3>
  <p><strong>1) 역할 한 줄:</strong> 「{e(part_label)}」 영역입니다. 이 파일 안에 정의된 건 함수 {meta["fn_count"]}개 · 클래스 {meta["class_count"]}개 · 비동기 함수 {meta["async_count"]}개입니다.</p>
  <h4>2) 하는 일 (읽기 쉬운 설명)</h4>
  <p>{_file_intro_esc(rel, part_label, meta)}</p>
  <h4>3) 패턴 검색으로 잡힌 호출 이름 (참고)</h4>
  <p>{calls_html}</p>
{sym_block}  <h4>{n_after_calls}) 어디에서 가져오나</h4>
  <p><strong>import 로 보조 도구를 부르는 이름:</strong> {imports_html}</p>
  <p><strong>설정 이름표(<code>.env</code>)에서 여기 안에서 직접 읽는 항목:</strong> {env_html}</p>
  <h4>{n_paths}) 어디에 남기나</h4>
  <p><strong>글 안 문자열에서 잡힌 디스크 경로:</strong> {paths_html}</p>
  <h4>{n_sched}) 시간표·추천과 관계</h4>
  <p>모든 파일이 바로 채팅 화면만 만지진 않습니다. <code>news/scheduler.py</code> 가 정해진 시각에 깨우거나, 켜질 때 <code>main.py</code> 에서 줄을 잡습니다. 종목 후보 순서만 따로 따고 싶다면 <a href="#part-9">제9부</a>를 같이 펼치면 됩니다.</p>
  <h4>{n_debug}) 헷갈릴 때 / 고장 날 때</h4>
  <p><code>sori.log</code>에서 이 파일 이름으로 검색한 뒤, 그 호출 위쪽 코드를 따라가면 원인 추적이 빨라집니다.</p>
  {test_note}
  {extra}
  <p class="back"><a href="#toc-{fid}">↑ 목차</a></p>
"""
    return section_with_memo(
        fid,
        f"파일: {rel}",
        inner.strip(),
        section_classes="chapter-with-memo file-chapter",
    )


def build_nav(files: list[str]) -> str:
    parts: dict[int, list[str]] = {}
    for rel in files:
        pn, _ = classify(rel)
        parts.setdefault(pn, []).append(rel)

    titles = {
        2: "루트",
        3: "news/",
        4: "telegram_bot/",
        5: "stock/",
        6: "utils/",
        7: "archive/",
        8: "tests/",
    }
    blocks = []
    for pn in sorted(parts):
        lis = []
        for rel in parts[pn]:
            fid = file_anchor(rel)
            lis.append(f'<li><a id="toc-{fid}" href="#{fid}"><code>{e(rel)}</code></a></li>')
        blocks.append(f"<li><strong>{e(titles[pn])}</strong><ul>{''.join(lis)}</ul></li>")

    # 본문은 제2부~제8부가 part-num-{n} 에 있지만, 과거 버전은 여기바로가기를 안 넣어 1→9처럼 보였음.
    part_jump = ""
    for pn in sorted(parts):
        if pn < 2 or pn > 8:
            continue
        _, plabel = classify(parts[pn][0])
        part_jump += f'    <li><a href="#part-num-{pn}">제{pn}부 — {e(plabel)}</a></li>\n'

    ov = f"""
    <li><a href="#part-0">제0부 시작</a></li>
    <li><a href="#part-0-diagrams">해부도</a></li>
    <li><a href="#part-1">제1부 시계·저장</a></li>
{part_jump}
    <li><a href="#part-9">제9부 종목 추천</a></li>
    <li><a href="#appendix">부록 이름표</a></li>
    """
    return f"<nav id='nav-main'><h2 id='toc-top'>목차</h2><ul>{ov}<li><strong>파일별</strong><ul>{''.join(blocks)}</ul></li></ul></nav>"


def mermaid_chunks() -> str:
    inner = """
<h2>시스템 해부도 (여러 장, 렌더 안 깨지게)</h2>
<p class="note"><strong>오프라인 도표:</strong> 이 파일 끝에 Mermaid 도표 엔진이 <strong>같이 들어 있습니다</strong>. 인터넷 없이 열어도 아래 네 장이 그려지도록 만들었습니다 (브라우저가 로컬 HTML의 스크립트를 허용해야 합니다).</p>

<h3>도표 A1 — 바깥 → 안 순환</h3>
<pre class="mermaid">
flowchart LR
  ext[바깥채널과증권]
  ingest[모아오기]
  db[(SQLite와JSON)]
  ana[표와점표]
  out[메시지]
  ext --> ingest --> db --> ana --> out
</pre>

<h3>도표 A2 — 폴더끼리 연결</h3>
<pre class="mermaid">
flowchart LR
  subgraph Gnews[G_news]
    n1[스케줄과저장]
  end
  subgraph Gstock[G_stock]
    s1[시세와추천]
  end
  subgraph Gtg[G_telegram]
    t1[봇과전송]
  end
  n1 --> s1 --> t1
</pre>

<h3>도표 B1 — 오후 3시 추천 줄거리 (자세한 건 제9부)</h3>
<pre class="mermaid">
flowchart LR
  TM[테마표]
  SC[스크리너]
  AI[AI글]
  DB[추천장부]
  TG[메시지]
  TM --> SC --> AI --> TG
  SC --> DB
</pre>

<h3>도표 C1 — 디스크에 남는 것</h3>
<pre class="mermaid">
flowchart TB
  A[(news_db)]
  B[(backtest_db)]
  C[(daily_json)]
  D[(job_state)]
  E[(last_seen)]
  F[(sori_log)]
  A -. 뉴스흔적 .-> F
  C -. 추천요약 .-> B
  D -. 시간메모 .-> F
</pre>
<p class="note">한 장에 노드를 너무 많이 넣지 않아서 브라우저에서 도표가 깨질 가능성을 줄였습니다.</p>
"""
    return section_with_memo(
        "part-0-diagrams",
        "해부도 — 시스템 그림 네 장",
        inner.strip(),
    )


def part1_section() -> str:
    inner = f"""
<h2>제1부 — 하루 시계와 디스크</h2>
<table>
<thead><tr><th>시각 KST</th><th>표시 이름</th><th>파이썬에서 부르는 잡 이름</th></tr></thead>
<tbody>
<tr><td>07:00</td><td>아침뉴스요약</td><td><code>job_morning_review</code></td></tr>
<tr><td>10:00</td><td>공휴일업데이트</td><td><code>job_update_holidays</code></td></tr>
<tr><td>12:00</td><td>정오피드백</td><td><code>job_noon_feedback</code></td></tr>
<tr><td>14:50</td><td>뉴스다이제스트</td><td><code>job_news_digest</code></td></tr>
<tr><td>15:00</td><td>오버나이트추천</td><td><code>job_swing_recommendation</code></td></tr>
<tr><td>19:30</td><td>야간시그널탐지</td><td><code>job_swing_recommendation_evening</code></td></tr>
<tr><td>20:00</td><td>장마감재점검</td><td><code>job_close_issue_check</code></td></tr>
<tr><td>20:00</td><td>휴장일안내</td><td><code>job_holiday_notice</code></td></tr>
<tr><td>20:00</td><td>월말리포트</td><td><code>job_month_end_report</code></td></tr>
<tr><td colspan="3"><strong>반복 잡</strong> (고정 시각이 아니라 간격으로 등록됨)</td></tr>
<tr><td>약 2분마다</td><td>실시간알림</td><td><code>job_realtime_alerts</code> — 함수 본체는 <code>news/realtime_alerts.py</code>. 평일·<code>is_market_day</code>·08:00~20:00(KST)에서만 처리.</td></tr>
<tr><td>10분마다</td><td>놓친스케줄복구</td><td><code>job_missed_schedule_catchup</code> — 600초 간격·첫 실행 약 120초 후.</td></tr>
</tbody>
</table>
<p><code>news/scheduler.py</code> · <code>setup_jobs</code> 기준, 동기화 날짜 <strong>{e(DOC_DATE)}</strong>.</p>
<h3>디스크에 남는 파일</h3>
<table><thead><tr><th>경로</th><th>격에 비유하면</th></tr></thead>
<tbody>
<tr><td><code>data/news.db</code></td><td>뉴스 수납장</td></tr>
<tr><td><code>data/backtest.db</code></td><td>추천이 나중에 어떻게 되었나 적어 두는 장부</td></tr>
<tr><td><code>data/daily_recommendations.json</code></td><td>당일 종목 카드 목록지</td></tr>
<tr><td><code>data/job_state.json</code></td><td>알람 수첩</td></tr>
<tr><td><code>data/last_seen.json</code></td><td>채널 책갈피</td></tr>
<tr><td><code>sori.log</code></td><td>실행 일지</td></tr>
</tbody></table>
"""
    return section_with_memo("part-1", "제1부 — 하루 시계와 디스크", inner.strip())


def part9_section() -> str:
    inner = """
<h2>제9부 — 15시·19시 종목 추천</h2>

<div class="part-blurb">
<p><strong>이 글이 따라가는 코드:</strong> <code>news/scheduler.py</code> 안의 <code>job_swing_recommendation</code>(오후 세 시), <code>job_swing_recommendation_evening</code>(저녁 일곱 시 반), <code>job_close_issue_check</code>(저녁 여덟 시) 입니다. 숫자 표·버킷 규칙은 <code>stock/screener.py</code>, <code>stock/strategy_score.py</code>, <code>stock/overnight_technical.py</code>, <code>stock/analyzer.py</code> 를 짝으로 보시면 됩니다.</p>
<p><strong>“추천”이 자동으로 하는 일 / 안 하는 일:</strong> <em>하는 일</em> — 오늘 뜬 테마와 종목을 골라 점수를 매기고, 통과한 종목에 대해 토론 프로그램(바깥 AI)으로 짧은 오버나이트 판단 글을 받아 채팅으로 보냅니다. 진입 기준으로 쓸 가격을 한 번 고정해 두고, SQLite 장부와 당일 JSON 목록에 남깁니다. <em>안 하는 일</em> — 증권사 앱에 매수·매도 버튼을 대신 누르지는 않습니다. 모든 건 참고용 신호입니다.</p>
</div>

<h3>한눈에 보는 시계 (제9부만)</h3>
<ul class="dense">
<li><strong>14:50 <code>job_news_digest</code></strong> — 종목별 이슈 요약표를 만듭니다. 15시 잡은 이 표를 쓰지만, 그 직전에 테마 이름으로 뉴스를 더 긁어 넣고 <code>build_daily_digest</code> 로 표를 다시 깝니다.</li>
<li><strong>15:00 <code>job_swing_recommendation</code></strong> — 아래 A) 단계 전체.</li>
<li><strong>19:30 <code>job_swing_recommendation_evening</code></strong> — 후보를 넓게 펼친 뒤, <strong>당일 15:30(한국 시각) 이후</strong> 기사만 골라 점수를 다시 매기고, 70점 이상인 것 중 위에서부터 최대 3개를 “참고”로 찍습니다. 긴 분석 글은 부르지 않습니다.</li>
<li><strong>20:00 <code>job_close_issue_check</code></strong> — 15시 추천 잡이 끝난 뒤 저장해 둔 <code>daily_recommendations.json</code> 목록을 읽고, 종목마다 15:30 이후 뉴스에 나쁜 말·공시 류 키워드가 붙었는지 훑은 뒤 요약 메시지를 보냅니다.</li>
</ul>

<h3>A) 15:00 <code>job_swing_recommendation</code> — 코드가 하는 순서 그대로</h3>
<ol>
<li>휴장이면 즉시 끝 (<code>is_market_day</code>).</li>
<li>같은 잡이 이미 돌고 있으면 중복 실행을 막고 끝.</li>
<li>채팅으로 “분석 중” 안내 한 줄.</li>
<li>오늘 등락이 큰 테마 목록: <code>get_rising_themes(min_diff=3.0, limit=5)</code>.</li>
<li>그 테마에서 구성 종목 줄: <code>get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, themes=themes)</code>. 비어 있으면 테마만 잡혔는지·종목이 0인지 구분해 경고만 보내고 끝.</li>
<li>테마마다 <code>collect_news_for_theme</code> 로 뉴스를 조금씩 더 모은 뒤(요청 사이에 짧은 쉼), <code>build_daily_digest</code> 로 당일 이슈 표를 다시 만듦.</li>
<li><code>get_digest_metrics</code> — 표 스키마가 안 맞는 항목 수·이슈가 비어 있는 비율이 너무 나쁠 때 운영 경고 문자(필요할 때만).</li>
<li><code>screen_stocks(..., main_top_n=5, high_risk_top_n=3)</code> 로 메인·고위험·초고위험·탈락 통로 나눔.</li>
<li>메인·고위험·초고위험 각각 종목번호 기준 중복 제거.</li>
<li>승인 후보(메인+고위험)에 대해, 이슈 칸(<code>news_issues</code>)이 비어 있는 비율이 너무 높으면 “뉴스 반영률 경고” (후보가 3개 이상일 때만).</li>
<li>세 버킷이 모두 비면 필터링 사유 몇 줄을 붙여 “오늘은 없음” 메시지 후 종료.</li>
<li><code>collect_news_for_stock</code> 로 메인·고위험 종목마다 종목 이름으로 기사 몇 줄 더 채움(테마 글만으로는 검색이 안 되는 걸 보완).</li>
<li>뉴스창고 최신 글 시각이 30분 이상 지났으면 “신선도 경고”(있을 때만).</li>
<li>오늘 테마 요약·버킷 개수 헤더를 채팅으로 한 번 보냄.</li>
<li><strong>각 종목(메인 먼저, 그다음 고위험 순)</strong>: 당일 15:00 시각 기준 가격표를 고정하기 위해 <code>refresh_stock_price_snapshot_for_dispatch</code> 호출 → 종목명·테마명으로 <code>search_news</code> 해 최대 여섯 줄 합치기 → <code>analyze_swing(stock, news_snippets)</code>.</li>
<li>분석 결과가 비었거나 맨 앞에 실패 표시(<code>❌</code>)면 그 종목은 실패로 치고 넘김.</li>
<li><strong>보류 필터:</strong> 채팅용 본문 앞쪽 300글자 안에 <code>보류</code>·<code>위험</code>·<code>매수 부적합</code>·<code>진입 부적합</code> 이 들어 있으면 “AI 판정 보류”로 치고, 이유 줄만 줄여 보냄 — 장부에는 안 넣음.</li>
<li>통과면 <code>current_price</code> 를 정수로 고정(<code>entry_price_locked</code>) → <code>record_recommendation</code> 성공할 때까지 승인 취소(DB 실패 방지).</li>
<li>채팅에는 헤더(시장종류·테마)·고정 진입 기준 가격 줄·토론 결과 첫 줄+불렛 세 개 정도 요약 형태로 쪼개 보냄.</li>
<li><strong>초고위험</strong> 종목은 AI를 부르지 않고 이름·테마·점수·사유 목록만 “관찰용”으로 보냅니다. 다음날 정오 피드백에 넣기 위해 내부 목록에는 함께 둘 수 있습니다.</li>
<li>통과 종목 목록 전체와 초고위험을 합쳐 <code>daily_recommendations.json</code> 에 저장 (20시 재점검·피드백용).</li>
<li>메인·고위험이 있었는데 AI가 모두 보류였다면 보류 요약 보고 문자를 추가로 보냄. 한 건도 없으면 “오늘은 쉬는 날” 안내 등으로 마무리.</li>
</ol>

<h3>B) 15:00 vs 19:30 비교</h3>
<table>
<thead><tr><th>항목</th><th>15:00</th><th>19:30 (<code>job_swing_recommendation_evening</code>)</th></tr></thead>
<tbody>
<tr><td>목적</td><td>장 마친 뒤 “오버나이트” 추천 + 긴 AI 분석까지</td><td>개장 다음날 갭을 본 뒤 참고할 점표 (긴 AI 문장 없음)</td></tr>
<tr><td>테마 기준</td><td>테마 등락 한계 약 <code>min_diff≈3.0</code>, 테마 약 5개 묶음</td><td><code>min_diff≈2.0</code>, 테마 약 8개 묶음</td></tr>
<tr><td>후보 개수</td><td>메인·고위험 모두 적은 편</td><td><code>main_top_n=20</code>, <code>high_risk_top_n=10</code></td></tr>
<tr><td>점수</td><td>스크리너 버킷 + 이어서 AI</td><td>15시 30분쯤까지 모인 뉴스로 <code>score_stock</code>을 통과한 뒤 70점 넘는 것 중 상위 등</td></tr>
</tbody>
</table>

<h3>C) <code>enrich_stock</code>이 종목 정보 표에 채우는 필드 이름</h3>
<p>아래는 코드 안 주석과 대입 내용을 풀어 쓴 것입니다. 과거 시점만 볼 때(<code>as_of</code>)는 일부만 들어 있을 수 있습니다.</p>
<table class="narrow">
<thead><tr><th>필드 이름</th><th>뜻</th><th>출처 한 줄 요약</th></tr></thead>
<tbody>
<tr><td><code>snapshot_ts</code></td><td>숫자를 모아 둔 시각</td><td>시세 붙일 때 넣음</td></tr>
<tr><td><code>price_source</code> / <code>volume_source</code></td><td>가격·거래량 어디서 가져왔는지 이름</td><td>증권사 → 네이버 → 실시간 순 우선순위</td></tr>
<tr><td><code>trading_value</code> · <code>trading_value_str</code></td><td>거래대금</td><td>증권사 또는 네이버 블록</td></tr>
<tr><td><code>volume</code> · <code>prev_volume</code></td><td>오늘 거래량·전일 거래량</td><td>증권사 종목 정보</td></tr>
<tr><td><code>current_price</code> · <code>close_price</code></td><td>지금 보이는 가격·종가 후보</td><td>실시간값이 오면 덮어씀</td></tr>
<tr><td><code>market_cap</code>·<code>market_cap_raw</code></td><td>시가총액</td><td>재무쪽 숫자</td></tr>
<tr><td><code>per</code>·<code>pbr</code>·<code>eps</code> (<code>div</code> 네이버)</td><td>흔히 보는 숫자 지표</td><td>표에 쓸 참고값</td></tr>
<tr><td><code>execution_strength</code></td><td>매수쪽 체결 우세처럼 보이는 정도</td><td>실시간 또는 호가 비율에서 계산</td></tr>
<tr><td><code>execution_strength_source</code></td><td>위 숫자를 어떤 경로로 냈는지</td><td>예: 거래건수·매수비율·캔들</td></tr>
<tr><td><code>inv_foreign</code>·<code>inv_inst</code>·<code>inv_indiv</code></td><td>투자자 유형별 순매수 근삿값</td><td>외국·기관·개인</td></tr>
<tr><td><code>program_net</code>·<code>program_ratio</code></td><td>프로그램 매매 관련값</td><td>증권사 호출 결과</td></tr>
<tr><td><code>overnight_technical</code></td><td>오버나이트용 기술 해석 묶음(네 방향)</td><td><code>analyze_overnight_setup</code></td></tr>
<tr><td><code>overnight_score</code> · <code>overnight_verdict</code></td><td>점수와 한 줄 판결</td><td>위와 같은 블록</td></tr>
<tr><td><code>volume_ratio20</code></td><td>최근 20일 평균 거래량 대비 오늘 배수</td><td>오늘 나누기 평균</td></tr>
<tr><td><code>ma5</code> · <code>above_ma5</code></td><td>5일 이동평균·그 위에 있는지 여부</td><td>캔들(시가고저종)</td></tr>
<tr><td><code>rsi</code></td><td>14일 RSI 흔한 버전</td><td>지표 계산기</td></tr>
<tr><td><code>is_sanghan</code></td><td>상한가 근처로 분류되는지</td><td>등락률 문턱</td></tr>
<tr><td><code>catchup_gap</code></td><td>테마 등락에서 종목 등락을 뺀 간격</td><td>“테마는 올랐는데 종목은 덜 올라옴” 같은 뒷북 정도</td></tr>
<tr><td><code>trading_hours</code></td><td>밤 시간대 포함해 매매 가능한 안내 문자열</td><td>종목 종류에 따라 다름</td></tr>
<tr><td><code>screen_stocks</code> 다음 단계 필드들</td><td><code>screen_score</code>, <code>score_breakdown</code>, 버킷 이름, <code>news_issues</code> 등</td><td>점수 규칙·버킷 나누기</td></tr>
</tbody></table>

<h3>D) <code>build_swing_prompt</code>에 실리는 내용(AI에게 넘기는 초안 재료)</h3>
<p>함수 받는 값과 근처에서 읽히는 이름을 차례로 엮습니다. 예: 테마명·종목명·등락률·거래대금 글자·거래량·<code>volume_ratio20</code>·<code>execution_strength</code>·가격 묶음·<code>trading_hours</code> 블록·지표 묶음(<code>ind</code>: 이동평균·RSI·밴드·MACD·변동폭·거래량 해석·수급)·뉴스 목록·오버나이트 카드·버킷·<code>screen_score</code>·점수 세목.</p>
<p>항목 순서까지 따라가려면 <a href="#file-stock-analyzer"><code>stock/analyzer.py</code></a> 원문 편집기에서 같은 순서로 펼쳐 보세요.</p>

<h3>E) “숫자로 고정된” 스케줄 인자 (<code>news/scheduler.py</code> 기준)</h3>
<table class="narrow">
<thead><tr><th>구분</th><th>15:00 오버나이트</th><th>19:30 야간 시그널</th></tr></thead>
<tbody>
<tr><td>상승 테마 임계</td><td><code>get_rising_themes(min_diff=3.0, limit=5)</code></td><td><code>get_rising_themes(min_diff=2.0, limit=8)</code></td></tr>
<tr><td>구성 종목 묶기</td><td><code>get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, themes=themes)</code> — 테마당 기본 최대 10종까지 펼침(<code>stocks_per_theme</code> 기본값)</td><td><code>get_top_theme_stocks(top_themes=8, min_theme_diff=2.0, themes=themes)</code> 동일</td></tr>
<tr><td>스크리너 상한</td><td><code>screen_stocks(..., main_top_n=5, high_risk_top_n=3)</code></td><td><code>main_top_n=20, high_risk_top_n=10</code> 후 <code>main+high_risk</code>만 이어 사용</td></tr>
<tr><td>종합점 컷</td><td>(버킷·AI 단계에서는 고정 컷 없음 — 아래 필터·정렬 참고)</td><td><code>cutoff = 70.0</code> — <code>score_stock(...)</code> 총점 70 미만 탈락, 이상 중 상위 3개까지 “통과”로 표시</td></tr>
<tr><td>19:30 뉴스 범위</td><td>—</td><td>당일 15:30(KST) 이후 news_db 에 쌓인 기사 중, 제목·본문에 종목명 또는 테마명이 포함된 것만 점수에 넣음</td></tr>
</tbody></table>
<p class="note">테마 쪽에서 후보가 15종 미만이면 <code>theme_mapper.get_top_theme_stocks</code> 안에서 등락 임계를 2.0%·1.0%·0.5% 순으로 낮추고 테마 개수 한도를 넓혀 다시 긁습니다(기본 상수 <code>MIN_THEME_CANDIDATES=15</code>, <code>MAX_THEME_EXPAND=15</code>, 환경변수 <code>THEME_MIN_CANDIDATES</code>·<code>THEME_MAX_EXPAND</code>로 덮어쓰기 가능).</p>

<h3>F) <code>screen_stocks</code> — 상수·환경 (<code>stock/screener.py</code>)</h3>
<table class="narrow">
<thead><tr><th>이름</th><th>값</th><th>역할</th></tr></thead>
<tbody>
<tr><td><code>MIN_TRADING_VALUE</code></td><td>5,000,000,000원 (50억)</td><td>당일 거래대금이 이보다 작으면 초고위험(사실상 제외) 버킷</td></tr>
<tr><td><code>SANGHAN_THRESHOLD</code></td><td>29.0 (%)</td><td>종목 당일 등락률(<code>stock_diff</code>)이 이 값 이상이면 “상한가 구간”으로 보고 초고위험</td></tr>
<tr><td><code>MIN_VOLUME_RATIO</code></td><td>환경변수 <code>SCREENER_MIN_VOLUME_RATIO</code>, 기본 <strong>1.5</strong></td><td><code>volume_ratio20</code>(20일 평균 거래량 대비 오늘 배수)가 이보다 작으면 초고위험</td></tr>
<tr><td><code>MAX_RSI_MAIN</code></td><td>75</td><td>14일 RSI가 초과하면 “과매수” 경고 → <strong>고위험</strong> 버킷(제외는 아님)</td></tr>
<tr><td><code>HIGH_DAILY_GAIN</code></td><td>15.0 (%)</td><td>당일 등락률이 이 이상이면 “급등” 경고 → 고위험 버킷</td></tr>
<tr><td><code>MIN_CATCHUP_GAP</code></td><td>3.0 (주석·상수)</td><td>현재 필터에서 직접 쓰이지는 않음. 대신 <code>catchup_gap</code>은 아래 <code>score_stock</code>의 “테마” 점수에 섞임</td></tr>
</tbody></table>

<h3>G) 버킷 나누기 — 초고위험 / 고위험 / 메인</h3>
<p><strong>초고위험 (<code>ultra_high_risk</code>)</strong> — 아래 중 하나라도 걸리면 여기로 보내고, 최종 반환 시 상위 <strong>2종</strong>만 붙여 둠(나머지는 로그·필터 사유용).</p>
<ul class="dense">
<li>상한가 구간: <code>stock_diff ≥ 29%</code></li>
<li>거래대금 부족: <code>trading_value &lt; 50억</code></li>
<li>거래량 부족: <code>volume_ratio20 &lt; MIN_VOLUME_RATIO</code> (기본 1.5배)</li>
<li>외국인·기관 둘 다 순매도: <code>inv_foreign &lt; 0</code> 이고 <code>inv_inst &lt; 0</code></li>
<li>종가가 5일선 아래: <code>above_ma5 == False</code></li>
<li>뉴스 이슈에 악재 키워드: 이슈 문자열에 <code>유상증자, 유증, 오너리스크, 불법, 조사, 압수수색, 회생, 파산, 손실, 적자, 분식회계, 배임, 횡령, 감사보고, 제재, 소송, 배상, 청구, 상장폐지, 퇴출</code> 등이 포함되면(코드에 정의된 집합 전체) 한 건이라도 있으면 초고위험</li>
</ul>
<p><strong>고위험 (<code>high_risk</code>)</strong> — 초고위험은 아니지만 아래 <strong>경고</strong>가 하나라도 있으면.</p>
<ul class="dense">
<li><code>RSI &gt; 75</code></li>
<li>당일 등락률 <code>≥ 15%</code></li>
<li>오버나이트 4축 판정 <code>overnight_verdict == "위험"</code> → “오버나이트 기술엔진 위험 (점수)” 경고</li>
<li><code>overnight_verdict</code>가 <code>보류</code> 또는 <code>데이터 부족</code> → 같은 식으로 경고 문구만 붙음(초고위험은 아님)</li>
</ul>
<p><strong>메인 (<code>main</code>)</strong> — 위 초고위험·고위험 조건에 해당하지 않으면 기본 추천 풀.</p>

<h3>H) 버킷 안에서의 순서·최종 고르기</h3>
<ul class="dense">
<li>각 종목에 대해 먼저 <code>score_stock(...)</code>로 총점을 내고, 그 값을 <code>screen_score</code>에 넣은 뒤, <strong>총점 내림차순</strong>으로 풀을 정렬합니다.</li>
<li>메인·고위험 풀은 <code>select_with_theme_diversify</code>로 골라 냅니다. 같은 테마에서 이미 고른 개수에 따라 가짜로 점수를 깎습니다 — 0번째 0점, 1번째 -4, 2번째 -10, 3번째 이상 -18 (<code>theme_diversify.py</code>의 <code>_THEME_PENALTY_BY_PRIOR_COUNT</code>).</li>
<li><code>screener.py</code> 맨 위 주석에 “수급 30% + 갭 20% + …” 식의 비율이 적혀 있으나, <strong>실제 정렬 키는 <code>screen_score</code>(=전략 총점) 하나</strong>입니다. 주석과 다르면 코드 쪽이 맞습니다.</li>
</ul>

<h3>I) 공통 종합점 <code>score_stock</code> (<code>stock/strategy_score.py</code>)</h3>
<p>가중치 뼈대(적응 전): 뉴스 25 · 수급(거래량·체결·투자자) 30 · 퀀트 20 · 테마 15 — 합이 90이 되도록 안에서 다시 비율 맞춤. 선택 인자 <code>adaptive</code>가 있으면 종목별로 배율만 곱한 뒤 다시 90 기준으로 맞춥니다(<code>get_blended_adaptive_weight_adjustments</code> 등).</p>
<table class="narrow">
<thead><tr><th>블록</th><th>어떻게 계산되는지</th><th>상한</th></tr></thead>
<tbody>
<tr><td>뉴스</td><td>넘긴 뉴스 문자들에서 긍정 키워드(<code>수주, 호재, 계약, 실적개선, 상향, 승인, 돌파, 흑자</code> 등)와 부정 키워드(<code>유상증자, 소송, 압수수색, 적자, 파산</code> 등)를 세서, <code>(pos - neg + 2) / 4</code>에 비례해 뉴스 배점 상한까지 올림</td><td>가중 뉴스 한도</td></tr>
<tr><td>수급·체결</td><td><code>flow_raw = min(1, volume_ratio20/3)*0.45 + min(1, execution_strength/100)*0.35 + (외국·기관 둘 다 순매수면 0.2, 한쪽만 0.08, 없으면 0)</code> 후 수급 배점 상한까지</td><td>가중 flow 한도</td></tr>
<tr><td>퀀트</td><td><code>overnight_score</code>가 있으면 그 값을 0~100 → 0~1로 줄여 반영. 없으면 RSI 구간과 <code>above_ma5</code>로 0~1 근삿값(예: RSI 50~70이면 1.0, 70초과 75까지 0.65, 40미만 0.55 등) 후 퀀트 상한까지</td><td>가중 quant 한도</td></tr>
<tr><td>테마</td><td><code>theme_diff</code>는 최대 4%까지로 잘라 쓴 뒤, 테마등락/6·종목등락/8·catchup_gap/8에 각각 가중치 0.35·0.35·0.30을 곱해 0~1로 만든 다음 테마 상한까지</td><td>가중 theme 한도</td></tr>
<tr><td>리스크 패널티</td><td>부정 키워드 2건 이상 -12점, 1건 -6점; 당일 종목 등락률 ≥20%면 추가 -3점; 합산 하한 -15</td><td>−15~0</td></tr>
</tbody></table>
<p>총점 = 위 네 덩어리 + 리스크(음수), 소수 첫째 자리까지 반올림.</p>

<h3>J) 오버나이트 전용 4축 점수 <code>analyze_overnight_setup</code> (<code>stock/overnight_technical.py</code>)</h3>
<p>일봉(OHLCV)으로 추세·모멘텀·변동성·거래량 흐름 네 덩어리 점수를 더해 0~100에 가깝게 만든 뒤, “위험 플래그”가 있으면 판정을 내립니다.</p>
<ul class="dense">
<li>추세 상한 30점: 예) 가격이 EMA20 위 +8, EMA20&gt;EMA50 +8, EMA50&gt;EMA200 +5, EMA20 기울기 양수 +5, EMA20과의 이격 0~8% +4, 이격 14% 초과는 과열 메모만</li>
<li>모멘텀 상한 25점: RSI 구간별(55~68 최적 +10 등), MACD 히스토그램·기울기·시그널선 교차에 가산</li>
<li>변동성 상한 20점: 볼린저 %B 위치, ATR%, 밴드 스퀴즈 등</li>
<li>거래량·흐름 상한 25점: 20일·5일 거래량 비율, OBV 우상향, 20일 VWAP 대비 가격, 당일 등락률(12% 이하 +3, 18% 초과는 과열 메모)</li>
<li><strong>판정</strong>: 총점 ≥75 이고 “치명 위험 플래그”가 없으면 <code>종가 진입 적합</code> · 62 이상이고 위험 깃발 ≤1개면 <code>조건부 진입</code> · 50 이상이고 치명 없으면 <code>소액/관찰</code> · 치명 플래그 있으면 <code>위험</code> · 그 밖 <code>보류</code>. 스크리너는 이 판정을 고위험 경고에만 연결합니다.</li>
</ul>

<h3>K) 19:30 알림 문구에 쓰이는 배점 라벨</h3>
<p>텔레그램에 그대로 찍히는 줄: “뉴스25 · 수급30 · 퀀트20 · 테마15 · 리스크(−15) / 적응 샘플 N건”. 이는 위 공식과 동일 계열입니다.</p>

<h3>L) 참고 — <code>enrich_stock</code> 안에서 채워지는 지표</h3>
<ul class="dense">
<li>가격·거래량: 키움 종목 정보 → 실시간 스냅샷 덮어쓰기 → 실패 시 네이버</li>
<li>체결 강도: 실시간 체결 강도 → 없으면 호가 매수 비율 → 둘 다 중립이면 OHLCV (종가-저가)/(고가-저가)×100</li>
<li><code>volume_ratio20</code>: 최근 일봉 20거래일 평균 대비 오늘 거래량(OHLCV 마지막 봉; 0이면 전일 거래량 등으로 보정)</li>
<li>RSI(14)·MA5·<code>above_ma5</code>: 최근 일봉</li>
<li><code>overnight_*</code>: 같은 일봉으로 4축 분석 결과</li>
</ul>

<h3>M) <code>analyze_swing</code> 안쪽에서 일어나는 일 (스케줄이 기다리는 결과)</h3>
<ul class="dense">
<li>종목번호로 일봉·재무·5일 수급을 다시 읽고 차트 재료를 깝니다.</li>
<li>추천 시각 가격(스케줄러가 방금 고친 스냅샷)과 일봉으로 4방 점표를 만든 뒤, 그 결과를 종목 사전에 다시 박아 넣습니다.</li>
<li><code>build_swing_prompt</code> 로 토론용 카드를 만든 뒤 <code>call_ai</code> 를 부릅니다. 답이 비면 규칙 기반 요약으로 메웁니다.</li>
<li>채팅으로 나갈 본문은 “시장 표기·테마·거래대금·체결강도 출처·매수 마감 시각” 줄이 먼저 오고, 그 아래에 토론 프로그램 글이 붙습니다.</li>
<li>스케줄러는 이 전체 문자열에서 앞부분을 잘라 “보류 단어가 있나”만 본 뒤 장부 기록 여부를 갈라 탑니다.</li>
</ul>

<h3>N) 20:00 <code>job_close_issue_check</code> 가 하는 일 (제9부 후속)</h3>
<ul class="dense">
<li>같은 날 저장해 둔 <code>daily_recommendations.json</code> 목록을 읽습니다.</li>
<li>각 종목에 대해 그날 15:30 이후 뉴스만 골라 종목명 또는 테마명이 들어간 기사를 모읍니다.</li>
<li>제목·본문에 “공시·실적·소송·압수…” 같은 중간 위험 단어나 “하향·적자·취소…” 같은 부정 단어가 붙었는지 세고, 종목마다 한 줄 상태(이슈 없음 / 이슈 감지 / 언급만 증가)를 채팅으로 이어 붙입니다.</li>
<li>끝부분에 운영 가드레일 요약 문자를 더 보냅니다.</li>
</ul>

"""
    return section_with_memo("part-9", "제9부 — 15시·19시 종목 추천", inner.strip())




def _collect_repo_getenv_names() -> set[str]:
    """저장소 전체 파이썬에서 getenv / environ['NAME'] 문자열 패턴 스캔."""
    names: set[str] = set()
    here = Path(__file__).resolve()
    for p in ROOT.rglob("*.py"):
        if "__pycache__" in p.parts or ".venv" in p.parts:
            continue
        try:
            if p.resolve() == here:
                continue
        except OSError:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        names |= set(re.findall(r'(?:os\.)?getenv\s*\(\s*["\']([A-Za-z0-9_]+)["\']', text))
        names |= set(re.findall(r'environ\[["\']([A-Za-z0-9_]+)["\']', text))
    return names


def appendix_html() -> str:
    cfg = (ROOT / "config.py").read_text(encoding="utf-8")
    names_cfg = sorted(set(re.findall(r"^([A-Z][A-Z0-9_]+)\s*=\s*os\.getenv", cfg, re.M)))
    repo_env = _collect_repo_getenv_names()

    extras = sorted(
        set(names_cfg)
        | repo_env
        | {
            "SCREENER_MIN_VOLUME_RATIO",
            "OPENROUTER_MODEL",
            "OPENROUTER_DAILY_LIMIT",
            "AI_CACHE_TTL_SEC",
        }
    )
    lis = "".join(f"<li><code>{e(n)}</code></li>" for n in extras)
    inner = f"""
<h2>부록 — 설정 이름만 (실제 비밀 값은 적지 마세요)</h2>
<p><code>.env</code>에는 “이름=값” 형태로만 두세요.</p>
<p class="note">이 목록은 <code>config.py</code>의 이름·저장소 전체 <code>getenv</code>·일부 빈번 변수를 스캔해 합친 것입니다. 동적 문자열로 이름을 만들면 여기 안 잡힐 수 있어 <strong>전체 목록이라고 보긴 어렵습니다</strong>.</p>
<ul>{lis}</ul>
<p>빠진 이름은 편집기에서 저장소 검색(<code>getenv</code>)으로 찾거나, 해당 파일 맨 위 주석을 보세요.</p>
"""
    return section_with_memo("appendix", "부록 — 설정 이름표(.env 키 이름만)", inner.strip())


def main_styles() -> str:
    return """
<style>
  :root {
    --bg: #0f1117;
    --surface: #161922;
    --surface2: #1c212c;
    --border: #2e3548;
    --text: #e8eaef;
    --muted: #9aa4b8;
    --link: #7eb8ff;
    --link-hover: #b3d4ff;
    --accent: #3d84f5;
    --code-bg: #0a0c10;
    --memo-bg: #12151d;
    --memo-border: #3d4356;
    --nav-bg: #12151c;
  }
  html { color-scheme: dark; }
  body {
    font-family: "Segoe UI Variable", system-ui, "Segoe UI", "Malgun Gothic", "Apple SD Gothic Neo",
      "Noto Sans KR", sans-serif;
    margin: 0;
    line-height: 1.62;
    font-size: 15px;
    color: var(--text);
    background: var(--bg);
    letter-spacing: 0.01em;
  }
  #layout { display: flex; align-items: flex-start; gap: 1rem; max-width: 1320px; margin: 0 auto; padding: 0 0.85rem 2.5rem; }
  #nav-main {
    flex: 0 0 252px;
    position: sticky; top: 0; align-self: flex-start;
    max-height: 100vh;
    overflow: auto;
    font-size: 0.8rem;
    border-right: 1px solid var(--border);
    padding: 0.55rem 0.65rem 2rem 0;
    background: var(--nav-bg);
  }
  #nav-main h2 { font-size: 1rem; color: var(--text); margin-top: 0; border-bottom-color: var(--border); }
  #nav-main ul { padding-left: 0.95rem; margin: 0.2rem 0; list-style-position: outside; color: var(--muted); }
  #nav-main code { font-size: 0.72rem; word-break: break-all; background: var(--code-bg); padding: 0.06em 0.25em; border-radius: 3px; }
  #nav-main a { color: var(--link); text-decoration: none; }
  #nav-main a:hover { color: var(--link-hover); text-decoration: underline; }
  #content { flex: 1; min-width: 0; padding: 0 0 3rem 0; }
  .memo-global-bar {
    display: flex; flex-wrap: wrap; align-items: center; gap: 0.65rem 1rem;
    padding: 0.65rem 0.85rem;
    margin-bottom: 1.1rem;
    background: var(--surface2);
    border: 1px solid var(--border);
    border-radius: 8px;
    position: sticky;
    top: 0;
    z-index: 21;
    font-size: 0.82rem;
  }
  .memo-global-bar .memo-global-title { font-weight: 700; color: var(--accent); letter-spacing: 0.03em; }
  .memo-global-bar .memo-global-hint { color: var(--muted); flex: 1 1 200px; min-width: 10rem; }
  .memo-btn-primary, .memo-btn-ghost {
    font: inherit;
    cursor: pointer;
    border-radius: 6px;
    padding: 0.35rem 0.85rem;
  }
  .memo-btn-primary { background: var(--accent); color: #fff; border: none; }
  .memo-btn-primary:hover { filter: brightness(1.07); }
  .memo-btn-ghost { background: transparent; border: 1px solid var(--border); color: var(--muted); }
  .memo-btn-ghost:hover { color: var(--text); border-color: var(--muted); }
  .chapter-with-memo {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(220px, 300px);
    gap: 1rem 1.25rem;
    align-items: start;
    margin-bottom: 1.35rem;
    scroll-margin-top: 0.6rem;
  }
  .chapter-body { min-width: 0; }
  .chapter-memo-col {
    position: sticky;
    top: 3.75rem;
    align-self: start;
    background: var(--memo-bg);
    border: 1px solid var(--memo-border);
    border-radius: 8px;
    padding: 0.55rem 0.65rem 0.65rem;
  }
  .memo-col-header { font-size: 0.76rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin-bottom: 0.35rem; }
  .guide-memo {
    width: 100%; box-sizing: border-box;
    min-height: 8rem;
    resize: vertical;
    font-family: inherit;
    font-size: 0.86rem;
    line-height: 1.47;
    color: var(--text);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 0.5rem;
  }
  .guide-memo:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
  .memo-id-hint { font-size: 0.72rem; color: var(--muted); margin: 0.4rem 0 0 0; }
  .memo-id-hint code { font-size: inherit; background: var(--code-bg); padding: 0.06em 0.25em; border-radius: 3px; }
  h1 { font-size: 1.55rem; font-weight: 650; letter-spacing: -0.02em; }
  h2 { font-size: 1.15rem; border-bottom: 1px solid var(--border); padding-bottom: 0.35rem; padding-top: 0.95rem; margin-top: 0.35rem; }
  h3 { font-size: 1.02rem; }
  table { border-collapse: collapse; width: 100%; font-size: 0.875rem; }
  th, td { border: 1px solid var(--border); padding: 0.4rem 0.5rem; text-align: left; vertical-align: top; }
  th { background: var(--surface2); font-weight: 600; color: var(--text); }
  table.narrow { font-size: 0.82rem; }
  table.sym td code { font-size: inherit; background: var(--code-bg); padding: 0.05em 0.2em; border-radius: 3px; }
  a { color: var(--link); }
  a:hover { color: var(--link-hover); }
  .file-title-link { text-decoration: none; color: var(--text); border-bottom: 1px dotted var(--muted); }
  .file-title-link:hover { color: var(--link); border-bottom-color: var(--link); }
  table.sym td a { text-decoration: none; color: var(--link); }
  table.sym td a:hover { text-decoration: underline; }
  code { background: var(--code-bg); padding: 0.08em 0.32em; border-radius: 4px; font-size: 0.91em; }
  pre.mermaid {
    background: var(--surface);
    border: 1px solid var(--border);
    padding: 0.7rem 0.85rem;
    overflow: auto;
    font-size: 0.78rem;
    border-radius: 6px;
  }
  section.file-chapter .chapter-body { border-top: 1px dashed var(--border); padding-top: 0.65rem; margin-top: 0.4rem; }
  section.intro-chapter h1 { margin-top: 0; }
  section.part { margin-bottom: 0.85rem; }
  .guide-extra { background: rgba(61, 132, 245, 0.08); border-left: 3px solid var(--accent); padding: 0.5rem 0.68rem; margin-top: 0.48rem; border-radius: 0 6px 6px 0; }
  .guide-extra h4 { margin: 0.25rem 0 0.3rem 0; font-size: 0.95rem; color: var(--text); }
  .part-blurb { border: 1px solid var(--border); padding: 0.55rem 0.7rem; margin-bottom: 0.55rem; background: var(--surface); border-radius: 8px; }
  ul.dense { margin: 0.25rem 0; padding-left: 1.15rem; }
  .back { font-size: 0.83rem; color: var(--muted); }
  .note { font-size: 0.82rem; color: var(--muted); }
  @media (max-width: 960px) {
    #layout { flex-direction: column; padding: 0 0.65rem 2rem; }
    #nav-main { position: relative; max-height: none; width: 100%; border-right: none; border-bottom: 1px solid var(--border); }
    .chapter-with-memo { grid-template-columns: 1fr; }
    .chapter-memo-col { position: static; }
  }
  @media print {
    body { background: #fff; color: #111; }
    .memo-global-bar, .chapter-memo-col { display: none !important; }
    .chapter-with-memo { display: block; }
    section.file-chapter { page-break-after: always; }
    #nav-main { display: none; }
    #layout { display: block; max-width: none; }
  }
</style>
"""


def _sanitize_inline_script(js: str) -> str:
    """</script> 문자열이 들어가면 HTML이 중간에서 끊길 수 있어 이스케이프."""
    return js.replace("</script>", r"<\/script>")


def ensure_mermaid_bundle() -> str:
    """docs/vendor/mermaid.min.js 캐시에 없으면 CDN에서 받아, 인라인용 문자열 반환."""
    MERMAID_VENDOR.parent.mkdir(parents=True, exist_ok=True)
    if not MERMAID_VENDOR.is_file() or MERMAID_VENDOR.stat().st_size < 10_000:
        print(f"Fetching Mermaid bundle -> {MERMAID_VENDOR} ...")
        try:
            urllib.request.urlretrieve(MERMAID_URL, MERMAID_VENDOR)
        except OSError as exc:
            raise RuntimeError(
                f"Mermaid를 받지 못했습니다 ({exc}).\n"
                f"브라우저로 받아 저장: {MERMAID_URL}\n"
                f"저장 위치: {MERMAID_VENDOR}"
            ) from exc
    return _sanitize_inline_script(MERMAID_VENDOR.read_text(encoding="utf-8"))


def memo_init_script() -> str:
    """로컬 저장 + 전부 복사(문맥 줄 포함). 브라우저가 허용할 때 클립보드 사용."""
    return """
(function(){
  var NS = "soriGuideMemo:v1|";
  var meta = document.querySelector('meta[name="sori-guide-storage-key"]');
  var SK = (meta && meta.getAttribute("content")) || "guide";
  function storageKey(mk) { return NS + SK + "|" + mk; }
  function saveFor(ta) {
    var mk = ta.getAttribute("data-memo-key");
    if (!mk) return;
    try { localStorage.setItem(storageKey(mk), ta.value); } catch (e1) {}
  }
  function loadAll() {
    var tas = document.querySelectorAll("textarea.guide-memo");
    for (var i = 0; i < tas.length; i++) {
      var ta = tas[i];
      var mk = ta.getAttribute("data-memo-key");
      if (!mk) continue;
      try {
        var v = localStorage.getItem(storageKey(mk));
        if (v !== null) ta.value = v;
      } catch (e2) {}
    }
  }
  var debounce = {};
  document.querySelectorAll("textarea.guide-memo").forEach(function(ta) {
    ta.addEventListener("input", function() {
      var mk = ta.getAttribute("data-memo-key");
      if (!mk) return;
      clearTimeout(debounce[mk]);
      debounce[mk] = setTimeout(function() { saveFor(ta); }, 300);
    });
  });
  function copyAllMemos() {
    var lines = [];
    lines.push("=== SORI 프로그램 가이드 — 메모 모음 ===");
    lines.push("내보낸 시각: " + new Date().toISOString());
    lines.push("안내: 각 블록 ID는 문서의 해당 구역과 짝입니다. 비어 있는 칸은 생략했습니다.");
    lines.push("");
    document.querySelectorAll("section.chapter-with-memo").forEach(function(sec) {
      var id = sec.id || "(id없음)";
      var ctx = sec.getAttribute("data-context-label") || "";
      var ta = sec.querySelector("textarea.guide-memo");
      if (!ta) return;
      var text = (ta.value || "").trim();
      if (!text) return;
      lines.push("--- 블록 ID: " + id + " ---");
      lines.push("컨텍스트: " + ctx);
      lines.push(text);
      lines.push("");
    });
    var out = lines.join("\\n");
    function fallbackPrompt() {
      window.prompt("아래 전체를 선택해서 복사하세요:", out);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(out).then(function() {
        alert("클립보드에 복사했습니다.");
      }).catch(function() { fallbackPrompt(); });
    } else {
      fallbackPrompt();
    }
  }
  function clearAllMemos() {
    if (!confirm("메모를 모두 지울까요? 이 페이지에 적어 두었던 칸이 비워집니다.")) return;
    document.querySelectorAll("textarea.guide-memo").forEach(function(ta) {
      ta.value = "";
      saveFor(ta);
    });
  }
  loadAll();
  var bCopy = document.getElementById("btn-memo-copy-all");
  if (bCopy) bCopy.addEventListener("click", copyAllMemos);
  var bClr = document.getElementById("btn-memo-clear-all");
  if (bClr) bClr.addEventListener("click", clearAllMemos);
})();
"""


def try_export_pdf(html_path: Path) -> None:
    """Microsoft Edge headless가 있으면 PDF 생성 (Mermaid 렌더 포함)."""
    candidates = [
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ]
    edge = next((p for p in candidates if p.is_file()), None)
    if not edge:
        print("PDF: Edge를 찾지 못해 건너뜀 — HTML을 브라우저로 연 뒤 인쇄→PDF로 저장하세요.")
        return
    uri = html_path.resolve().as_uri()
    try:
        PDF_OUT.unlink()
    except OSError:
        pass
    proc = subprocess.run(
        [
            str(edge),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={PDF_OUT}",
            "--virtual-time-budget=20000",
            uri,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if proc.returncode != 0 or not PDF_OUT.is_file():
        err = (proc.stderr or "")[:400]
        print(f"PDF: Edge headless 실패 (exit {proc.returncode}). {err}")
        return
    print(f"Wrote {PDF_OUT} ({max(1, PDF_OUT.stat().st_size // 1024)} KB approx)")


def main() -> None:
    mermaid_inline = ensure_mermaid_bundle()
    files = collect_files()
    nav = build_nav(files)
    appendix = appendix_html()

    parts: list[str] = []

    intro_inner = f"""<h1>소리(SORI) 프로그램 가이드</h1>
<div class="part-blurb">
<p><strong>이 HTML 하나만 들고 다녀도 됩니다:</strong> 그림 그리는 기능까지 같은 파일 안에 묶였습니다. 인터넷이 꺼져 있어도 보통 브라우저로 그대로 열 수 있습니다.</p>
<p><strong>오른쪽 어두운 메모 칸:</strong> 같은 줄의 왼쪽 글과 짝이라고 생각하고 적어 두세요. 위쪽 버튼 <strong>「메모 전부 복사」</strong>를 누르면 블록 ID와 제목 줄이 붙어서 나가므로 나중에 AI 채팅에 통째로 붙여 넣기 좋습니다. 메모는 이 브라우저 저장공간 안에만 남으며, 파일을 다른 위치 경로에서 열면 짝 맞춤 저장이 따로 일 수 있습니다.</p>
<p><strong>역할:</strong> 실행 프로그램이 아니라 <strong>읽는 지도</strong>입니다. 비밀 키·토큰값은 적지 않았습니다.
<strong>이 사본 만든 날:</strong> {e(DOC_DATE)} · <strong>스캔한 파이썬 파일 수:</strong> {len(files)}개.</p>
<p><strong>목차 번호 안내:</strong> <code>제0부</code>(이 글)·<code>해부도</code>·<code>제1부</code> 시계표는 들어오는 블록이고,
<code>제2부</code>부터 <code>제8부</code>까지는 폴더별로 묶인 파일 챕터입니다. 종목 추천 깊게는 <code>제9부</code>, 이름표 목록만은 부록입니다.</p>
<p><strong>똑같이 다시 만들기:</strong> 소스 폴더가 있을 때만 <code>py docs/build_program_guide.py</code> (복사해서 읽기만 할 때에는 필요 없습니다).</p>
</div>"""

    parts.append(
        f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<meta name="sori-guide-storage-key" content="sori-program-guide"/>
<title>소리(SORI) 프로그램 가이드 — 자동 생성본</title>
{main_styles()}
</head>
<body>
<div id="layout">
{nav}
<div id="content">
<div class="memo-global-bar">
<span class="memo-global-title">메모</span>
<button type="button" id="btn-memo-copy-all" class="memo-btn-primary">메모 전부 복사</button>
<button type="button" id="btn-memo-clear-all" class="memo-btn-ghost">메모 전부 비우기</button>
<span class="memo-global-hint">아래 챕터마다 오른쪽 칸이 붙습니다. 복사 시 빈 칸은 생략됩니다.</span>
</div>
"""
        + section_with_memo(
            "part-0",
            "문서 시작 · 안내 및 메모 쓰는 법",
            intro_inner.strip(),
            section_classes="chapter-with-memo intro-chapter",
        )
    )

    parts.append(mermaid_chunks())
    parts.append(part1_section())

    cur: int | None = None
    for rel in files:
        pn, label = classify(rel)
        if pn != cur:
            if cur is not None:
                parts.append("</section>")
            blurb = PART_BLUEPRINT.get(pn, "")
            parts.append(f'<section class="part" id="part-num-{pn}"><h2>제{pn}부 — {e(label)}</h2>{blurb}')
            cur = pn
        parts.append(file_chapter(rel, label))
    if cur is not None:
        parts.append("</section>")

    parts.append(part9_section())
    parts.append(appendix)
    parts.append(
        """
<p class="note"><a href="#toc-top">↑ 맨 위 목차로</a></p>
</div>
</div>
<script>"""
        + mermaid_inline
        + """</script>
<script>
mermaid.initialize({ startOnLoad: true, theme: "dark", securityLevel: "loose", flowchart: { htmlLabels: true } });
</script>
<script>
"""
        + memo_init_script()
        + """
</script>
</body></html>
"""
    )

    html_text = "".join(parts)
    OUT.write_text(html_text, encoding="utf-8")
    print(f"Wrote {OUT} ({max(1, len(html_text)//1024)} KB approx)")

    # 바탕화면(저장소의 부모)에 들고 다니기 쉽게 같은 내용 한 벌 복사
    portable_html = ROOT.parent / "sori-program-guide-local.html"
    portable_html.write_text(html_text, encoding="utf-8")
    print(f"Copied -> {portable_html}")

    try_export_pdf(OUT)
    if PDF_OUT.is_file():
        portable_pdf = ROOT.parent / "sori-program-guide-local.pdf"
        shutil.copy2(PDF_OUT, portable_pdf)
        print(f"Copied -> {portable_pdf}")


if __name__ == "__main__":
    main()
