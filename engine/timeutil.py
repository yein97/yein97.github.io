"""시간 변환: UTC epoch ↔ 미국 동부(ET) / 한국(KST). 서머타임은 zoneinfo 가 처리한다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
KST = ZoneInfo('Asia/Seoul')
WD_KO = '월화수목금토일'


def et_dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, ET)


def kst_dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, KST)


@lru_cache(maxsize=1 << 17)
def _et_dm(t: int) -> tuple:
    d = datetime.fromtimestamp(t, ET)
    return d.strftime('%Y-%m-%d'), d.hour * 60 + d.minute


def et_date(t: float) -> str:
    return _et_dm(int(t))[0]


def et_minute(t: float) -> int:
    return _et_dm(int(t))[1]


def et_epoch(date: str, hh: int, mm: int = 0) -> int:
    """ET 날짜·시각 → epoch (그날의 서머타임 여부 반영)."""
    y, m, d = map(int, date.split('-'))
    return int(datetime(y, m, d, hh, mm, tzinfo=ET).timestamp())


def hm(dt: datetime) -> str:
    return dt.strftime('%H:%M')


def both(t: float) -> str:
    """'11/20(금) 04:05 ET · 18:05 KST' 형식."""
    e, k = et_dt(t), kst_dt(t)
    return f'{e.month}/{e.day}({WD_KO[e.weekday()]}) {hm(e)} ET · {hm(k)} KST'


def both_short(t: float) -> str:
    e, k = et_dt(t), kst_dt(t)
    return f'{hm(k)} KST / {hm(e)} ET'


def bar_label(t: int) -> str:
    """신호 봉: '04:00~04:05 ET (18:00 KST)'."""
    e, k = et_dt(t), kst_dt(t)
    return f'{e.month}/{e.day} {hm(e)}~{hm(et_dt(t + 300))} ET ({hm(k)} KST)'


def dur_ko(sec: float) -> str:
    sec = max(0, int(round(sec)))
    if sec < 60:
        return f'{sec}초'
    m, s = divmod(sec, 60)
    if m < 60:
        return f'{m}분' + (f' {s}초' if s and m < 10 else '')
    h, m = divmod(m, 60)
    return f'{h}시간 {m}분' if m else f'{h}시간'


def utc_iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def add_days(date: str, n: int) -> str:
    y, m, d = map(int, date.split('-'))
    return (datetime(y, m, d) + timedelta(days=n)).strftime('%Y-%m-%d')
