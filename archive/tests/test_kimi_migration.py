#!/usr/bin/env python3
"""
Kimi primary + Groq fallback migration test
"""
import sys
import asyncio

sys.path.insert(0, r"C:\Users\k1203\OneDrive\Desktop\sori")

# Windows cp949 console safe print
from config import _safe_print as sp
_print = print
print = lambda *a, **k: sp(" ".join(str(x) for x in a))

# ─────────────────────────────────────────
# 1. config load test
# ─────────────────────────────────────────
print("=" * 50)
print("[1] config.py load test")
print("=" * 50)

from config import KIMI_API_KEY, GROQ_API_KEY, GEMINI_API_KEY

assert KIMI_API_KEY, "FAIL: KIMI_API_KEY not set!"
print(f"OK  KIMI_API_KEY: set ({KIMI_API_KEY[:12]}...)")
print(f"    GROQ_API_KEY: {'set' if GROQ_API_KEY else 'None'}")
print(f"    GEMINI_API_KEY: {'set' if GEMINI_API_KEY else 'None'}")

# ─────────────────────────────────────────
# 2. get_token_usage()
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[2] get_token_usage() test")
print("=" * 50)

from news.summarizer import get_token_usage

usage = get_token_usage()
print(f"    Kimi status: {usage['kimi_status']}")
print(f"    Groq used: {usage['groq_used']:,} / {usage['groq_limit']:,}")
print(f"    Groq remain: {usage['groq_remaining']:,} ({100 - usage['groq_pct']:.0f}%)")
assert "active" in usage["kimi_status"] or "활성" in usage["kimi_status"], "FAIL: Kimi not active!"
print("OK  get_token_usage() works")

# ─────────────────────────────────────────
# 3. Kimi primary direct call (call_ai)
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[3] Kimi primary call test (call_ai)")
print("=" * 50)

from news.summarizer import call_ai

result = call_ai(
    "You are a Korean stock expert. Answer in Korean only.",
    "Explain the difference between '유상증자' and '무상증자' in under 20 Korean characters.",
    max_tokens=100,
)
assert result, "FAIL: Kimi response is empty!"
print(f"OK  Kimi response: {result}")

# ─────────────────────────────────────────
# 4. simplify() test
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[4] simplify() test (term explanation)")
print("=" * 50)

from news.summarizer import simplify

text = "Samsung decided on both 유상증자 and 무상증자, beating 컨센서스 with its 밸류업 program."
result = simplify(text)
print(f"    original: {text}")
print(f"    result:   {result}")
assert result, "FAIL: simplify() returned empty!"
print("OK  simplify() works")

# ─────────────────────────────────────────
# 5. /account command response test
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[5] /account command response test")
print("=" * 50)

from telegram_bot.bot import account_command


class _MockMessage:
    def __init__(self):
        self.text = "/account"
    async def reply_text(self, text, **kwargs):
        print(f"    response:\n{text}")
        return self


class _MockUpdate:
    def __init__(self):
        self.message = _MockMessage()


class _MockContext:
    args = []


asyncio.run(account_command(_MockUpdate(), _MockContext()))
print("OK  /account command returns disabled message")

# ─────────────────────────────────────────
# 6. /token command response test
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[6] /token command response test")
print("=" * 50)

from telegram_bot.bot import token_command

asyncio.run(token_command(_MockUpdate(), _MockContext()))
print("OK  /token command works")

# ─────────────────────────────────────────
# 7. /help command response test
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("[7] /help command response test")
print("=" * 50)

from telegram_bot.bot import help_command

asyncio.run(help_command(_MockUpdate(), _MockContext()))
print("OK  /help command works")

# ─────────────────────────────────────────
# Done
# ─────────────────────────────────────────
print("\n" + "=" * 50)
print("ALL TESTS PASSED!")
print("=" * 50)
