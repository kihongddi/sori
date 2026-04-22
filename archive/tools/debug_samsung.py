# debug_samsung.py
# 삼성전자(005930) 키움 API 원본 응답 진단
#
# 사용법: py debug_samsung.py
# 목적: HTS 실제 값 vs API 응답 값 비교

import sys, os, json
sys.path.insert(0, os.path.dirname(__file__))

import logging
logging.basicConfig(level=logging.WARNING)

from stock import kiwoom_api as kw

CODE = "005930"
print(f"\n{'='*50}")
print(f" 삼성전자({CODE}) 키움 API 원본 진단")
print(f"{'='*50}\n")

# ── ka10003 체결정보 원본 ──────────────────
print("[1] ka10003 체결정보 — 원본 JSON")
body3 = kw._call("ka10003", "/api/dostk/stkinfo", {"stk_cd": CODE})
cntr = body3.get("cntr_infr", [])
if cntr:
    latest = cntr[0]
    print(f"  최신 체결 raw: {json.dumps(latest, ensure_ascii=False)}")
    print(f"  → cur_prc raw = {latest.get('cur_prc')!r}")
    print(f"  → pre_rt  raw = {latest.get('pre_rt')!r}")
    print(f"  → acc_trde_qty raw = {latest.get('acc_trde_qty')!r}")
    print(f"  → 파싱된 현재가 = {kw._parse_price(latest.get('cur_prc')):,}원")
    print(f"  → 파싱된 등락률 = {kw._parse_float(latest.get('pre_rt'))}%")
    print(f"  → 파싱된 거래량 = {kw._parse_int(latest.get('acc_trde_qty')):,}주")
else:
    print("  cntr_infr 없음 — 장 전/후 가능")
print()

# ── ka10007 시세표성정보 원본 ──────────────
print("[2] ka10007 시세표성정보 — 원본 JSON")
body7 = kw._call("ka10007", "/api/dostk/mrkcond", {"stk_cd": CODE})
print(f"  cur_prc raw       = {body7.get('cur_prc')!r}")
print(f"  flu_rt  raw       = {body7.get('flu_rt')!r}")
print(f"  trde_qty raw      = {body7.get('trde_qty')!r}")
print(f"  trde_prica raw    = {body7.get('trde_prica')!r}  (단위: 백만원)")
print(f"  pred_close_pric   = {body7.get('pred_close_pric')!r}")
print(f"  pred_trde_qty raw = {body7.get('pred_trde_qty')!r}")
print(f"  pred_trde_prica   = {body7.get('pred_trde_prica')!r}")
print(f"  flo_stkcnt raw    = {body7.get('flo_stkcnt')!r}")
print()
print(f"  → 파싱된 현재가   = {kw._parse_price(body7.get('cur_prc')):,}원")
print(f"  → 파싱된 등락률   = {kw._parse_float(body7.get('flu_rt'))}%")
print(f"  → 파싱된 거래량   = {kw._parse_int(body7.get('trde_qty')):,}주")
tv = (kw._parse_int(body7.get("trde_prica")) or kw._parse_int(body7.get("pred_trde_prica"))) * 1_000_000
print(f"  → 파싱된 거래대금 = {tv:,}원 ({tv//100_000_000:,}억원)")
print(f"  → 전일종가        = {kw._parse_int(body7.get('pred_close_pric')):,}원")
print(f"  → 전일거래량      = {kw._parse_int(body7.get('pred_trde_qty')):,}주")
print()

# ── ka10081 최신 일봉 ──────────────────────
print("[3] ka10081 일봉 최신 3일")
rows = kw.get_ohlcv(CODE, days=5)
for r in rows[-3:]:
    print(f"  {r['date']}  종가={r['close']:,}원  거래량={r['volume']:,}주  거래대금={r['value']:,}원")
print()

print("※ HTS에서 보이는 현재가/거래량과 비교해서 어디가 다른지 알려주세요.")
