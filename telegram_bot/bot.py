# bot.py
# 나 → 로봇 방향으로 메시지를 받아서 처리하는 파일
# 종목명/코드를 보내면 뉴스 RAG + 기술적 지표 분석 → 매수/매도/관망 추천

import asyncio
import html
import re
import os
import sys
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes
from config import TELEGRAM_BOT_TOKEN
from telegram_bot.sender import send_message

# 한국 종목코드 패턴 (6자리 숫자)
_STOCK_CODE_RE = re.compile(r"^\d{6}$")
_ANALYSIS_SEMAPHORE = asyncio.Semaphore(2)
_TESTS_LOCK = asyncio.Lock()
_COMMAND_LAST_RUN: dict[str, float] = {}
_DEFAULT_COMMAND_COOLDOWN_SEC = 5.0
_EXPENSIVE_COMMAND_COOLDOWN_SEC = 30.0
_ROOT = Path(__file__).resolve().parents[1]
_KST = ZoneInfo("Asia/Seoul")


def _escape_telegram_html(text: str) -> str:
    """
    분석 결과 본문을 텔레그램 HTML 안전 문자열로 변환.
    unsupported tag 파싱 오류를 방지한다.
    """
    return html.escape(str(text or ""), quote=False)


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


def _chat_id(update: Update) -> str:
    return str(update.effective_chat.id) if update and update.effective_chat else ""


async def _check_command_cooldown(
    update: Update,
    name: str,
    seconds: float = _DEFAULT_COMMAND_COOLDOWN_SEC,
) -> bool:
    """같은 채팅에서 같은 명령이 너무 빠르게 반복되는 것을 막는다."""
    import time

    key = f"{_chat_id(update)}:{name}"
    now = time.monotonic()
    last = _COMMAND_LAST_RUN.get(key, 0.0)
    remain = seconds - (now - last)
    if remain > 0:
        if update and update.message:
            await update.message.reply_text(f"⏳ {name}은 {remain:.0f}초 뒤 다시 실행할 수 있어요.")
        return False
    _COMMAND_LAST_RUN[key] = now
    return True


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
        "/ping — 봇 상태 확인\n"
        "/restart — 봇 재시작\n"
        "/test — 텔레그램/AI 연결 테스트\n"
        "/runtestsquick — 빠른 테스트\n"
        "/runtestsfull — 전체 테스트\n"
        "/report — 백테스트 성적표(최근 7일)\n"
        "/sell 1 0907 2885 3 — 자동 추적 실패 매도 보정 입력\n"
        "/theme — 키움 급상승 테마 TOP5\n\n"
        "/token — AI 토큰 사용량\n"
        "/help — 전체 명령어 안내\n\n"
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


