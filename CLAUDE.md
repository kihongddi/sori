# SORI 프로젝트 - Claude 컨텍스트

## 프로젝트 개요
소리(SORI) — 주식 자동매매 알림봇. 텔레그램으로 뉴스/공시를 수집해 알림 전송.
현재 **프로그램 A** 개발 중.

## 폴더 구조
```
sori/
├── main.py              # 실행 진입점
├── config.py            # 환경변수 로드 (.env)
├── requirements.txt
├── .env                 # 시크릿 키 모음 (git 제외)
├── telegram_bot/
│   ├── bot.py           # 텔레그램 봇 실행
│   └── sender.py        # 메시지 전송
└── news/
    ├── collector.py     # 뉴스 수집 (모닝 브리핑)
    ├── rss.py           # RSS 파싱 (한경 등)
    ├── dart.py          # DART 공시 API
    ├── summarizer.py    # 뉴스 요약
    ├── channel_reader.py # 텔레그램 채널 리더 (Telethon)
    └── scheduler.py     # 스케줄 관리
```

## 실행 방법
```
py main.py          # 봇 정상 실행
py main.py --test   # 뉴스 수집 테스트만 (봇 안 켜짐)
```

## 기술 스택
- Python
- python-telegram-bot 21.6 (job-queue 포함)
- Telethon (텔레그램 채널 리더)
- DART API (금융감독원 공시)
- feedparser (RSS)
- Gemini / Groq / DeepSeek API (AI 요약)

## 환경변수 (.env)
- `TELEGRAM_BOT_TOKEN` — BotFather 발급
- `TELEGRAM_CHAT_ID` — 메시지 수신 채팅 ID
- `DART_API_KEY` — opendart.fss.or.kr
- `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` — my.telegram.org (Telethon용)
- `GEMINI_API_KEY` / `GROQ_API_KEY` / `DEEPSEEK_API_KEY` — AI 요약용

## 아키텍처 메모
- 봇과 채널 리더는 별도 스레드로 동시 실행 (main.py 참고)
- `channel_reader`는 daemon=True 스레드로 실행
