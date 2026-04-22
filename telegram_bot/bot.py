# bot.py
# 나 → 로봇 방향으로 메시지를 받아서 처리하는 파일
# 종목명/코드를 보내면 뉴스 RAG + 기술적 지표 분석 → 매수/매도/관망 추천

import asyncio
import re
import os
import sys
from datetime import datetime, timezone
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from telegram_bot.sender import send_message

# 한국 종목코드 패턴 (6자리 숫자)
_STOCK_CODE_RE = re.compile(r"^\d{6}$")
_ANALYSIS_SEMAPHORE = asyncio.Semaphore(2)


def _base_stock_code(raw_code: str) -> str:
    return str(raw_code or "").strip().split("_")[0]


def _is_korean_stock_code(raw_code: str) -> bool:
    return bool(_STOCK_CODE_RE.match(_base_stock_code(raw_code)))


def _safe_print(text: str):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe)


# ─────────────────────────────────────────
# 명령어 핸들러 (슬래시로 시작하는 것들)
# ─────────────────────────────────────────

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /help — 전체 명령어 안내
    """
    text = (
        "🤖 <b>소리(SORI) 명령어 안내</b>\n\n"
        "<b>📌 사용 명령어</b>\n"
        "/restart — 봇 재시작(관리자)\n"
        "/ping — 봇 상태 확인\n"
        "/token — AI 토큰 사용량\n"
        "/theme — 키움 급상승 테마 TOP5\n\n"
        "<b>💬 일반 입력</b>\n"
        "뉴스 / news — 실시간 뉴스 요약\n"
        "종목명 또는 종목코드 — AI 종목 분석(매수/매도/관망)\n\n"
        "💡 예: 삼성전자, 005930, 뉴스"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /ping 명령어를 받으면 실행돼요.
    봇이 정상 작동 중인지 확인할 때 씁니다.
    """
    await update.message.reply_text("🟢 소리가 잘 듣고 있어요! 정상 작동 중입니다.")


async def restart_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /restart — 봇 프로세스 재시작 (관리자 채팅만 허용)
    """
    chat_id = str(update.effective_chat.id) if update.effective_chat else ""
    if chat_id != str(TELEGRAM_CHAT_ID):
        await update.message.reply_text("⛔ 이 명령어는 관리자만 사용할 수 있어요.")
        return

    await update.message.reply_text("♻️ 소리 봇 재시작 중... (약 3~10초)")
    await asyncio.sleep(1)
    os.execv(sys.executable, [sys.executable] + sys.argv)


async def _run_analysis(update: Update, query: str):
    """종목 분석 공통 로직 — analyze_command와 handle_message 둘 다 여기로."""
    if not query:
        await update.message.reply_text("종목명 또는 종목코드를 입력해주세요.\n예: 삼성전자 / 005930")
        return

    msg = await update.message.reply_text(f"⏳ <b>{query}</b> 분석 중...", parse_mode="HTML")

    try:
        import asyncio
        from stock.analyzer import analyze_stock
        from news.news_db import search_news
        requested_at = update.message.date if update and update.message and update.message.date else datetime.now(timezone.utc)

        # 분석 동시 실행 수 제한으로 CPU/API/DB 폭주 방지
        async with _ANALYSIS_SEMAPHORE:
            # search_news는 SQLite 동기 호출 → executor로 감싸서 봇 멈춤 방지
            loop = asyncio.get_event_loop()
            news_snippets = await loop.run_in_executor(None, lambda: search_news(query, 5, requested_at))
            result = await analyze_stock(query, news_snippets)

        # Telegram editMessage 한도: 4096자 → 초과 시 줄 단위 분할 전송
        from telegram_bot.sender import split_and_balance_html
        chunks = split_and_balance_html(result)
        if len(chunks) == 1:
            await msg.edit_text(chunks[0], parse_mode="HTML")
        else:
            # 첫 파트는 edit, 나머지는 reply
            await msg.edit_text(chunks[0], parse_mode="HTML")
            for chunk in chunks[1:]:
                await update.message.reply_text(chunk, parse_mode="HTML")

    except Exception as e:
        import traceback
        traceback.print_exc()
        await msg.edit_text(f"❌ 분석 중 오류 발생: {e}")


async def token_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/token — AI 토큰 사용량 조회."""
    from news.summarizer import get_token_usage
    usage = get_token_usage()
    health = usage.get("health", {})

    def _status_line(provider: str, configured_status: str) -> str:
        row = health.get(provider, {}) if isinstance(health, dict) else {}
        ok = row.get("ok")
        if configured_status == "미설정":
            return "미설정"
        if ok is True:
            return f"정상 (최근성공: {row.get('last_ok_at','-')})"
        if ok is False:
            err = row.get("last_error", "최근 호출 실패")
            return f"오류 ({err})"
        return "호출 이력 없음"
    await update.message.reply_text(
        f"🤖 <b>AI 사용 현황</b>\n\n"
        f"{usage['primary_status']}\n"
        f"├ 모델: {usage['primary_model']}\n"
        f"└ 상태: {_status_line('openai', usage['primary_status'])}\n\n"
        f"💎 <b>Gemini Fallback</b>\n"
        f"└ 상태: {_status_line('gemini', usage.get('gemini_status', '미설정'))}\n\n"
        f"⚡ <b>Cerebras Fallback</b>\n"
        f"└ 상태: {_status_line('cerebras', usage.get('cerebras_status', '미설정'))}\n\n"
        f"🔑 <b>Groq Fallback</b>\n"
        f"├ 상태: {_status_line('groq', usage.get('groq_status', '미설정'))}\n"
        f"├ 사용: {usage['groq_used']:,} / {usage['groq_limit']:,}\n"
        f"└ 잔여: {usage['groq_remaining']:,} ({100-usage['groq_pct']:.0f}%)",
        parse_mode="HTML"
    )


