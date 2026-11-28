"""거래소 달력 (XNYS): 휴장일, 조기폐장, 세션 시각.

프리장 04:00 ET, 정규장 09:30 ~ 종료(보통 16:00, 조기폐장 13:00), 애프터 ~ 종료 + 4시간(20:00 / 17:00).
"""
from __future__ import annotations

from functools import lru_cache

from .timeutil import ET, et_epoch

PRE_START_MIN = 4 * 60
REG_OPEN_MIN = 9 * 60 + 30


class Calendar:
    def __init__(self, start: str = '2025-01-01'):
        import exchange_calendars as xc
        import pandas as pd
        self._pd = pd
        self.c = xc.get_calendar('XNYS', start=start)

    def _ts(self, date: str):
        return self._pd.Timestamp(date)

    @lru_cache(maxsize=4096)
    def is_session(self, date: str) -> bool:
        try:
            return bool(self.c.is_session(self._ts(date)))
        except Exception:
            return False

    @lru_cache(maxsize=4096)
    def reg_close_min(self, date: str) -> int:
        """정규장 종료 (ET 분). 16:00 → 960, 조기폐장 13:00 → 780."""
        close = self.c.session_close(self._ts(date)).tz_convert(ET)
        return close.hour * 60 + close.minute

    def is_early_close(self, date: str) -> bool:
        return self.is_session(date) and self.reg_close_min(date) < 960

    def is_regular(self, date: str, minute: int) -> bool:
        return self.is_session(date) and REG_OPEN_MIN <= minute < self.reg_close_min(date)

    def post_end_min(self, date: str) -> int:
        return self.reg_close_min(date) + 240

    @lru_cache(maxsize=4096)
    def previous_session(self, date: str) -> str:
        ts = self._ts(date)
        if self.is_session(date):
            p = self.c.previous_session(ts)
        else:
            p = self.c.date_to_session(ts, direction='previous')
        return p.strftime('%Y-%m-%d')

    @lru_cache(maxsize=4096)
    def next_session(self, date: str) -> str:
        ts = self._ts(date)
        n = self.c.next_session(ts) if self.is_session(date) else self.c.date_to_session(ts, direction='next')
        return n.strftime('%Y-%m-%d')

    def previous_sessions(self, date: str, n: int) -> list:
        out, d = [], date
        for _ in range(n):
            d = self.previous_session(d)
            out.append(d)
        return out[::-1]

    def session_bounds(self, date: str) -> dict:
        """그날 세션 시각 (epoch)."""
        rc = self.reg_close_min(date)
        return dict(pre=et_epoch(date, 4), reg_open=et_epoch(date, 9, 30), reg_close=et_epoch(date, rc // 60, rc % 60),
                    post_end=et_epoch(date, (rc + 240) // 60, (rc + 240) % 60))

    def session_name(self, t: float) -> str:
        """'pre' | 'reg' | 'post' | 'closed' (데이마켓 20:00~04:00 은 지원하지 않음 → closed)."""
        from .timeutil import et_date, et_minute
        d, m = et_date(t), et_minute(t)
        if not self.is_session(d):
            return 'closed'
        if PRE_START_MIN <= m < REG_OPEN_MIN:
            return 'pre'
        if REG_OPEN_MIN <= m < self.reg_close_min(d):
            return 'reg'
        if self.reg_close_min(d) <= m < self.post_end_min(d):
            return 'post'
        return 'closed'
