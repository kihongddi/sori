# stock/account_monitor.py
# 계좌 자동 모니터링 — 손절/익절/트레일링스탑 + 미체결 자동정리

import logging
import threading
import time as _time
from datetime import datetime, timedelta
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.account_monitor")


def _market_tag(code: str) -> str:
    try:
        from stock.data import is_nxt_eligible
        return "[NXT]" if is_nxt_eligible(code) else "[KRX]"
    except Exception:
        return "[KRX]"


class AccountMonitor:
    """
    계좌 자동 모니터링 봇.
    - 일정 간격으로 체결잔고 체크
    - 손절(-3%) / 익절 1차(+5% 절반매도) / 트레일링 스탑 실행
    """

    def __init__(self, stop_loss_pct: float = -3.0, take_profit_pct: float = 5.0,
                 trailing_pct: float = 2.0, check_interval: int = 30):
        self.stop_loss = stop_loss_pct
        self.take_profit = take_profit_pct
        self.trailing = trailing_pct
        self.interval = check_interval
        self._thread = None
        self._running = False
        self._lock = threading.Lock()
        self._trailing_stops: dict[str, float] = {}  # code -> 최고 수익률
        self._sold_half: set = set()                 # 절반 매도 완료 종목
        self._notified: dict[str, float] = {}        # code -> 마지막 알림 시각

    def start(self):
        if not kw.is_configured():
            logger.warning("AccountMonitor 시작 스킵: 키움 API 미설정")
            return

        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._running = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            logger.info("AccountMonitor 스레드 시작 (interval=%ds)", self.interval)

    def stop(self):
        with self._lock:
            self._running = False

    def reset_state(self, code: str = None):
        """특정 종목 또는 전체 상태 초기화."""
        with self._lock:
            if code:
                self._trailing_stops.pop(code, None)
                self._sold_half.discard(code)
                self._notified.pop(code, None)
            else:
                self._trailing_stops.clear()
                self._sold_half.clear()
                self._notified.clear()

    def _run(self):
        while self._running:
            try:
                self._check()
            except Exception as e:
                logger.error("AccountMonitor 체크 오류: %s", e)
            _time.sleep(self.interval)

    def _check(self):
        if not kw.is_configured():
            logger.info("AccountMonitor 체크 스킵: 키움 API 미설정")
            return

        balance = kw.get_account_balance()
        holdings = balance.get("holdings", [])
        now = _time.time()

        for h in holdings:
            code = h["code"]
            avg_buy = h["avg_buy"]
            price = h["price"]
            qty = h["qty"]

            if avg_buy <= 0 or qty <= 0:
                continue

            ret_pct = (price - avg_buy) / avg_buy * 100

            # 손절
            if ret_pct <= self.stop_loss:
                if now - self._notified.get(code, 0) > 60:
                    self._notified[code] = now
                    logger.warning("손절 실행: %s %.1f%%", code, ret_pct)
                    try:
                        kw.sell_stock(code, qty, trde_tp="3")
                        self._notify(f"🔴 손절 실행: {_market_tag(code)} {h['name']}({code}) {ret_pct:.1f}%")
                    except Exception as e:
                        logger.error("손절 주문 실패 (%s): %s", code, e)
                continue

            # 익절 1차: 절반 매도
            if ret_pct >= self.take_profit and code not in self._sold_half:
                half_qty = max(1, qty // 2)
                logger.info("익절 1차(절반매도): %s %.1f%%", code, ret_pct)
                try:
                    kw.sell_stock(code, half_qty, trde_tp="3")
                    self._sold_half.add(code)
                    self._trailing_stops[code] = ret_pct
                    self._notify(f"🟢 익절 1차: {_market_tag(code)} {h['name']}({code}) {ret_pct:.1f}% (절반 매도 {half_qty}주)")
                except Exception as e:
                    logger.error("익절 주문 실패 (%s): %s", code, e)
                continue

            # 트레일링 스탑 (절반 매도 후)
            if code in self._sold_half:
                max_pct = self._trailing_stops.get(code, ret_pct)
                if ret_pct > max_pct:
                    self._trailing_stops[code] = ret_pct
                elif max_pct - ret_pct >= self.trailing:
                    if now - self._notified.get(code, 0) > 60:
                        self._notified[code] = now
                        logger.warning("트레일링 스탑: %s %.1f%% (최고 %.1f%%)", code, ret_pct, max_pct)
                        try:
                            kw.sell_stock(code, qty, trde_tp="3")
                            self._notify(f"🟡 트레일링 스탑: {_market_tag(code)} {h['name']}({code}) {ret_pct:.1f}%")
                        except Exception as e:
                            logger.error("트레일링 스탑 주문 실패 (%s): %s", code, e)

    def _notify(self, msg: str):
        try:
            from telegram_bot.sender import send_message
            send_message(msg)
        except Exception:
            pass


def auto_cancel_uncleared(target_hour: int = 15, target_minute: int = 20):
    """
    지정 시간까지 대기 후 미체결 주문 전체 취소.
    scheduler에서 장 마감 직전 호출.
    """
    if not kw.is_configured():
        logger.warning("미체결 자동취소 스킵: 키움 API 미설정")
        return

    now = datetime.now()
    target = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    if now > target:
        target += timedelta(days=1)

    wait_sec = (target - now).total_seconds()
    if wait_sec > 3600:
        logger.info("미체결 자동취소 대기: %.0f초 후 (%02d:%02d)", wait_sec, target_hour, target_minute)
        _time.sleep(wait_sec)

    try:
        orders = kw.get_uncleared_orders()
        count = 0
        for o in orders:
            try:
                kw.cancel_order(o["seq"], o["code"], o["qty"])
                count += 1
            except Exception as e:
                logger.error("주문 취소 실패 (%s): %s", o.get("code"), e)

        msg = f"📋 장 마감 대비 미체결 {count}건 자동 취소 완료"
        logger.info(msg)
        try:
            from telegram_bot.sender import send_message
            send_message(msg)
        except Exception:
            pass
    except Exception as e:
        logger.error("미체결 자동취소 실패: %s", e)


def get_account_summary_text() -> str:
    """텔레그램 출력용 계좌 요약 텍스트 생성."""
    if not kw.is_configured():
        return "❌ 계좌 조회 불가: 키움 API 키가 설정되어 있지 않습니다."

    try:
        deposit = kw.get_deposit()
        balance = kw.get_account_balance()
    except Exception as e:
        return f"❌ 계좌 조회 실패: {e}"

    lines = [
        "💰 <b>내 계좌 요약</b>",
        "",
        f"예수금: {deposit.get('deposit', 0):,}원",
        f"주문가능: {deposit.get('orderable', 0):,}원",
        f"총평가: {balance.get('eval_total', 0):,}원",
        f"총손익: {balance.get('pl_total', 0):+,}원 ({balance.get('pl_rate', 0):+.2f}%)",
        "",
        f"<b>보유 종목 ({len(balance.get('holdings', []))}종목)</b>",
    ]

    for h in balance.get("holdings", [])[:10]:
        avg = h.get("avg_buy", 0)
        price = h.get("price", 0)
        ret = ((price - avg) / avg * 100) if avg > 0 else 0
        icon = "🟢" if ret > 0 else "🔴" if ret < 0 else "⚪"
        lines.append(f"  {icon} {_market_tag(h['code'])} {h['name']}({h['code']}) {h['qty']}주 | 매입 {avg:,}원 → 현재 {price:,}원 ({ret:+.1f}%)")

    return "\n".join(lines)