async def theme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /theme — 키움 급상승 테마 TOP5 + 이유 + 관련 뉴스 1줄
    (요청 시각 기준 데이터 컷오프 적용)
    """
    from stock.theme_mapper import (
        get_realtime_rising_themes,
        get_theme_cache_age_sec,
        get_theme_stocks,
    )
    from news.news_db import search_news
    requested_at = update.message.date if update and update.message and update.message.date else datetime.now(timezone.utc)
    msg = await update.message.reply_text("⏳ 테마 검색 중...")

    try:
        # 원본 테마 목록에는 해외 종목 중심 테마가 섞일 수 있어 넉넉히 가져온 뒤 국내만 필터링.
        raw_themes = get_realtime_rising_themes(limit=20, cache_ttl_sec=45, force_refresh=False)
        if not raw_themes:
            await msg.edit_text("📭 테마 검색 결과 없음")
            return

        themes = []
        for t in raw_themes:
            theme_code = t.get("code", "")
            if not theme_code:
                continue
            try:
                k_stocks = [
                    s for s in get_theme_stocks(theme_code)
                    if _is_korean_stock_code(s.get("code", ""))
                ]
            except Exception:
                continue
            if not k_stocks:
                continue
            k_stocks.sort(key=lambda s: float(s.get("change_pct", 0) or 0), reverse=True)
            copied = dict(t)
            copied["main_stock"] = k_stocks[0].get("name", "") or "국내 대표종목 없음"
            themes.append(copied)
            if len(themes) >= 5:
                break

        if not themes:
            await msg.edit_text("📭 국내주식 기준 테마 검색 결과 없음")
            return

        lines = [f"🔥 <b>키움 급상승 테마 TOP5</b> ({len(themes)}건, 요청시각 기준)\n"]
        for idx, t in enumerate(themes, 1):
            theme_name = t.get("name", "N/A")
            change_pct = t.get("change_pct", 0.0)
            rising = t.get("rising_count", 0)
            falling = t.get("falling_count", 0)
            total = rising + falling
            strength_ratio = (rising / total * 100) if total else 0.0
            main_stock = t.get("main_stock", "") or "국내 대표종목 없음"
            reason = (
                f"상승률 {change_pct:+.1f}%"
                f", 상승종목 비중 {strength_ratio:.0f}%"
                f", 대표종목 {main_stock}"
            )

            related = search_news(theme_name, limit=1, until_dt=requested_at)
            news_line = related[0] if related else "관련 뉴스 없음"
            lines.append(
                f"{idx}) <b>{theme_name}</b>\n"
                f" - 이유: {reason}\n"
                f" - 뉴스: {news_line}"
            )

        ts_text = requested_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        cache_age = get_theme_cache_age_sec()
        cache_text = f"{cache_age}초 경과" if cache_age >= 0 else "캐시 없음"
        lines.append(f"\n⏱ 기준시각: {ts_text}")
        lines.append(f"🧠 테마 캐시: {cache_text} (TTL 45초)")
        from telegram_bot.sender import split_and_balance_html
        chunks = split_and_balance_html("\n".join(lines))
        if len(chunks) == 1:
            await msg.edit_text(chunks[0], parse_mode="HTML")
        else:
            await msg.edit_text(chunks[0], parse_mode="HTML")
            for chunk in chunks[1:]:
                await update.message.reply_text(chunk, parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 테마 검색 오류: {e}")


# ─────────────────────────────────────────
# 일반 메시지 핸들러
# ─────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    일반 텍스트 메시지 → 전부 종목 분석으로 처리.
    "삼성전자 분석해줘" → "삼성전자" 추출 후 분석
    "뉴스" → 실시간 뉴스 요약
    """
    text = update.message.text.strip()
    user_name = update.effective_user.first_name
    _safe_print(f"📩 '{user_name}'님: {text}")

    # "뉴스" 키워드 → 실시간 뉴스 요약
    if text.lower() in ("뉴스", "news"):
        msg = await update.message.reply_text("⏳ 뉴스 요약 중...")
        try:
            from news.news_db import get_today_news
            from news.summarizer import summarize_catchup

            loop = asyncio.get_event_loop()
            news = await loop.run_in_executor(None, get_today_news, 100)
            if news:
                texts = [f"[{n.get('source','')}] {n['title']}" for n in news if n.get("title")]
                if texts:
                    summary = await loop.run_in_executor(None, summarize_catchup, texts)
                    if summary:
                        await msg.edit_text(
                            f"📰 <b>[실시간 뉴스 요약]</b> {len(texts)}건\n\n{summary}",
                            parse_mode="HTML"
                        )
                        return
            await msg.edit_text("📭 수집된 뉴스가 없습니다.")
        except Exception as e:
            await msg.edit_text(f"❌ 뉴스 요약 오류: {e}")
        return

    # "분석해줘", "봐줘" 등 불필요한 말 제거 → 순수 종목명/코드만 추출
    query = re.sub(r"(분석|봐줘|해줘|어때|알려줘|매수|매도)", "", text).strip()
    if not query:
        query = text

    await _run_analysis(update, query)