async def test_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /test — 텔레그램 왕복 + AI 간단 호출 테스트
    """
    if not await _check_command_cooldown(update, "/test", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return

    msg = await update.message.reply_text("🧪 테스트 시작... (텔레그램 OK, AI 호출 확인 중)")
    try:
        from news.summarizer import call_ai, get_token_usage
        loop = asyncio.get_event_loop()
        ai_out = await loop.run_in_executor(
            None,
            lambda: call_ai(
                "짧고 단순하게 한 줄로 응답하는 테스트 봇.",
                "연결 테스트 성공 문구를 한국어로 10자 이내로 답해줘.",
                max_tokens=30,
                alert_on_fail=False,
            ),
        )
        usage = get_token_usage()
        provider = usage.get("primary_provider", "-")
        model = usage.get("primary_model", "-")
        if ai_out:
            await msg.edit_text(
                f"✅ /test 성공\n"
                f"├ Telegram: 수신/응답 OK\n"
                f"├ AI: 호출 OK\n"
                f"├ Provider: {provider}\n"
                f"├ Model: {model}\n"
                f"└ 응답: {ai_out}"
            )
        else:
            await msg.edit_text(
                f"⚠️ /test 부분 성공\n"
                f"├ Telegram: 수신/응답 OK\n"
                f"└ AI: 빈 응답 (Provider: {provider}, Model: {model})"
            )
    except Exception as e:
        await msg.edit_text(f"❌ /test 실패: {e}")


async def restart_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /restart — 봇 프로세스 재시작
    """
    if not await _check_command_cooldown(update, "/restart", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return

    await update.message.reply_text("♻️ 소리 봇 재시작 중... (약 3~10초)")
    await asyncio.sleep(1)
    os.execv(sys.executable, [sys.executable] + sys.argv)


async def _run_tests_with_mode(update: Update, mode: str):
    """mode: quick | full"""
    from telegram_bot.sender import split_and_balance_html

    if not await _check_command_cooldown(update, f"/runtests:{mode}", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return
    if _TESTS_LOCK.locked():
        await update.message.reply_text("⏳ 이미 테스트가 실행 중이에요. 끝난 뒤 다시 요청해주세요.")
        return

    mode = (mode or "full").strip().lower()
    if mode not in ("quick", "full"):
        mode = "full"

    async with _TESTS_LOCK:
        msg = await update.message.reply_text(
            "🧪 테스트 실행 중... (quick 약 10~30초 / full 약 1~3분)"
        )
        loop = asyncio.get_event_loop()

        def _run_cmd(cmd: list[str], timeout_sec: int = 240) -> tuple[int, str]:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    check=False,
                )
                out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
                return proc.returncode, out.strip()
            except subprocess.TimeoutExpired:
                return 124, f"timeout after {timeout_sec}s"
            except Exception as e:
                return 1, f"{type(e).__name__}: {e}"

        steps = [
            ("compileall", [sys.executable, "-m", "compileall", "-q", "."]),
            ("news_smoke", [sys.executable, "-c", "from main import run_news_test; run_news_test()"]),
        ]
        if mode == "full":
            steps.append(("pytest", [sys.executable, "-m", "pytest"]))

        results: list[tuple[str, int, str]] = []
        for name, cmd in steps:
            code, output = await loop.run_in_executor(None, lambda c=cmd: _run_cmd(c))
            results.append((name, code, output))

        ok_all = all(code == 0 for _, code, _ in results)
        icon = "✅" if ok_all else "❌"
        summary_lines = [f"{icon} <b>테스트 실행 결과 ({mode})</b>"]
        for name, code, _ in results:
            summary_lines.append(f"- {name}: {'OK' if code == 0 else f'FAIL({code})'}")
        await msg.edit_text("\n".join(summary_lines), parse_mode="HTML")

        detail_lines = [f"🧾 <b>테스트 상세 리포트 ({mode})</b>"]
        for name, code, output in results:
            body = output if output else "(no output)"
            if len(body) > 2500:
                body = body[:2500] + "\n...(truncated)"
            detail_lines.append(
                f"\n<b>[{html.escape(name)}]</b> code={code}\n<pre>{html.escape(body)}</pre>"
            )

        chunks = split_and_balance_html("\n".join(detail_lines))
        for chunk in chunks:
            await update.message.reply_text(chunk, parse_mode="HTML")


async def runtests_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /runtests — 운영 스모크 + pytest 실행, 결과 리포트 전송
    """
    # 기존 /runtests는 full과 동일 동작 유지
    await _run_tests_with_mode(update, "full")


async def runtests_quick_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /runtestsquick — compileall + news_smoke """
    await _run_tests_with_mode(update, "quick")


async def runtests_full_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /runtestsfull — compileall + news_smoke + pytest """
    await _run_tests_with_mode(update, "full")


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
        safe_result = _escape_telegram_html(result)
        chunks = split_and_balance_html(safe_result)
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
    if not await _check_command_cooldown(update, "/token"):
        return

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
    provider_labels = {
        "openrouter": "OpenRouter",
        "openai": "OpenAI",
        "gemini": "Gemini",
        "groq": "Groq",
        "cerebras": "Cerebras",
    }
    primary_provider = usage.get("primary_provider", "openai")
    primary_name = provider_labels.get(primary_provider, primary_provider.upper())
    primary_status_key = f"{primary_provider}_status"
    primary_status = usage.get(primary_status_key, usage.get("primary_status", "미설정"))

    sections = [
        "🤖 <b>AI 사용 현황</b>\n",
        (
            f"⭐ <b>Primary: {primary_name}</b>\n"
            f"├ 모델: {usage.get('primary_model', '-')}\n"
            f"└ 상태: {_status_line(primary_provider, primary_status)}\n"
        ),
    ]

    last_provider = usage.get("last_success_provider", "")
    last_model = usage.get("last_success_model", "")
    if last_provider and last_model:
        provider_name = provider_labels.get(last_provider, last_provider.upper())
        sections.append(
            "🎯 <b>현재 사용 중(최근 성공 기준)</b>\n"
            f"└ {provider_name} / {last_model}\n"
        )

    fallback_models = usage.get("fallback_models", [])
    if isinstance(fallback_models, list) and fallback_models:
        for fb in fallback_models:
            health_key = fb.get("health_key", "")
            sections.append(
                f"• <b>{fb.get('name', 'Fallback')}</b>\n"
                f"├ 모델: {fb.get('model', '-')}\n"
                f"└ 상태: {_status_line(health_key, fb.get('status', '미설정'))}\n"
            )
    else:
        for provider in ("openai", "gemini", "cerebras"):
            if provider == primary_provider:
                continue
            status = usage.get(f"{provider}_status", "미설정")
            sections.append(
                f"• <b>{provider_labels[provider]} Fallback</b>\n"
                f"└ 상태: {_status_line(provider, status)}\n"
            )

    secondary_provider = usage.get("secondary_provider", "")
    if secondary_provider:
        secondary_name = provider_labels.get(secondary_provider, secondary_provider.upper())
        secondary_model = usage.get("secondary_model", "-")
        secondary_status = usage.get("secondary_status", "미설정")
        sections.append(
            f"• <b>External Fallback: {secondary_name}</b>\n"
            f"├ 모델: {secondary_model}\n"
            f"└ 상태: {_status_line('groq_external', secondary_status)}\n"
        )

    if "openrouter_used" in usage:
        sections.append(
            f"🔑 <b>OpenRouter 예산</b>\n"
            f"├ 사용: {usage['openrouter_used']:,} / {usage['openrouter_limit']:,}\n"
            f"└ 잔여: {usage['openrouter_remaining']:,} ({100-usage['openrouter_pct']:.0f}%)"
        )
    else:
        sections.append(
            f"🔑 <b>Groq 예산</b>\n"
            f"├ 사용: {usage['groq_used']:,} / {usage['groq_limit']:,}\n"
            f"└ 잔여: {usage['groq_remaining']:,} ({100-usage['groq_pct']:.0f}%)"
        )

    if "ai_cache_hits" in usage:
        net_calls = int(usage.get("ai_cache_misses", 0))
        sections.append(
            f"🧠 <b>AI 캐시</b>\n"
            f"├ TTL: {usage.get('ai_cache_ttl_sec', 0)}초\n"
            f"├ 엔트리: {usage.get('ai_cache_size', 0)}개\n"
            f"├ Hit/Miss: {usage.get('ai_cache_hits', 0)} / {usage.get('ai_cache_misses', 0)}\n"
            f"├ 히트율: {usage.get('ai_cache_hit_rate', 0.0):.1f}%\n"
            f"└ 오늘 실제 AI 호출: {net_calls}회"
        )

    await update.message.reply_text("\n".join(sections), parse_mode="HTML")


async def theme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /theme — 키움 급상승 테마 TOP5 + 이유 + 관련 뉴스 1줄
    (요청 시각 기준 데이터 컷오프 적용)
    """
    if not await _check_command_cooldown(update, "/theme", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return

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


async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /report — 최근 7일 이내 평가 완료된 백테스트 성적표 조회
    (명령어 요청 시각 기준)
    """
    if not await _check_command_cooldown(update, "/report", _DEFAULT_COMMAND_COOLDOWN_SEC):
        return

    msg = await update.message.reply_text("⏳ 백테스트 성적표 조회 중...")
    try:
        from stock.backtest import get_report
        from telegram_bot.sender import split_and_balance_html

        requested_at = (
            update.message.date
            if update and update.message and update.message.date
            else datetime.now(timezone.utc)
        )
        loop = asyncio.get_event_loop()
        report = await loop.run_in_executor(None, lambda: get_report(days=7, as_of=requested_at))

        chunks = split_and_balance_html(report)
        if len(chunks) == 1:
            await msg.edit_text(chunks[0], parse_mode="HTML")
        else:
            await msg.edit_text(chunks[0], parse_mode="HTML")
            for chunk in chunks[1:]:
                await update.message.reply_text(chunk, parse_mode="HTML")
    except Exception as e:
        await msg.edit_text(f"❌ 성적표 조회 오류: {e}")


def _sell_usage_text(candidates: list[dict] | None = None) -> str:
    lines = [
        "형식: /sell 1 0907 2885 3",
        "뜻: 종목번호 시간 가격 수량",
        "예: /sell 2 0905 29900 3",
        "",
        "또는: /sell 136480 0907 2885 3",
    ]
    if candidates:
        lines.append("")
        lines.append("입력 가능:")
        for i, row in enumerate(candidates, 1):
            lines.append(f"{i}. {row.get('name') or row.get('code')} ({row.get('code')})")
    return "\n".join(lines)


def _sell_trade_day_from_update(update: Update) -> datetime:
    if update and update.message and update.message.date:
        return update.message.date.astimezone(_KST)
    return datetime.now(tz=_KST)


def _parse_sell_hhmm(raw: str) -> tuple[int, int]:
    text = str(raw or "").strip()
    if ":" in text:
        hh_s, mm_s = text.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
    else:
        digits = re.sub(r"\D", "", text)
        if len(digits) == 3:
            hh, mm = int(digits[0]), int(digits[1:])
        elif len(digits) == 4:
            hh, mm = int(digits[:2]), int(digits[2:])
        else:
            raise ValueError("time must be HHMM")
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("time out of range")
    return hh, mm


async def sell_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /sell 1 0907 72100 3
    /sell 005930 2026-06-12 08:07 72100 3
    자동 orderId 추적 실패 때만 쓰는 수동 매도 보정 입력.
    """
    if not await _check_command_cooldown(update, "/sell", _DEFAULT_COMMAND_COOLDOWN_SEC):
        return
    args = list(context.args or [])
    if len(args) not in (4, 5):
        try:
            from stock.toss_order_tracker import get_manual_sell_candidates

            candidates = get_manual_sell_candidates(_sell_trade_day_from_update(update).date())
        except Exception:
            candidates = []
        await update.message.reply_text(_sell_usage_text(candidates))
        return

    try:
        if len(args) == 5:
            code_token, date_s, time_s, price_s, qty_s = args
            sell_day = datetime.fromisoformat(f"{date_s}T00:00:00+09:00").date()
        else:
            code_token, time_s, price_s, qty_s = args
            sell_day = _sell_trade_day_from_update(update).date()
        hh, mm = _parse_sell_hhmm(time_s)
        sell_dt = datetime(sell_day.year, sell_day.month, sell_day.day, hh, mm, tzinfo=_KST)
        price = float(price_s.replace(",", ""))
        qty = int(float(qty_s.replace(",", "")))
    except Exception:
        await update.message.reply_text("입력값을 확인해 주세요.\n" + _sell_usage_text())
        return
    if price <= 0 or qty <= 0:
        await update.message.reply_text("매도가와 수량은 0보다 커야 합니다.")
        return

    try:
        from stock.backtest import get_recommendations_by_date, previous_market_day
        from stock.toss_order_tracker import get_manual_sell_candidates, get_trace_state_for_symbol
        from stock.trade_review import (
            get_sell_execution_for_recommendation,
            has_official_sell_execution,
            record_manual_sell_for_recommendation,
        )

        rec_date = previous_market_day(sell_dt.date()).isoformat()
        recs = get_recommendations_by_date(datetime.fromisoformat(rec_date).date(), include_held=True)
        rec_map = {
            _base_stock_code(str(r.get("code") or r.get("stock_code") or "")): r
            for r in recs
        }
        candidates = get_manual_sell_candidates(sell_dt.date())
        if _is_korean_stock_code(code_token):
            code = _base_stock_code(code_token)
        else:
            try:
                idx = int(re.sub(r"\D", "", str(code_token)))
            except Exception:
                idx = 0
            if idx < 1 or idx > len(candidates):
                await update.message.reply_text(
                    "종목번호를 찾지 못했습니다.\n" + _sell_usage_text(candidates)
                )
                return
            code = _base_stock_code(str(candidates[idx - 1].get("code") or ""))

        if code not in rec_map:
            await update.message.reply_text(
                f"거부: {code}는 직전 추천 거래일 {rec_date} 추천 종목이 아닙니다."
            )
            return
        trace_state = get_trace_state_for_symbol(rec_date, code)
        if trace_state.get("status") != "AUTO_TRACE_FAILED":
            await update.message.reply_text(
                f"거부: {code}는 아직 AUTO_TRACE_FAILED 상태가 아닙니다. "
                "수동 입력은 자동 추적 실패 종목에만 허용합니다.\n"
                + _sell_usage_text(candidates)
            )
            return
        if has_official_sell_execution(rec_date, code):
            await update.message.reply_text(
                f"거부: {code}는 이미 토스 공식 체결 기록이 있어 수동 입력하지 않습니다."
            )
            return
        existing = get_sell_execution_for_recommendation(rec_date, code)
        if existing:
            await update.message.reply_text(
                f"거부: {code}는 이미 매도 기록이 있습니다. 중복 저장하지 않습니다."
            )
            return

        row_id = record_manual_sell_for_recommendation(
            rec_date=rec_date,
            stock_code=code,
            stock_name=str(rec_map[code].get("name") or ""),
            executed_at=sell_dt.isoformat(timespec="seconds"),
            price=price,
            qty=qty,
        )
        warning = (
            "⚠️ <b>자동 매도 추적 실패: 사용자가 직접 입력함</b>\n"
            f"- 추천일: {rec_date}\n"
            f"- 종목: {html.escape(str(rec_map[code].get('name') or code), quote=False)} ({code})\n"
            f"- 입력 매도: {sell_dt.strftime('%Y-%m-%d %H:%M')} / {price:,.0f}원 / {qty}주\n"
            "- 점검 후보: 추적 주기, 토스 OPEN 주문 응답, 시장가 즉시체결 여부"
        )
        send_message(warning)
        await update.message.reply_text(
            f"저장 완료(row {row_id}). 이 입력은 정상 흐름이 아니라 자동 추적 실패 보정으로 기록됐습니다."
        )
    except Exception as e:
        await update.message.reply_text(f"❌ /sell 저장 실패: {e}")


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
            from news.news_db import get_today_news, get_news_since
            from news.summarizer import summarize_catchup

            loop = asyncio.get_event_loop()
            news = await loop.run_in_executor(None, get_today_news, 100)
            title_prefix = "📰 <b>[실시간 뉴스 요약]</b>"
            # 새벽/휴장 시간대에는 오늘자(00:00 이후)가 0건일 수 있어
            # 최근 24시간 데이터로 자동 fallback한다.
            if not news:
                news = await loop.run_in_executor(
                    None, lambda: get_news_since(days_back=1, limit=100)
                )
                if news:
                    title_prefix = "📰 <b>[최근 24시간 뉴스 요약]</b>"
            if news:
                texts = [f"[{n.get('source','')}] {n['title']}" for n in news if n.get("title")]
                if texts:
                    summary = await loop.run_in_executor(None, summarize_catchup, texts)
                    if summary:
                        await msg.edit_text(
                            f"{title_prefix} {len(texts)}건\n\n{summary}",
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
        app.add_handler(CommandHandler("ping", ping_command))
        app.add_handler(CommandHandler("restart", restart_command))
        app.add_handler(CommandHandler("test", test_command))
        app.add_handler(CommandHandler("runtests", runtests_command))
        app.add_handler(CommandHandler("runtestsquick", runtests_quick_command))
        app.add_handler(CommandHandler("runtestsfull", runtests_full_command))
        app.add_handler(CommandHandler("report", report_command))
        app.add_handler(CommandHandler("sell", sell_command))
        app.add_handler(CommandHandler("theme", theme_command))
        app.add_handler(CommandHandler("token", token_command))
        app.add_handler(CommandHandler("help", help_command))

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
                BotCommand("ping", "봇 상태 확인"),
                BotCommand("test", "텔레그램/AI 연결 테스트"),
                BotCommand("runtestsquick", "빠른 테스트"),
                BotCommand("runtestsfull", "전체 테스트"),
                BotCommand("restart", "봇 재시작"),
                BotCommand("report", "백테스트 성적표(최근 7일)"),
                BotCommand("sell", "예: /sell 1 0907 2885 3"),
                BotCommand("theme", "키움 급상승 테마 TOP5"),
                BotCommand("token", "AI 토큰 사용량"),
                BotCommand("help", "전체 명령어 안내"),
            ])
        asyncio.get_event_loop().run_until_complete(_setup_commands())

        # 봇 실행 (메시지가 올 때마다 자동으로 핸들러 호출)
        # poll_interval=1.0 → 1초마다 새 메시지 확인
        app.run_polling(poll_interval=1.0)

    except Exception as e:
        _safe_print(f"❌ 봇 실행 중 오류 발생: {e}")
        raise
