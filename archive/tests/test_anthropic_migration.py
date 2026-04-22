#!/usr/bin/env python3
import sys
sys.path.insert(0, r"C:\Users\k1203\OneDrive\Desktop\sori")

from config import _safe_print as sp
_print = print
print = lambda *a, **k: sp(" ".join(str(x) for x in a))

print("=" * 50)
print("[1] config load")
from config import ANTHROPIC_API_KEY, GROQ_API_KEY, GEMINI_API_KEY
print("OK  ANTHROPIC_API_KEY:", "set" if ANTHROPIC_API_KEY else "None")
print("    GROQ_API_KEY:", "set" if GROQ_API_KEY else "None")
print("    GEMINI_API_KEY:", "set" if GEMINI_API_KEY else "None")

print("\n" + "=" * 50)
print("[2] get_token_usage()")
from news.summarizer import get_token_usage
u = get_token_usage()
print("    Claude:", u["claude_status"])
print("    Groq:  ", u["groq_used"], "/", u["groq_limit"])

print("\n" + "=" * 50)
print("[3] Claude primary call test")
from news.summarizer import call_ai
r = call_ai(
    "You are a Korean stock expert. Answer in Korean only.",
    "Explain the difference between 'yu-sang' and 'mu-sang' in 20 chars.",
    100,
)
print("    Result:", r)

print("\n" + "=" * 50)
print("[4] simplify() test")
from news.summarizer import simplify
text = "Samsung decided on both paid and free capital increase, beating consensus."
result = simplify(text)
print("    original:", text)
print("    result:  ", result)

print("\n" + "=" * 50)
print("ALL TESTS PASSED!")
