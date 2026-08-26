# bot.py
# 나 → 로봇 방향으로 메시지를 받아서 처리하는 파일
# 종목명/코드를 보내면 가격·수급·기술 지표를 분석합니다.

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
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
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


async def _require_owner_chat(update: Update) -> bool:
    """프로세스를 바꾸는 명령은 설정된 사용자 채팅에서만 허용한다."""
    if _chat_id(update) == str(TELEGRAM_CHAT_ID or "").strip():
        return True
    if update and update.message:
        await update.message.reply_text("⛔ 이 명령을 사용할 권한이 없습니다.")
    return False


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
        "/stop — 봇 종료\n"
        "/test — 텔레그램/AI 연결 테스트\n"
        "/report — 실매매 성적표(최근 7일)\n"
        "/theme — 키움 급상승 테마 TOP5\n\n"
        "/token — AI 비용·성공·오류 현황\n"
        "/help — 전체 명령어 안내\n\n"
        "<b>💬 일반 입력</b>\n"
        "종목명 또는 종목코드 — 종목 분석\n\n"
        "💡 예: 삼성전자, 005930"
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
        from utils.ai_client import call_ai_with_status, get_token_usage, issue_labels
        loop = asyncio.get_event_loop()
        ai_result = await loop.run_in_executor(
            None,
            lambda: call_ai_with_status(
                "짧고 단순하게 한 줄로 응답하는 테스트 봇.",
                "연결 테스트 성공 문구를 한국어로 10자 이내로 답해줘.",
                max_tokens=30,
                alert_on_fail=False,
                context_label="/test AI 연결 확인",
            ),
        )
        ai_out = ai_result.text
        usage = get_token_usage()
        provider = usage.get("last_success_provider") or usage.get("primary_provider", "-")
        model = usage.get("last_success_model") or usage.get("primary_model", "-")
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
            reason = ", ".join(issue_labels(ai_result.issue_codes)) or "AI 설명 생성 오류"
            await msg.edit_text(
                f"⚠️ /test 부분 성공\n"
                f"├ Telegram: 수신/응답 OK\n"
                f"├ AI 위치: 연결 확인\n"
                f"├ 원인: {reason}\n"
                f"└ 처리: 테스트 응답 생략 (Provider: {provider}, Model: {model})"
            )
    except Exception as e:
        await msg.edit_text(f"❌ /test 실패: {e}")


