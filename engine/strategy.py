"""SOXL·SOXS 신호 규칙 — 완성된 5분봉을 하나씩 받아 판단하는 상태 기계.

research/reference/scripts/bt7.py 의 sim() 과 같은 순서, 같은 계산식으로 짰다.
(과거 데이터 재생 결과가 expected/ 와 정확히 같아야 하기 때문)

봉 하나를 받을 때마다:
  1) 직전 봉에서 낸 주문이 있으면 이 봉의 시가로 체결한다(모델 체결).
     매수는 예정보다 늦으면(stale) 취소, 매도는 취소하지 않는다.
  2) 대기 중인 주문이 없으면 이 봉의 종가로 판단한다.
     보유 중: 조기 손절 → +5% (탄력 확인) → 손절 → 연장 모드(+15%, 바닥선, 추적)
     보유 없음: 기준가 × 1.07 이상인 종목 매수 (하루 한 번, 두 종목이면 상승률 큰 쪽)
  3) 평가액을 갱신한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol

EPS = 1e-12
SYMBOLS = ('SOXL', 'SOXS')
REASON_KO = {
    'tp': '익절 +5%', 'tp2': '익절 +15%', 'floor': '바닥선 +3%', 'trail': '추적 −5%',
    'sl': '손절 −12%', 'early': '조기 손절 −6%', 'manual': '직접 매도', 'unsold_marked': '보유 중(평가)',
}


@dataclass(frozen=True)
class Bar:
    """SOXL·SOXS 가 시각 기준으로 맞춰진 완성된 5분봉. 값은 (SOXL, SOXS) 순서."""
    t: int          # 봉 시작 시각 (UTC epoch 초)
    date: str       # 미국 거래일 (ET) YYYY-MM-DD
    minute: int     # ET 자정부터 지난 분 (봉 시작)
    reg: bool       # 정규장 봉인지
    open: tuple
    close: tuple


@dataclass
class Params:
    name: str = 'final'
    entry_rise: float = 0.07      # 기준가 대비 +7% 이상이면 매수
    size: float = 0.5             # 모델 현금의 50%
    tp: float = 0.05              # +5% 도달
    sl: float = 0.12              # 손절 −12%
    cond: str = 'mom_any'         # 'mom_any' = 탄력 신호 있으면 연장, 'never' = 항상 +5% 익절(기본안)
    tp2: float = 0.15             # 연장 모드 익절 +15%
    floor: float = 0.03           # 연장 모드 바닥선 +3%
    trail: Optional[float] = 0.05  # 연장 후 최고 종가 대비 −5%
    early_min: Optional[int] = 60  # 체결 후 60분 이내
    early_loss: float = 0.06      # 조기 손절 −6%
    fast_min: int = 30            # 탄력 (a) 체결 후 30분 이내 도달
    speed: float = 0.02           # 탄력 (b) 5분 전 봉 대비 +2%
    vol_mult: float = 2.0         # 탄력 (c) 같은 시간대 5일 평균 거래량의 2배
    fee: float = 0.001
    slip_reg: float = 0.0005
    slip_ext: float = 0.0015
    fill_after: int = 120         # 신호 봉 시작 + 120초 이후의 첫 봉 = 다음 봉 (bt7 delay=1)
    stale: int = 300              # 그 봉이 예정보다 300초 넘게 늦으면 매수 취소
    seed_usd: float = 10_000_000 / 1330.0
    fx: float = 1330.0


def params_from_config(cfg: dict, plan: str) -> Params:
    """config.json → Params. plan: 'final' | 'base' | 'momentum' (조기 손절 없는 비교안)."""
    r, c = cfg['rules'], cfg['costs']
    fx = float(cfg['fx_krw_per_usd'])
    p = Params(
        name=plan, entry_rise=r['entry_rise'], size=r['size_frac'], tp=r['take_profit'], sl=r['stop_loss'],
        tp2=r['extended']['take_profit'], floor=r['extended']['floor'], trail=r['extended']['trail'],
        early_min=r['early_stop']['minutes'], early_loss=r['early_stop']['loss'],
        fast_min=r['momentum']['fast_minutes'], speed=r['momentum']['speed_5m'], vol_mult=r['momentum']['volume_mult'],
        fee=c['fee_per_side'], slip_reg=c['slippage_regular'], slip_ext=c['slippage_extended'],
        stale=r['stale_fill_seconds'], seed_usd=float(cfg['seed_krw']) / fx, fx=fx,
    )
    if plan == 'base':
        p.cond, p.early_min = 'never', None
    elif plan == 'momentum':
        p.early_min = None
    elif plan != 'final':
        raise ValueError(plan)
    return p


class Context(Protocol):
    def ref_close(self, date: str) -> Optional[tuple]: ...      # 그 거래일의 기준가 (직전 거래일 마지막 정규장 5분봉 종가)
    def close_at(self, t: int) -> Optional[tuple]: ...          # t 에 시작한 봉의 종가 (없으면 None)
    def relvol(self, date: str, minute: int, j: int) -> Optional[float]: ...  # 같은 시간대 5일 평균 대비 거래량 배수 (정규장만)


class Strategy:
    """한 가지 안(최종안 또는 기본안)의 모델 계좌."""

    def __init__(self, p: Params, state: Optional[dict] = None, trades: Optional[list] = None):
        self.p = p
        s = state or {}
        self.cash = float(s.get('cash', p.seed_usd))
        self.pos = s.get('pos')            # 보유: dict(j, q, cost, px, ft, sig, mode, pk, src)
        self.pend = s.get('pend')          # 다음 봉에 체결할 주문
        self.used = {tuple(x) for x in s.get('used', [])}   # (거래일, j): 그날 이미 매수한 종목
        self.eq_peak = float(s.get('eq_peak', p.seed_usd))
        self.mdd = float(s.get('mdd', 0.0))
        self.eq = float(s.get('eq', p.seed_usd))
        self.day_eq = dict(s.get('day_eq', {}))
        self.flows = [list(x) for x in s.get('flows', [])]   # 운용 금액 맞추기(입출금): [[시각, 달러 증감]]
        self.trades = trades if trades is not None else []

    # ----- 저장 -----
    def state(self) -> dict:
        return dict(cash=self.cash, pos=self.pos, pend=self.pend, used=sorted([list(x) for x in self.used]),
                    eq_peak=self.eq_peak, mdd=self.mdd, eq=self.eq, day_eq=self.day_eq, flows=self.flows)

    def flow_total(self, upto_date: str = None) -> float:
        """입출금 합계(달러). upto_date 가 있으면 그 ET 날짜까지."""
        if upto_date is None:
            return sum(d for _, d in self.flows)
        from .timeutil import et_date
        return sum(d for t, d in self.flows if et_date(t) <= upto_date)

    def slip(self, b: Bar) -> float:
        return self.p.slip_reg if b.reg else self.p.slip_ext

    # ----- 탄력 신호 (a) 30분 안 도달 (b) 5분 +2% (c) 거래량 2배 -----
    def momentum(self, b: Bar, j: int, ctx: Context) -> list:
        p = self.p
        if p.cond == 'never':
            return []
        out = []
        if b.t - self.pos['ft'] <= p.fast_min * 60:
            out.append('fast')
        back = ctx.close_at(b.t - 300)
        if back is not None and b.close[j] / back[j] - 1 >= p.speed - EPS:
            out.append('speed')
        rv = ctx.relvol(b.date, b.minute, j)
        if rv is not None and rv >= p.vol_mult:
            out.append('volume')
        return out

    # ----- 한 봉 처리 -----
    def step(self, b: Bar, ctx: Context) -> list:
        p, ev = self.p, []
        s = self.slip(b)
        if self.used and any(d != b.date for d, _ in self.used):
            self.used = {x for x in self.used if x[0] == b.date}   # 지난 날짜는 판단에 쓰이지 않음

        # 1) 직전 봉의 주문 체결
        if self.pend is not None:
            od, self.pend = self.pend, None
            if od['kind'] == 'entry':
                j = od['j']
                late = b.t - od['target']
                if late <= p.stale:
                    price = b.open[j] * (1 + s)
                    q = int(self.cash * p.size // (price * (1 + p.fee)))
                    if q >= 1:
                        c = q * price * (1 + p.fee)
                        self.cash -= c
                        self.pos = dict(j=j, q=q, cost=c, px=price, ft=b.t, sig=od['sig'], mode='base', pk=0.0, src='model')
                        self.used.add((b.date, j))
                        ev.append(dict(type='buy_fill', j=j, t=b.t, px=price, q=q, cost=c, sig=od['sig']))
                    else:
                        ev.append(dict(type='buy_skip', j=j, t=b.t, sig=od['sig'], why='cash'))
                else:
                    ev.append(dict(type='buy_cancel', j=j, t=b.t, sig=od['sig'], late=b.t - od['sig'] - 300))
            elif self.pos is not None:
                A = self.pos
                price = b.open[A['j']] * (1 - s)
                pr = A['q'] * price * (1 - p.fee)
                self.cash += pr
                tr = self._trade(A, b.t, od['sig'], price, pr, od['kind'])
                self.pos = None
                ev.append(dict(type='sell_fill', j=A['j'], t=b.t, trade=tr))

        # 2) 판단 (대기 주문이 없을 때만)
        if self.pend is None:
            target = b.t + p.fill_after
            A = self.pos
            if A is not None:
                j = A['j']
                r = b.close[j] / A['px'] - 1
                kind = None
                if A['mode'] == 'base':
                    if p.early_min is not None and b.t - A['ft'] <= p.early_min * 60 and r <= -p.early_loss + EPS:
                        kind = 'early'
                    elif r >= p.tp - EPS:
                        why = self.momentum(b, j, ctx)
                        if why:
                            A['mode'], A['pk'] = 'ext', r
                            ev.append(dict(type='extend', j=j, t=b.t, close=b.close[j], r=r, why=why, px=A['px']))
                        else:
                            kind = 'tp'
                    elif r <= -p.sl + EPS:
                        kind = 'sl'
                if A['mode'] == 'ext' and kind is None:
                    A['pk'] = max(A['pk'], r)
                    if r >= p.tp2 - EPS:
                        kind = 'tp2'
                    elif r <= p.floor + EPS:
                        kind = 'floor'
                    elif p.trail and (1 + r) <= (1 + A['pk']) * (1 - p.trail) + EPS:
                        kind = 'trail'
                if kind and A.get('snooze', {}).get(kind, 0) > b.t:
                    kind = None     # 내가 [건너뛰기]한 매도 조건: 정한 시간(30분)까지는 다시 알리지 않음
                if kind:
                    self.pend = dict(kind=kind, target=target, sig=b.t)
                    est = A['q'] * b.close[j] * (1 - s) * (1 - p.fee)
                    ev.append(dict(type='sell_signal', j=j, t=b.t, kind=kind, close=b.close[j], r=r, px=A['px'], q=A['q'],
                                   est_pnl=est - A['cost'], cost=A['cost'], again=kind in A.get('skipped', [])))
            else:
                prev = ctx.ref_close(b.date)
                if prev is not None:
                    chg = [b.close[j] / prev[j] - 1 for j in (0, 1)]
                    cand = [j for j in (0, 1) if chg[j] >= p.entry_rise - EPS and (b.date, j) not in self.used]
                    if cand:
                        j = max(cand, key=lambda x: (chg[x], -x))
                        self.pend = dict(kind='entry', j=j, target=target, sig=b.t)
                        est_px = b.close[j] * (1 + s)
                        ev.append(dict(type='buy_signal', j=j, t=b.t, close=b.close[j], ref=prev[j], chg=chg[j],
                                       both=len(cand) == 2, other_chg=chg[1 - j],
                                       est_q=int(self.cash * p.size // (est_px * (1 + p.fee))), budget=self.cash * p.size))

        # 3) 평가액
        A = self.pos
        self.eq = self.cash + (A['q'] * b.close[A['j']] * (1 - s) * (1 - p.fee) if A else 0.0)
        self.eq_peak = max(self.eq_peak, self.eq)
        self.mdd = min(self.mdd, self.eq / self.eq_peak - 1)
        self.day_eq[b.date] = self.eq
        return ev

    def _trade(self, A: dict, exit_t: int, exit_sig: int, price: float, proceeds: float, kind: str) -> dict:
        pnl = proceeds - A['cost']
        tr = dict(etf=SYMBOLS[A['j']], j=A['j'], sig_t=A['sig'], fill_t=A['ft'], exit_sig_t=exit_sig, exit_t=exit_t,
                  entry_px=A['px'], exit_px=price, shares=A['q'], cost=A['cost'], proceeds=proceeds, pnl_usd=pnl,
                  pnl_krw=pnl * self.p.fx, ret=proceeds / A['cost'] - 1, reason=kind, src=A.get('src', 'model'),
                  mode=A.get('mode', 'base'), pk=A.get('pk', 0.0))
        self.trades.append(tr)
        return tr

    # ----- 재생 끝: 남은 보유를 마지막 종가로 평가 (bt7 과 같음) -----
    def mark_open(self, b: Bar) -> None:
        if self.pos is None:
            return
        A, s = self.pos, self.slip(b)
        price = b.close[A['j']] * (1 - s)
        v = A['q'] * price * (1 - self.p.fee)
        self._trade(A, b.t, b.t, price, v, 'unsold_marked')
        self.cash += v
        self.pos = None

    # ----- 실제 체결 반영 -----
    def set_actual_buy(self, j: int, px: float, q: int, t: int, date: str = None) -> dict:
        """내가 실제로 산 값으로 보유를 바꾼다. 같은 종목 모델 보유가 있으면 체결 시각은 유지."""
        p = self.p
        old = self.pos
        cost = q * px * (1 + p.fee)
        if old is not None:
            self.cash += old['cost']
        self.cash -= cost
        keep = old is not None and old['j'] == j
        self.pos = dict(j=j, q=q, cost=cost, px=px, ft=old['ft'] if keep else t, sig=old['sig'] if keep else t,
                        mode=old['mode'] if keep else 'base', pk=old['pk'] if keep else 0.0, src='actual')
        if self.pend is not None and self.pend['kind'] == 'entry':
            self.pend = None
        if not keep:
            from .timeutil import et_date
            self.used.add((date or et_date(t), j))   # date: 그 매수가 속한 거래일 (장 끝난 뒤·데이마켓이면 다음 거래일)
        return self.pos

    def set_actual_sell(self, px: Optional[float], t: int, last_close: Optional[float]) -> Optional[dict]:
        """내가 직접 판 것으로 보유를 닫는다. 가격이 없으면 마지막 종가로 기록."""
        if self.pos is None:
            return None
        A = self.pos
        price = px if px else (last_close or A['px'])
        pr = A['q'] * price * (1 - self.p.fee)
        self.cash += pr
        tr = self._trade(A, t, t, price, pr, 'manual')
        self.pos = None
        self.pend = None
        return tr

    # ----- 알림 버튼: [그대로 했어요] / [건너뛰기] -----
    def respond(self, typ: str, j: int, sig_t: int, action: str, date: str, snooze_sec: int = 1800) -> tuple:
        """typ: 'buy'|'sell', action: 'done'|'skip'. → (결과 문구, 상태가 바뀌었는지)
        버튼을 누르지 않으면 규칙대로(한 것으로) 진행한다. 건너뛰면 내 실제 상태에 맞게 되돌린다."""
        sym = SYMBOLS[j]
        old = '지난 신호라 바뀐 것이 없어요'
        if typ == 'buy':
            pend_hit = self.pend is not None and self.pend['kind'] == 'entry' and self.pend['sig'] == sig_t
            pos_hit = self.pos is not None and self.pos['sig'] == sig_t and self.pos['j'] == j
            tr = next((x for x in reversed(self.trades) if x['sig_t'] == sig_t and x['j'] == j), None)
            if action == 'done':
                if pend_hit:
                    self.pend['confirmed'] = True
                    return f'{sym} 매수 확인 · 다음 5분봉 시가로 보유를 기록할게요', True
                if pos_hit:
                    self.pos['confirmed'] = True
                    return f"{sym} {self.pos['q']}주 @ ${self.pos['px']:.2f} 보유 중으로 기록했어요", True
                return ('이미 매도까지 끝난 신호라 바뀐 것이 없어요' if tr else old), False
            if pend_hit:
                self.pend = None
                self.used.add((date, j))
                return f'{sym} 매수 건너뜀 · 보유 없음 그대로예요. 오늘 {sym} 매수 신호는 더 보내지 않아요', True
            if pos_hit:
                self.cash += self.pos['cost']
                self.pos, self.pend = None, None
                return f'{sym} 매수 건너뜀 · 보유 없음으로 되돌렸어요. 오늘 {sym} 매수 신호는 더 보내지 않아요', True
            if tr is not None and self.pos is None:
                self.cash -= tr['pnl_usd']
                self.trades.remove(tr)
                return f'{sym} 매수 건너뜀 · 그 거래를 기록에서 뺐어요', True
            return old, False
        pend_hit = self.pend is not None and self.pend['kind'] != 'entry' and self.pend['sig'] == sig_t
        tr = next((x for x in reversed(self.trades) if x['exit_sig_t'] == sig_t and x['j'] == j), None)
        if action == 'done':
            if pend_hit:
                self.pend['confirmed'] = True
                return f'{sym} 매도 확인 · 다음 5분봉 시가로 매도를 기록할게요', True
            if tr is not None:
                return f"{sym} {tr['shares']}주 매도 완료로 기록돼 있어요", False
            return old, False
        snooze = f'{sym} 매도 건너뜀 · 계속 보유해요. 매도 조건이 계속 맞으면 {snooze_sec // 60}분 뒤 다시 알려 드려요'
        if pend_hit:
            kind = self.pend['kind']
            self.pend = None
            self._snooze(kind, sig_t + snooze_sec)
            return snooze, True
        if tr is not None and self.trades and tr is self.trades[-1] and self.pos is None:
            self.pos = dict(j=tr['j'], q=tr['shares'], cost=tr['cost'], px=tr['entry_px'], ft=tr['fill_t'], sig=tr['sig_t'],
                            mode=tr.get('mode', 'base'), pk=tr.get('pk', 0.0), src=tr.get('src', 'model'))
            self.cash -= tr['proceeds']
            self.trades.pop()
            if self.pend is not None and self.pend['kind'] == 'entry':
                self.pend = None
            self._snooze(tr['reason'], sig_t + snooze_sec)
            return snooze, True
        if tr is not None:
            return '이미 다음 거래가 진행 중이라 되돌리지 못했어요. 앱에서 보유를 직접 입력해 주세요', False
        return old, False

    def _snooze(self, kind: str, until: int) -> None:
        self.pos.setdefault('snooze', {})[kind] = until
        if kind not in self.pos.setdefault('skipped', []):
            self.pos['skipped'].append(kind)

    def add_shares(self, j: int, px: float, q: int, t: int, date: str = None) -> dict:
        """더 샀어요(추가 매수): 같은 종목이면 수량을 더하고 평단을 다시 계산, 보유가 없으면 새로 보유."""
        if self.pos is None:
            return self.set_actual_buy(j, px, q, t, date)
        A = self.pos
        if A['j'] != j:
            raise ValueError(f"{SYMBOLS[A['j']]}를 보유 중이에요. 규칙은 한 번에 한 종목만 다뤄요")
        add_cost = q * px * (1 + self.p.fee)
        self.cash -= add_cost
        A['px'] = (A['q'] * A['px'] + q * px) / (A['q'] + q)
        A['q'] += q
        A['cost'] += add_cost
        A['src'] = 'actual'
        return A

    # ----- 앱 밖에서 사고판 거래 / 운용 금액 맞추기 -----
    def add_trade(self, j: int, q: int, buy_px: float, sell_px: float, buy_t: int, sell_t: int) -> dict:
        """이미 끝난 거래를 기록에 넣고 손익을 현금에 더한다(수수료는 규칙과 같게 편도 반영)."""
        p = self.p
        cost, proceeds = q * buy_px * (1 + p.fee), q * sell_px * (1 - p.fee)
        A = dict(j=j, q=q, cost=cost, px=buy_px, ft=buy_t, sig=buy_t, mode='base', pk=0.0, src='actual')
        tr = self._trade(A, sell_t, sell_t, sell_px, proceeds, 'manual')
        self.trades.sort(key=lambda x: x['exit_t'])
        self.cash += proceeds - cost
        self._bump(proceeds - cost)
        return tr

    def set_cash(self, usd: float, t: int) -> float:
        """운용 현금을 직접 맞춘다. 차액은 입출금으로 기록해 손익에는 넣지 않는다. → 증감(달러)"""
        delta = usd - self.cash
        self.cash = usd
        self.flows.append([int(t), delta])
        self.eq_peak += delta
        self._bump(delta)
        return delta

    def _bump(self, delta: float) -> None:
        self.eq += delta
        if self.day_eq:
            last = max(self.day_eq)
            self.day_eq[last] += delta

    def reset_position(self) -> None:
        """보유 상태 초기화: 모델 보유를 없었던 일로 하고(매수 금액을 현금으로 되돌림) 대기 주문을 지운다."""
        if self.pos is not None:
            self.cash += self.pos['cost']
        self.pos = None
        self.pend = None

    # ----- 요약 -----
    def summary(self) -> dict:
        pn = [x['pnl_usd'] for x in self.trades]
        cnt = lambda k: sum(x['reason'] == k for x in self.trades)
        return dict(net_krw=(self.cash - self.p.seed_usd) * self.p.fx, trades=len(pn), wins=sum(v > 0 for v in pn),
                    mdd=self.mdd, exits=dict(n_tp=cnt('tp'), n_tp2=cnt('tp2'), n_floor=cnt('floor'), n_trail=cnt('trail'),
                                             n_sl=cnt('sl'), n_early=cnt('early')))
