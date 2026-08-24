# decorators.py
# SORI 전역 데코레이터 — 에러 핸들링, 로깅, 알림 중앙화
#
# 사용 예:
#   from decorators import safe_alert
#   @safe_alert("키움 API 호출")
#   def get_stock_info(code: str) -> dict: ...

import functools
import logging
import traceback

logger = logging.getLogger("sori.decorators")


def safe_alert(context: str, alert: bool = True, default=None):
    """
    예외 발생 시 자동으로 로깅 + 텔레그램 오류 알림을 별내는 데코레이터.

    매개변수:
        context (str): 오류 알림에 표시될 문맥(예: "screener enrich 실패")
        alert (bool): 텔레그램 오류 알림 전송 여부 (기본값: True)
        default: 예외 발생 시 반환할 기본값. None이면 예외를 재발생.

    사용 예:
        @safe_alert("데이터 저장 실패", default=-1)
        def save_data(...): ...
    """
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                logger.warning("%s: %s", context, e)
                if alert:
                    try:
                        from telegram_bot.sender import send_error_alert
                        send_error_alert(context, e, traceback.format_exc())
                    except Exception:
                        pass
                if default is not None:
                    return default
                raise
        return wrapper
    return decorator


def async_safe_alert(context: str, alert: bool = True, default=None):
    """
    async 함수 전용 safe_alert.
    """
    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except Exception as e:
                logger.warning("%s: %s", context, e)
                if alert:
                    try:
                        from telegram_bot.sender import send_error_alert
                        send_error_alert(context, e, traceback.format_exc())
                    except Exception:
                        pass
                if default is not None:
                    return default
                raise
        return wrapper
    return decorator


def retry_on_error(max_attempts: int = 3, delay: float = 1.0, exceptions=(Exception,)):
    """
    지정된 예외 발생 시 자동 재시도 데코레이터.

    사용 예:
        @retry_on_error(max_attempts=3, delay=2.0)
        def fetch_data(): ...
    """
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            import time
            last_exception = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return fn(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    logger.warning(
                        "%s 재시도 %d/%d: %s", fn.__name__, attempt, max_attempts, e
                    )
                    if attempt < max_attempts:
                        time.sleep(delay)
            raise last_exception
        return wrapper
    return decorator
