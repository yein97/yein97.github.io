"""Yahoo Finance chart API (비공식) — 5분봉 가져오기, 완성된 봉만 고르기, SOXL·SOXS 시각 맞추기.

지키는 것:
- 정직한 User-Agent (브라우저 흉내 내지 않음), 재시도·백오프, query1/query2 번갈아 사용
- 같은 요청은 1분에 1번까지
- 진행 중인 봉, 종가가 없는 봉, 시가·고가·저가·종가가 모순되는 봉은 버림
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Optional

from .strategy import Bar
from .timeutil import et_date, et_minute

HOSTS = ('query1.finance.yahoo.com', 'query2.finance.yahoo.com')
UA = 'soxl-soxs-signal-bot/1.0 (personal signal notifier; github.com/yein97)'


class YahooError(Exception):
    pass


class Yahoo:
    def __init__(self, min_interval: float = 60.0, timeout: float = 15.0, clock=time.time, sleep=time.sleep, opener=None):
        self.min_interval = min_interval
        self.timeout = timeout
        self.clock, self.sleep = clock, sleep
        self.opener = opener or urllib.request.urlopen
        self.last_try = {}       # 요청 키 → 마지막 요청 시각
        self.cache = {}          # 요청 키 → 마지막 성공 결과
        self.host_i = 0
        self.fail_streak = 0     # 연속 실패 요청 수
        self.last_error = None

    def _get(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
        try:
            with self.opener(req, timeout=self.timeout) as f:
                return json.loads(f.read())
        except urllib.error.HTTPError as e:
            raise YahooError(f'HTTP {e.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise YahooError(type(e).__name__ + ': ' + str(e)[:80]) from None

    def chart(self, symbol: str, rng: str = '2d', interval: str = '5m', prepost: bool = True) -> dict:
        key = (symbol, rng, interval, prepost)
        now = self.clock()
        since = now - self.last_try.get(key, -1e18)
        if since < self.min_interval:
            wait = self.min_interval - since
            if wait > 5 and key in self.cache:
                return self.cache[key]
            self.sleep(wait)
        err = None
        for attempt in range(2):
            host = HOSTS[self.host_i % len(HOSTS)]
            self.host_i += 1
            url = (f'https://{host}/v8/finance/chart/{symbol}?interval={interval}&range={rng}'
                   f'&includePrePost={"true" if prepost else "false"}')
            self.last_try[key] = self.clock()
            try:
                j = self._get(url)
                res = (j.get('chart') or {}).get('result')
                if not res:
                    raise YahooError('결과 없음: ' + str((j.get('chart') or {}).get('error'))[:80])
                self.cache[key] = res[0]
                self.fail_streak = 0
                self.last_error = None
                return res[0]
            except YahooError as e:
                err = e
                self.fail_streak += 1
                self.last_error = str(e)
                if attempt == 0:
                    self.sleep(min(30.0, 3.0 * 2 ** min(self.fail_streak - 1, 3)))
        raise err


def parse_chart(res: dict, now: float, grace: float) -> tuple:
    """→ (완성된 봉 {t: dict(o,h,l,c,v)}, 종가가 있는 모든 봉 시각 집합(진행 중 포함))"""
    ts = res.get('timestamp') or []
    q = ((res.get('indicators') or {}).get('quote') or [{}])[0]
    col = lambda k: q.get(k) or [None] * len(ts)
    O, H, L, C, V = col('open'), col('high'), col('low'), col('close'), col('volume')
    bars, seen = {}, set()
    for i, t in enumerate(ts):
        t = int(t)
        c = C[i]
        if c is None or t % 300:
            continue
        seen.add(t)
        if t + 300 + grace > now:          # 진행 중이거나 막 끝난 봉
            continue
        o, h, lo = O[i], H[i], L[i]
        if o is None or h is None or lo is None or min(o, h, lo, c) <= 0:
            continue
        tol = 1e-6 * max(o, h, lo, c)
        if h + tol < max(o, c) or lo - tol > min(o, c) or h + tol < lo:   # 모순되는 봉
            continue
        bars[t] = dict(o=float(o), h=float(h), l=float(lo), c=float(c), v=None if V[i] is None else float(V[i]))
    return bars, seen


def aggregate_1m(res: dict, now: float, grace: float) -> tuple:
    """1분봉 → 5분 칸 봉 (parse_chart 와 같은 모양). Yahoo 5분봉에 없는 칸(예: 19:00~19:55 ET)을 채울 때 쓴다.
    시가 = 칸의 첫 1분봉 시가, 종가 = 마지막 1분봉 종가, 고가·저가 = 최대·최소, 거래량 = 합."""
    ts = res.get('timestamp') or []
    q = ((res.get('indicators') or {}).get('quote') or [{}])[0]
    col = lambda k: q.get(k) or [None] * len(ts)
    O, H, L, C, V = col('open'), col('high'), col('low'), col('close'), col('volume')
    groups, seen = {}, set()
    for i in sorted(range(len(ts)), key=lambda k: ts[k]):
        t, c = int(ts[i]), C[i]
        if c is None or t % 60:
            continue
        slot = t - t % 300
        seen.add(slot)
        o, h, lo = O[i], H[i], L[i]
        if o is None or h is None or lo is None or min(o, h, lo, c) <= 0:
            continue
        tol = 1e-6 * max(o, h, lo, c)
        if h + tol < max(o, c) or lo - tol > min(o, c):
            continue
        g = groups.get(slot)
        if g is None:
            groups[slot] = dict(o=float(o), h=float(h), l=float(lo), c=float(c), v=None if V[i] is None else float(V[i]))
        else:
            g['h'], g['l'], g['c'] = max(g['h'], float(h)), min(g['l'], float(lo)), float(c)
            if V[i] is not None:
                g['v'] = (g['v'] or 0.0) + float(V[i])
    bars = {t: b for t, b in groups.items() if t + 300 + grace <= now}
    return bars, seen


def align(cal, L: dict, S: dict, seen_l: set, seen_s: set, after_t: int, now: float, wait_sec: float = 600) -> list:
    """두 종목 모두 있는 시각만 봉으로 만든다. 한쪽만 있으면:
    - 빠진 종목에 그보다 뒤 시각의 봉이 이미 있으면 그 시각은 공백으로 보고 건너뛴다.
    - 아직 모르면 기다린다(그 뒤 봉도 처리하지 않음). 10분이 지나도 안 오면 건너뛴다."""
    max_l, max_s = max(seen_l, default=0), max(seen_s, default=0)
    out = []
    for t in sorted(t for t in set(L) | set(S) if t > after_t):
        if t in L and t in S:
            d, m = et_date(t), et_minute(t)
            out.append(Bar(t=t, date=d, minute=m, reg=cal.is_regular(d, m),
                           open=(L[t]['o'], S[t]['o']), close=(L[t]['c'], S[t]['c'])))
            continue
        other_max = max_s if t in L else max_l
        if other_max > t or now - (t + 300) > wait_sec:
            continue
        break
    return out


def parse_daily(res: dict) -> dict:
    """일봉 → {ET 날짜: 공식 종가}"""
    ts = res.get('timestamp') or []
    q = ((res.get('indicators') or {}).get('quote') or [{}])[0]
    C = q.get('close') or [None] * len(ts)
    return {et_date(int(t)): float(c) for t, c in zip(ts, C) if c is not None}


def market_time(res: dict) -> Optional[int]:
    return ((res or {}).get('meta') or {}).get('regularMarketTime')
