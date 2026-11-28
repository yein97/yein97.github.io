"""시장 기억: 기준가, 최근 종가, 정규장 5분 거래량. 규칙 판단(Strategy)의 Context 역할을 한다.

- 기준가: 직전 거래일 정규장의 마지막 5분봉 종가 (공식 종가는 화면 표시용으로 따로 보관)
- 거래량 배수: 그 봉 거래량 / 같은 5분 시간대의 지난 5거래일 평균 (0 이나 빈 값은 평균에서 뺌)
  정규장 봉의 거래량만 저장하므로 프리장·애프터는 거래량 조건을 쓰지 않는다.
"""
from __future__ import annotations

from typing import Optional

from .strategy import Bar


class MarketStore:
    def __init__(self, cal, data: Optional[dict] = None, ref_mode: str = 'last_regular_5m_close',
                 keep_sessions: int = 10, volume_days: int = 5):
        d = data or {}
        self.cal = cal
        self.ref_mode = ref_mode
        self.keep = keep_sessions
        self.volume_days = volume_days
        self.ref = {k: list(v) for k, v in d.get('ref', {}).items()}            # date -> [t, L, S]
        self.official = {k: list(v) for k, v in d.get('official', {}).items()}  # date -> [L, S]
        self.closes = {int(k): tuple(v) for k, v in d.get('closes', {}).items()}  # t -> (L, S)
        self.vol = {k: {int(m): list(x) for m, x in v.items()} for k, v in d.get('vol', {}).items()}  # date -> minute -> [vL, vS]
        self.last_bar = d.get('last_bar')  # dict(t, date, minute, reg, open, close)

    # ----- 저장 -----
    def to_json(self) -> dict:
        return dict(ref=self.ref, official=self.official,
                    closes={str(t): list(v) for t, v in sorted(self.closes.items())},
                    vol={k: {str(m): x for m, x in sorted(v.items())} for k, v in sorted(self.vol.items())},
                    last_bar=self.last_bar)

    def prune(self, now: float) -> None:
        for name in ('ref', 'official', 'vol'):
            dct = getattr(self, name)
            for k in sorted(dct)[:-self.keep]:
                del dct[k]
        cutoff = now - 4 * 86400
        for t in [t for t in self.closes if t < cutoff]:
            del self.closes[t]

    # ----- 넣기 -----
    def ingest_bar(self, b: Bar) -> None:
        self.closes[b.t] = tuple(b.close)
        if b.reg:
            r = self.ref.get(b.date)
            if r is None or b.t >= r[0]:
                self.ref[b.date] = [b.t, b.close[0], b.close[1]]
        if self.last_bar is None or b.t >= self.last_bar['t']:
            self.last_bar = dict(t=b.t, date=b.date, minute=b.minute, reg=b.reg, open=list(b.open), close=list(b.close))

    def ingest_volume(self, date: str, minute: int, j: int, v: Optional[float]) -> None:
        if v is None:
            return
        slot = self.vol.setdefault(date, {}).setdefault(minute, [None, None])
        slot[j] = float(v)

    def set_official(self, date: str, j: int, close: float) -> None:
        self.official.setdefault(date, [None, None])[j] = float(close)

    # ----- Context -----
    def ref_date(self, date: str) -> str:
        return self.cal.previous_session(date)

    def ref_close(self, date: str) -> Optional[tuple]:
        pd_ = self.ref_date(date)
        if self.ref_mode == 'official_close':
            o = self.official.get(pd_)
            if o and None not in o:
                return tuple(o)
        r = self.ref.get(pd_)
        return (r[1], r[2]) if r else None

    def close_at(self, t: int) -> Optional[tuple]:
        return self.closes.get(t)

    def relvol(self, date: str, minute: int, j: int) -> Optional[float]:
        today = self.vol.get(date, {}).get(minute)
        if today is None or today[j] is None:
            return None
        dates = sorted(d for d in self.vol if d < date)[-self.volume_days:]
        ref = [self.vol[p][minute][j] for p in dates
               if minute in self.vol[p] and self.vol[p][minute][j] is not None and self.vol[p][minute][j] > 0]
        if not ref:
            return None
        return today[j] / (sum(ref) / len(ref))
