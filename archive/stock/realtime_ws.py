# stock/realtime_ws.py
# 실시간 시세 WebSocket 활용 엔진
#
# 제공 기능:
#   1. 초당 거래량 급증 감지 (0B 주식체결)
#   2. 호가잔량 급변 감지 (0D 주식호가잔량)
#   3. VI 발동/해제 실시간 알림 (1h VI발동/해제)

import logging
import time as _time
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.realtime_ws")


def _ensure_monitor():
    if not hasattr(kw, "_price_monitor"):
        kw._price_monitor = kw.RealtimePriceMonitor()
        kw._price_monitor.start()


def subscribe_price(code: str, callback: callable):
    """0B 주식체결 실시간 구독. callback(code, rtype, values)"""
    _ensure_monitor()
    kw._price_monitor.subscribe(code, "0B", callback)


def subscribe_orderbook(code: str, callback: callable):
    """0D 주식호가잔량 실시간 구독. callback(code, rtype, values)"""
    _ensure_monitor()
    kw._price_monitor.subscribe(code, "0D", callback)


def subscribe_vi(code: str, callback: callable):
    """1h VI발동/해제 실시간 구독. callback(code, rtype, values)"""
    _ensure_monitor()
    kw._price_monitor.subscribe(code, "1h", callback)


def unsubscribe_price(code: str, callback: callable = None):
    _ensure_monitor()
    kw._price_monitor.unsubscribe(code, "0B", callback)


def unsubscribe_orderbook(code: str, callback: callable = None):
    _ensure_monitor()
    kw._price_monitor.unsubscribe(code, "0D", callback)


def unsubscribe_vi(code: str, callback: callable = None):
    _ensure_monitor()
    kw._price_monitor.unsubscribe(code, "1h", callback)


# ═════════════════════════════════════════
# 감지 엔진
# ═════════════════════════════════════════

class VolumeSurgeDetector:
    """
    초당 거래량 급증 감지 엔진.
    0B 실시간 데이터를 받아서 N초 윈도우 내 평균 거래량이
    기준 배수 이상 급증하면 _on_alert(code, avg_per_sec) 호출.
    """

    def __init__(self, threshold_ratio: float = 5.0, window_sec: int = 10, min_base_vol: int = 100, cooldown_sec: int = 60):
        self.threshold = threshold_ratio
        self.window = window_sec
        self.min_base = min_base_vol
        self.cooldown = cooldown_sec
        self._windows: dict[str, list[tuple[float, int]]] = {}  # code -> [(ts, tick_vol)]
        self._prev_acc: dict[str, int] = {}  # code -> 이전 누적 거래량
        self._alerted: dict[str, float] = {}  # code -> 마지막 알림 시각

    def on_tick(self, code: str, rtype: str, values: dict):
        if rtype != "0B":
            return
        try:
            acc_vol = int(str(values.get("15", "0")).replace(",", ""))
        except ValueError:
            return

        now = _time.time()
        tick_vol = acc_vol - self._prev_acc.get(code, acc_vol)
        if tick_vol < 0:
            tick_vol = 0
        self._prev_acc[code] = acc_vol

        if code not in self._windows:
            self._windows[code] = []
        self._windows[code].append((now, tick_vol))
        self._windows[code] = [(t, v) for t, v in self._windows[code] if now - t <= self.window]

        if len(self._windows[code]) >= 3:
            total = sum(v for _, v in self._windows[code])
            avg_per_sec = total / self.window
            if avg_per_sec >= self.min_base * self.threshold:
                last_alert = self._alerted.get(code, 0)
                if now - last_alert >= self.cooldown:
                    self._alerted[code] = now
                    logger.info("거래량 급증 감지! %s: 초당 %.0f주 (배수 %.1f)",
                                code, avg_per_sec, avg_per_sec / max(self.min_base, 1))
                    self._on_alert(code, avg_per_sec)

    def _on_alert(self, code: str, avg_per_sec: float):
        """오버라이드용 알림 콜백."""
        pass


class VIVolatilityAlert:
    """VI(변동성완화장치) 발동/해제 실시간 알림."""

    def __init__(self, alert_callback: callable = None):
        self.alert_callback = alert_callback

    def on_tick(self, code: str, rtype: str, values: dict):
        if rtype != "1h":
            return
        vi_type = values.get("907", "")   # VI 구분
        vi_time = values.get("20", "")    # 발동시간
        vi_price = values.get("10", "")   # 발동가
        msg = f"🚨 VI 발동: {code} | 가격 {vi_price} | 시간 {vi_time}"
        logger.info(msg)
        if self.alert_callback:
            self.alert_callback(code, vi_type, vi_price, vi_time)


class OrderbookChangeDetector:
    """
    호가잔량 급변 감지 (0D).
    매도1호가 잔량이 threshold_pct 이상 사라지면 알림.
    """

    def __init__(self, threshold_pct: float = 80.0, cooldown_sec: int = 30):
        self.threshold = threshold_pct
        self.cooldown = cooldown_sec
        self._prev: dict[str, dict] = {}
        self._alerted: dict[str, float] = {}

    def on_tick(self, code: str, rtype: str, values: dict):
        if rtype != "0D":
            return
        # 키움 실시간 0D 호가잔량 필드 코드
        #   51: 매도1호가잔량, 71: 매수1호가잔량
        #   52~60: 매도2~10호가잔량, 72~80: 매수2~10호가잔량
        try:
            curr = {
                "sell1_vol": int(str(values.get("51", "0")).replace(",", "")),
                "buy1_vol": int(str(values.get("71", "0")).replace(",", "")),
            }
        except ValueError:
            return

        prev = self._prev.get(code)
        if prev and prev["sell1_vol"] > 0:
            drop_pct = (prev["sell1_vol"] - curr["sell1_vol"]) / prev["sell1_vol"] * 100
            if drop_pct >= self.threshold:
                now = _time.time()
                last_alert = self._alerted.get(code, 0)
                if now - last_alert >= self.cooldown:
                    self._alerted[code] = now
                    logger.info("호가잔량 급변! %s: 매도1호가 잔량 %.0f%% 감소 (%d → %d)",
                                code, drop_pct, prev["sell1_vol"], curr["sell1_vol"])
                    self._on_alert(code, "sell_drop", drop_pct, prev["sell1_vol"], curr["sell1_vol"])

        self._prev[code] = curr

    def _on_alert(self, code: str, event: str, drop_pct: float, before: int, after: int):
        """오버라이드용 알림 콜백."""
        pass