async def restart_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /restart — 봇 프로세스 재시작
    """
    if not await _require_owner_chat(update):
        return
    if not await _check_command_cooldown(update, "/restart", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return

    await update.message.reply_text("♻️ 소리 봇 재시작 중... (약 3~10초)")
    await asyncio.sleep(1)
    os.execv(sys.executable, [sys.executable, str(_ROOT / "main.py")])


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /stop — 사용자 요청으로 봇을 정상 종료한다. 자동 종료 DM은 보내지 않는다. """
    if not await _require_owner_chat(update):
        return
    if not await _check_command_cooldown(update, "/stop", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return
    await update.message.reply_text("⏹️ 소리 봇을 종료합니다.")
    context.application.stop_running()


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
            ("core_smoke", [sys.executable, "main.py", "--test"]),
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
    """ /runtestsquick — compileall + core_smoke """
    await _run_tests_with_mode(update, "quick")


async def runtests_full_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ /runtestsfull — compileall + core_smoke + pytest """
    await _run_tests_with_mode(update, "full")


async def _run_analysis(update: Update, query: str):
    """종목 분석 공통 로직 — analyze_command와 handle_message 둘 다 여기로."""
    if not query:
        await update.message.reply_text("종목명 또는 종목코드를 입력해주세요.\n예: 삼성전자 / 005930")
        return

    msg = await update.message.reply_text(f"⏳ <b>{query}</b> 분석 중...", parse_mode="HTML")

    try:
        from stock.analyzer import analyze_stock

        # 분석 동시 실행 수 제한으로 CPU/API 폭주 방지
        async with _ANALYSIS_SEMAPHORE:
            result = await analyze_stock(query)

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
    """/token — 재시작 전후를 합친 AI 비용·성공·오류 현황."""
    if not await _check_command_cooldown(update, "/token"):
        return

    from utils.ai_client import get_token_usage
    usage = get_token_usage()
    await update.message.reply_text(_format_ai_usage_message(usage), parse_mode="HTML")


def _format_ai_usage_message(usage: dict) -> str:
    """비용·성공·대체 여부가 먼저 보이는 /token 본문."""
    from utils.ai_client import issue_labels

    requests_count = int(usage.get("requests", 0) or 0)
    successes = int(usage.get("successes", 0) or 0)
    failures = int(usage.get("final_failures", 0) or 0)
    replacements = int(usage.get("replacements", 0) or 0)
    blocked = int(usage.get("quality_blocked", 0) or 0)
    tracking_available = usage.get("tracking_available", True) is not False

    if not tracking_available:
        status = "🟠 AI 사용량 기록 확인 필요"
    elif requests_count == 0:
        status = "⚪ 오늘 AI 설명 요청 없음"
    elif successes == 0 and failures:
        status = "🔴 AI 설명 실패 · 계산 설명으로 대체 중"
    elif replacements:
        status = "🟡 일부 AI 설명을 계산 설명으로 대체"
    else:
        status = "🟢 AI 설명 정상"

    openrouter_attempts = int(usage.get("openrouter_attempts", 0) or 0)
    openrouter_request_limit = max(1, int(usage.get("openrouter_request_limit", 50) or 50))
    pct = max(0.0, min(100.0, openrouter_attempts / openrouter_request_limit * 100))
    filled = min(10, int(pct // 10))
    bar = "█" * filled + "░" * (10 - filled)

    openrouter_tokens = int(usage.get("openrouter_tokens", 0) or 0)
    openrouter_token_limit = max(1, int(usage.get("openrouter_token_limit", 1) or 1))

    lines = [
        "🤖 <b>[현재 AI 사용 현황]</b>",
        "",
        f"현재 상태: {status}",
        "비용 정책: OpenRouter 무료 모델만 사용 · Groq 제공 한도 준수",
    ]
    if not tracking_available:
        lines.extend(
            [
                "※ 추천·AI 설명은 계속 작동하지만 아래 숫자가 일부 빠질 수 있음",
            ]
        )
    lines.extend([
        "",
        f"요청 {requests_count}건",
        f"├ AI 설명 성공: {successes}건",
        f"├ 최종 실패: {failures}건",
        f"├ 계산 설명 대체: {replacements}건",
        f"└ 형식 차단: {blocked}건",
        "",
        "<b>OpenRouter 무료 모델</b>",
        f"├ 요청 사용: {openrouter_attempts} / {openrouter_request_limit}회 {bar}",
        f"├ 요청 남음: {int(usage.get('openrouter_request_remaining', 0) or 0)}회",
        f"├ SORI 보호 토큰: {openrouter_tokens:,} / {openrouter_token_limit:,}",
        f"└ 초기화: {html.escape(str(usage.get('next_reset_at') or '매일 09:00 KST'), quote=False)}",
        "",
        "<b>Groq 예비 경로</b>",
        f"├ 성공 {int(usage.get('groq_successes', 0) or 0)} / 시도 {int(usage.get('groq_attempts', 0) or 0)}회",
        _groq_limit_line(usage),
        _groq_reset_line(usage, "groq_reset_requests_at", "├ 요청 초기화"),
        _groq_token_line(usage),
        _groq_reset_line(usage, "groq_reset_tokens_at", "└ 토큰 초기화"),
    ])

    last_success_at = str(usage.get("last_success_at") or "")
    if last_success_at:
        provider = html.escape(str(usage.get("last_success_provider") or ""), quote=False)
        model = html.escape(str(usage.get("last_success_model") or ""), quote=False)
        lines.extend(
            [
                "",
                f"최근 성공: {_format_kst_timestamp(last_success_at)} · {provider} / {model}",
            ]
        )
    last_issue = str(usage.get("last_issue_code") or "")
    if last_issue:
        reason = issue_labels([last_issue])[0]
        location = html.escape(str(usage.get("last_issue_context") or "AI 설명"), quote=False)
        lines.append(f"최근 문제: {location} · {html.escape(reason, quote=False)}")
    return "\n".join(lines)


def _groq_limit_line(usage: dict) -> str:
    limit = usage.get("groq_call_limit")
    remaining = usage.get("groq_request_remaining")
    if not limit or remaining is None:
        return "├ 제공처 남은 요청: 첫 정상 호출 후 확인"
    return f"├ 제공처 남은 요청: {int(remaining):,} / {int(limit):,}회"


def _groq_token_line(usage: dict) -> str:
    limit = usage.get("groq_token_limit")
    remaining = usage.get("groq_token_remaining")
    if not limit or remaining is None:
        return "├ 제공처 남은 토큰: 첫 정상 호출 후 확인"
    return f"├ 제공처 남은 토큰: {int(remaining):,} / {int(limit):,}"


def _format_kst_timestamp(raw: str) -> str:
    if not raw:
        return "확인 전"
    try:
        reset_dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(_KST)
        return reset_dt.strftime("%m-%d %H:%M:%S KST")
    except ValueError:
        return "확인 전"


def _groq_reset_line(usage: dict, key: str, label: str) -> str:
    rendered = _format_kst_timestamp(str(usage.get(key) or ""))
    suffix = rendered if rendered != "확인 전" else "Groq 응답 헤더 확인 전"
    return f"{label}: {suffix}"


async def theme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /theme — 키움 급상승 테마 TOP5
    (요청 시각 기준 데이터 컷오프 적용)
    """
    if not await _check_command_cooldown(update, "/theme", _EXPENSIVE_COMMAND_COOLDOWN_SEC):
        return

    from stock.theme_mapper import (
        get_realtime_rising_themes,
        get_theme_cache_age_sec,
        get_theme_stocks,
    )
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

            lines.append(
                f"{idx}) <b>{theme_name}</b>\n"
                f" - 이유: {reason}"
            )

        ts_text = datetime.now(tz=_KST).strftime("%Y-%m-%d %H:%M:%S KST")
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
    /report — 최근 7일 이내 평가 완료된 실매매 성적표 조회
    (명령어 요청 시각 기준)
    """
    if not await _check_command_cooldown(update, "/report", _DEFAULT_COMMAND_COOLDOWN_SEC):
        return

    msg = await update.message.reply_text("⏳ 실매매 성적표 조회 중...")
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
    토스 종료 주문 조회 후에도 매도가 없을 때만 쓰는 수동 보정 입력.
    """
    if not await _check_command_cooldown(update, "/sell", _DEFAULT_COMMAND_COOLDOWN_SEC):
        return
    args = list(context.args or [])
    if len(args) not in (4, 5):
        try:
            from stock.backtest import previous_market_day
            from stock.toss_order_tracker import get_manual_sell_candidates, sync_toss_executions_for_rec_date

            trade_day = _sell_trade_day_from_update(update).date()
            rec_date = previous_market_day(trade_day).isoformat()
            await asyncio.to_thread(sync_toss_executions_for_rec_date, rec_date, trade_date=trade_day)
            candidates = await asyncio.to_thread(get_manual_sell_candidates, trade_day)
        except Exception as exc:
            await update.message.reply_text(f"토스 실제 체결 조회에 실패했습니다. 잠시 후 다시 시도해 주세요. ({type(exc).__name__})")
            return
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
        from stock.backtest import previous_market_day
        from stock.toss_order_tracker import get_manual_sell_candidates, sync_toss_executions_for_rec_date
        from stock.trade_review import (
            get_sell_execution_for_recommendation,
            has_official_sell_execution,
            record_manual_sell_for_recommendation,
        )

        rec_date = previous_market_day(sell_dt.date()).isoformat()
        await asyncio.to_thread(sync_toss_executions_for_rec_date, rec_date, trade_date=sell_dt.date())
        candidates = get_manual_sell_candidates(sell_dt.date())
        rec_map = {
            _base_stock_code(str(r.get("code") or r.get("stock_code") or "")): r
            for r in candidates
        }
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
            "⚠️ <b>공식 매도 체결 미조회: 사용자가 직접 입력함</b>\n"
            f"- 추천일: {rec_date}\n"
            f"- 종목: {html.escape(str(rec_map[code].get('name') or code), quote=False)} ({code})\n"
            f"- 입력 매도: {sell_dt.strftime('%Y-%m-%d %H:%M')} / {price:,.0f}원 / {qty}주\n"
            "- 토스 종료 주문을 다시 확인한 뒤에도 체결이 없어 수동 기록했습니다."
        )
        send_message(warning)
        await update.message.reply_text(
            f"저장 완료(row {row_id}). 토스 공식 체결이 없는 종목의 사용자 확인 기록으로 저장했습니다."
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
    """
    text = update.message.text.strip()
    user_name = update.effective_user.first_name
    _safe_print(f"📩 '{user_name}'님: {text}")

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
        app.add_handler(CommandHandler("stop", stop_command))
        app.add_handler(CommandHandler("test", test_command))
        app.add_handler(CommandHandler("report", report_command))
        app.add_handler(CommandHandler("theme", theme_command))
        app.add_handler(CommandHandler("token", token_command))
        app.add_handler(CommandHandler("help", help_command))

        # 일반 텍스트 메시지 핸들러 등록
        # filters.TEXT & ~filters.COMMAND = 명령어가 아닌 텍스트만 처리
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

        # 추천·성과 스케줄 등록
        from scheduler.jobs import setup_jobs
        setup_jobs(app)

        _safe_print("✅ 봇 준비 완료! 텔레그램에서 메시지를 보내보세요.")
        _safe_print("⏹️  종료하려면 Ctrl+C를 누르세요.")

        # 슬래시 메뉴 (/ 버튼)에 명령어 목록 등록
        from telegram import BotCommand
        async def _setup_commands():
            await app.bot.set_my_commands([
                BotCommand("ping", "봇 상태 확인"),
                BotCommand("test", "텔레그램/AI 연결 테스트"),
                BotCommand("restart", "봇 재시작"),
                BotCommand("stop", "봇 종료"),
                BotCommand("report", "실매매 성적표(최근 7일)"),
                BotCommand("theme", "키움 급상승 테마 TOP5"),
                BotCommand("token", "AI 비용·성공·오류 현황"),
                BotCommand("help", "전체 명령어 안내"),
            ])
        asyncio.get_event_loop().run_until_complete(_setup_commands())

        # 봇 실행 (메시지가 올 때마다 자동으로 핸들러 호출)
        # poll_interval=1.0 → 1초마다 새 메시지 확인
        app.run_polling(poll_interval=1.0)

    except Exception as e:
        _safe_print(f"❌ 봇 실행 중 오류 발생: {e}")
        raise