# ─────────────────────────────────────────
# 봇 실행 함수
# ─────────────────────────────────────────

def run_bot(token=None):
    """
    텔레그램 봇을 시작하는 함수예요.
    main.py에서 이 함수를 호출해서 봇을 켭니다.
    """
    _safe_print("🤖 소리(SORI) 봇을 시작합니다...")

    try:
        # Python 3.10+ 에서 이벤트 루프를 명시적으로 만들어줘야 해요
        asyncio.set_event_loop(asyncio.new_event_loop())

        # 봇 애플리케이션 만들기
        app = Application.builder().token(token or TELEGRAM_BOT_TOKEN).build()

        # 명령어 핸들러 등록
        app.add_handler(CommandHandler("help", help_command))
        app.add_handler(CommandHandler("ping", ping_command))
        app.add_handler(CommandHandler("restart", restart_command))
        app.add_handler(CommandHandler("token", token_command))
        app.add_handler(CommandHandler("theme", theme_command))

        # 일반 텍스트 메시지 핸들러 등록
        # filters.TEXT & ~filters.COMMAND = 명령어가 아닌 텍스트만 처리
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

        # 자동 스케줄 등록 (아침 브리핑, DART 2분마다, 장 마감)
        from news.scheduler import setup_jobs
        setup_jobs(app)

        _safe_print("✅ 봇 준비 완료! 텔레그램에서 메시지를 보내보세요.")
        _safe_print("⏹️  종료하려면 Ctrl+C를 누르세요.")

        # 슬래시 메뉴 (/ 버튼)에 명령어 목록 등록
        from telegram import BotCommand
        async def _setup_commands():
            await app.bot.set_my_commands([
                BotCommand("help", "전체 명령어 안내"),
                BotCommand("ping", "봇 상태 확인"),
                BotCommand("restart", "봇 재시작(관리자)"),
                BotCommand("token", "AI 토큰 사용량"),
                BotCommand("theme", "키움 급상승 테마 TOP5"),
            ])
        asyncio.get_event_loop().run_until_complete(_setup_commands())

        # 봇 실행 (메시지가 올 때마다 자동으로 핸들러 호출)
        # poll_interval=1.0 → 1초마다 새 메시지 확인
        app.run_polling(poll_interval=1.0)

    except Exception as e:
        _safe_print(f"❌ 봇 실행 중 오류 발생: {e}")
        raise
