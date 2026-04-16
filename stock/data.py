# stock/data.py
# yfinance 기반 주가 데이터 수집
# 참고: TradingAgents (github.com/TauricResearch/TradingAgents) 데이터 레이어 구조

import yfinance as yf
import pandas as pd
import logging

logger = logging.getLogger("sori.stock.data")

# 한국 주식 suffix 매핑
_SUFFIX_MAP = {
    "KS": ".KS",   # 코스피 (KRX)
    "KQ": ".KQ",   # 코스닥
}

def get_ticker(symbol: str) -> str:
    """
    종목코드 또는 종목명을 yfinance ticker 형식으로 변환.
    예: "005930" → "005930.KS", "삼성전자" → yfinance Search로 탐색
    """
    # 숫자 6자리면 한국 주식으로 간주 (코스피 우선)
    if symbol.isdigit() and len(symbol) == 6:
        return f"{symbol}.KS"
    # 이미 suffix 포함된 경우
    if "." in symbol:
        return symbol
    # 종목명으로 검색
    try:
        results = yf.Search(symbol, max_results=1)
        quotes = results.quotes
        if quotes:
            return quotes[0].get("symbol", symbol)
    except Exception as e:
        logger.warning("ticker 검색 실패 (%s): %s", symbol, e)
    return symbol


def get_ohlcv(symbol: str, period: str = "3mo") -> pd.DataFrame:
    """
    OHLCV 데이터 반환.
    period: 1d, 5d, 1mo, 3mo, 6mo, 1y
    """
    ticker = get_ticker(symbol)
    try:
        df = yf.Ticker(ticker).history(period=period)
        if df.empty:
            logger.warning("OHLCV 데이터 없음: %s", ticker)
        return df
    except Exception as e:
        logger.error("OHLCV 수집 실패 (%s): %s", ticker, e)
        return pd.DataFrame()


def get_info(symbol: str) -> dict:
    """종목 기본 정보 (시가총액, 섹터, PER 등)"""
    ticker = get_ticker(symbol)
    try:
        return yf.Ticker(ticker).info
    except Exception as e:
        logger.error("종목 정보 수집 실패 (%s): %s", ticker, e)
        return {}
