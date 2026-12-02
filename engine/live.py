"""실시간 엔진: 실행될 때마다 마지막으로 처리한 봉 이후의 완성된 봉을 빠짐없이 순서대로 처리한다.

tick(now) 한 번 =
  1) 실제 체결 입력(inbox) 반영
  2) Yahoo 에서 두 종목 5분봉 가져오기 → 완성된 봉만, 시각 맞추기
  3) 새 봉마다: 시장 기억 갱신 → 최종안·기본안 판단 → 알림 만들기
  4) 하루 시작 알림, 점검(데이터 멈춤 / Yahoo 연속 실패 / 늦게 처리된 봉)
  5) 알림 보내기 (중복 방지, 일시정지면 기록만)
이 모듈은 GitHub Actions 와 무관하다(시계·데이터·알림을 바꿔 끼우면 다른 곳에서도 돈다).
"""
from __future__ import annotations

import json
import os
import time

from . import notify as N
from .market import MarketStore
from .strategy import SYMBOLS, Strategy, params_from_config
from .timeutil import both_short, dur_ko, et_date, et_epoch, et_minute, utc_iso
from .yahoo import YahooError, aggregate_1m, align, parse_chart, parse_daily

PLANS = ('final', 'base')
ACTIONS = {'매수 체결': 'buy', '매도 완료': 'sell', '보유 초기화': 'reset', '일시정지': 'pause', '재개': 'resume',
           'buy': 'buy', 'sell': 'sell', 'reset': 'reset', 'pause': 'pause', 'resume': 'resume',
           'done': 'done', 'skip': 'skip', 'trade': 'trade', 'cash': 'cash', 'add': 'add', 'fix': 'buy', '추가 매수': 'add'}
KNOWN_GAP_MIN = (9 * 60 + 15, 9 * 60 + 20, 9 * 60 + 25)   # Yahoo 5분봉에 09:15~09:25 ET 봉이 없다 (기준 데이터도 같음)


def default_state(now: float) -> dict:
    return dict(version=1, created_at=now, updated_at=now, last_bar_t=None, paused=False,
                plans={}, sent={}, outbox=[], alerts=[], commands=[], notices={},
                health=dict(yahoo_alerted=False, stale_key=None, last_ok_at=None, last_error=None),
                engine={}, view={})


class LiveEngine:
    def __init__(self, cfg: dict, cal, data, yahoo, ntfy, log=print, run_id: str = 'local', clock=time.time, cmds=None):
        self.cfg, self.cal, self.data, self.yahoo, self.ntfy, self.log = cfg, cal, data, yahoo, ntfy, log
        self.cmds = cmds          # 명령 토픽(알림 버튼·웹앱 입력) 읽는 곳
        self.clock = clock
        e = cfg['engine']
        self.grace = e['bar_grace_seconds']
        self.app_url = cfg['notify']['app_url']
        now = clock()
        st = data.load('state.json') or default_state(now)
        for k, v in default_state(now).items():
            st.setdefault(k, v)
        self.st = st
        self.market = MarketStore(cal, data.load('market.json') or {}, ref_mode=cfg['reference_price'],
                                  volume_days=cfg['rules']['momentum']['volume_days'])
        trades = data.load('trades.json') or {}
        self.params = {k: params_from_config(cfg, k) for k in PLANS}
        self.plans = {k: Strategy(self.params[k], st['plans'].get(k), trades.get(k, [])) for k in PLANS}
        self.st['engine'].update(run_id=run_id, started_at=now)
        self.dirty = True
        self.late = []
        self._vol_upto = 0   # 이 실행에서 거래량을 이미 읽은 마지막 봉 시각

    # ================= 저장 =================
    def save(self) -> None:
        now = self.clock()
        for k, s in self.plans.items():
            self.st['plans'][k] = s.state()
        self.st['updated_at'] = now
        self.update_view(now)
        self.market.prune(now)
        fx = self.cfg['fx_krw_per_usd']
        self.data.save('state.json', self.st)
        self.data.save('market.json', self.market.to_json())
        self.data.save('trades.json', {k: s.trades for k, s in self.plans.items()})
        eqj = dict(seed_krw=self.cfg['seed_krw'], fx=fx)
        for k, s in self.plans.items():
            eqj[k] = {d: round(v * fx) for d, v in sorted(s.day_eq.items())}
            eqj[k + '_net'] = {d: round((v - s.p.seed_usd - s.flow_total(d)) * fx) for d, v in sorted(s.day_eq.items())}   # 입출금 뺀 손익
        self.data.save('equity.json', eqj)
        self.dirty = False

    # ================= 한 번 돌기 =================
    def tick(self, now: float = None) -> bool:
        now = self.clock() if now is None else now
        self.poll_commands(now)
        self.apply_commands(now)
        got = self.fetch(now)
        if got is not None:
            self.ingest(got, now)
        self.refresh_fx(now)
        self.daily_notice(now)
        self.health(now)
        self.flush(now)
        self.st['engine']['heartbeat_at'] = now
        return self.dirty

    # ----- 데이터 -----
    def fetch(self, now: float):
        last = self.st['last_bar_t']
        rng = '10d' if (last is None or now - last > 1.5 * 86400) else '2d'
        out = []
        for s in SYMBOLS:
            try:
                out.append(self.yahoo.chart(s, rng))
            except YahooError as e:
                self.st['health']['last_error'] = f'{s}: {e}'
                self.log(f'Yahoo 실패 ({s}, 연속 {self.yahoo.fail_streak}번): {e}')
                return None
        self.st['health']['last_ok_at'] = now
        self.st['health']['last_error'] = None
        return out

    def missing_5m(self, L: dict, S: dict, after: int, now: float) -> bool:
        """처리할 차례인 5분 칸 가운데 Yahoo 5분봉에 빠진 칸이 있는지 (09:15~09:25 는 원래 없음)."""
        t = max(after + 300, int(now // 300 * 300) - 2 * 86400)
        while t + 300 + self.grace <= now:
            if (t not in L or t not in S) and et_minute(t) not in KNOWN_GAP_MIN and self.cal.session_name(t) != 'closed':
                return True
            t += 300
        return False

    def fill_from_1m(self, L: dict, S: dict, sl: set, ss: set, after: int, now: float) -> int:
        """Yahoo 5분봉은 19:00~19:55 ET 봉을 주지 않는다. 1분봉으로 5분 칸을 만들어 빈 칸만 채운다."""
        n = 0
        for bars, seen, sym in ((L, sl, SYMBOLS[0]), (S, ss, SYMBOLS[1])):
            try:
                agg, seen1 = aggregate_1m(self.yahoo.chart(sym, '2d', interval='1m'), now, self.grace)
            except YahooError as e:
                self.log(f'1분봉 실패 ({sym}): {e}')
                continue
            for t, b in agg.items():
                if t > after and t not in bars and et_minute(t) not in KNOWN_GAP_MIN:
                    bars[t] = b
                    n += 1
            seen |= {t for t in seen1 if et_minute(t) not in KNOWN_GAP_MIN}
        return n

    def ingest(self, got: list, now: float) -> None:
        (L, sl), (S, ss) = parse_chart(got[0], now, self.grace), parse_chart(got[1], now, self.grace)
        if self.st['last_bar_t'] is not None and self.missing_5m(L, S, self.st['last_bar_t'], now):
            self.fill_from_1m(L, S, sl, ss, self.st['last_bar_t'], now)
        for j, bars in ((0, L), (1, S)):
            for t, b in bars.items():
                if t <= self._vol_upto:
                    continue
                d, m = et_date(t), et_minute(t)
                if self.cal.is_regular(d, m):
                    self.market.ingest_volume(d, m, j, b['v'])
        self._vol_upto = max([self._vol_upto] + [t for t in L if t in S])
        last = self.st['last_bar_t']
        bars = align(self.cal, L, S, sl, ss, last or 0, now)
        if last is None:
            # 처음 시작: 지난 봉은 기억(기준가·거래량·종가)만 하고 판단하지 않는다.
            for b in bars:
                self.market.ingest_bar(b)
            self.st['last_bar_t'] = bars[-1].t if bars else int((now - self.grace) // 300 * 300) - 300
            self.st['bootstrapped_at'] = now
            self.log(f'처음 시작: 지난 봉 {len(bars)}개를 기억만 했어요. 이후 봉부터 판단합니다.')
            self.dirty = True
            return
        for b in bars:
            self.process_bar(b, now)

    def process_bar(self, b, now: float) -> None:
        self.market.ingest_bar(b)
        for name, s in self.plans.items():
            for ev in s.step(b, self.market):
                self.on_event(name, ev, now)
        self.st['last_bar_t'] = b.t
        delay = now - (b.t + 300)
        if delay > self.cfg['engine']['late_bar_minutes'] * 60:
            self.late.append((b.t, delay))
        self.dirty = True

    def on_event(self, plan: str, ev: dict, now: float) -> None:
        if ev['type'] in ('buy_fill', 'sell_fill', 'buy_skip'):
            self.record(plan, ev, now)
            return
        if plan != 'final' and not self.cfg['notify'].get('send_base_plan'):
            return
        m = N.event_message(ev, self.params[plan], now, self.app_url, plan)
        if m:
            self.queue(m)
            r = m.get('resp')
            if r and plan == 'final':   # 버튼 응답을 기다리는 신호 (웹앱에도 버튼을 보여 줌)
                self.st['awaiting'] = dict(key=f"{r['typ']}:{SYMBOLS[r['j']]}:{r['sig']}", typ=r['typ'], sym=SYMBOLS[r['j']],
                                           q=r['q'], px=r['px'], title=m['title'], created=now)

    def record(self, plan: str, ev: dict, now: float) -> None:
        """체결(모델) 기록: 알림은 보내지 않고 기록만."""
        if plan != 'final':
            return
        sym = SYMBOLS[ev['j']]
        if ev['type'] == 'buy_fill':
            text = f"모델 매수 체결 {sym} {ev['q']}주 @ {ev['px']:.4f}"
        elif ev['type'] == 'sell_fill':
            tr = ev['trade']
            text = f"모델 매도 체결 {sym} {tr['shares']}주 @ {tr['exit_px']:.4f} · {N.krw(tr['pnl_krw'])} ({N.REASON_KO[tr['reason']]})"
        else:
            text = f'모델 매수 건너뜀 {sym}: 현금 부족'
        self.log_alert(dict(key=f'fill:{ev["type"]}:{sym}:{ev["t"]}', title='[기록] ' + text, body='', priority=0,
                            created=now, kind='fill', plan=plan), 'record')

    # ----- 알림 -----
    def queue(self, m: dict) -> None:
        if m['key'] in self.st['sent'] or any(x['key'] == m['key'] for x in self.st['outbox']):
            return   # 이미 보낸 신호는 다시 보내지 않는다
        self.st['outbox'].append(m)
        self.dirty = True

    def flush(self, now: float) -> None:
        keep = []
        for m in self.st['outbox']:
            if self.st['paused'] and m['kind'] != 'control':
                status = 'paused'
            else:
                try:
                    self.ntfy.send(m)
                    status = 'dry' if self.ntfy.dry else 'sent'
                except Exception as e:  # noqa: BLE001 - 네트워크 오류는 다음 번에 다시
                    if now - m['created'] < 3600:
                        m['error'] = str(e)
                        keep.append(m)
                        continue
                    status = 'failed'
            self.st['sent'][m['key']] = now
            self.log_alert(m, status)
        self.st['outbox'] = keep
        if len(self.st['sent']) > 600:
            for k in sorted(self.st['sent'], key=self.st['sent'].get)[:-500]:
                del self.st['sent'][k]

    def log_alert(self, m: dict, status: str) -> None:
        self.st['alerts'].append(dict(at=self.clock(), created=m['created'], key=m['key'], kind=m['kind'], plan=m.get('plan', 'final'),
                                      title=m['title'], body=m['body'], priority=m['priority'], status=status))
        self.st['alerts'] = self.st['alerts'][-200:]
        self.dirty = True
        self.log(f"[{status}] {m['title']}" + (('\n  ' + m['body'].replace('\n', '\n  ')) if m['body'] else ''))

    # ----- 하루 시작 -----
    def daily_notice(self, now: float) -> None:
        d = et_date(now)
        if not self.cal.is_session(d) or self.st['notices'].get('daily') == d:
            return
        hh, mm = map(int, self.cfg['notify']['daily_notice_et'].split(':'))
        b = self.cal.session_bounds(d)
        if now < et_epoch(d, hh, mm) or now > b['post_end']:
            return
        self.refresh_official(now)
        p = self.params['final']
        ref = self.market.ref_close(d)
        off = self.market.official.get(self.cal.previous_session(d))
        self.queue(N.daily_message(d, ref, off, p, self.position_line(), self.cal.is_early_close(d), b, now,
                                   self.app_url, self.st['paused']))
        self.st['notices']['daily'] = d
        self.dirty = True

    def refresh_fx(self, now: float) -> None:
        """실제 환율(USD/KRW)을 30분마다 받아 둔다. 웹앱에서 원화 가격을 달러로 바꿀 때 쓴다(모델 손익 환율은 config 고정)."""
        if now - (self.st.get('fx') or {}).get('at', 0) < 1800:
            return
        try:
            meta = (self.yahoo.chart('KRW=X', '5d', interval='1d', prepost=False) or {}).get('meta') or {}
        except YahooError as e:
            self.log(f'환율 실패: {e}')
            return
        rate = meta.get('regularMarketPrice')
        if isinstance(rate, (int, float)) and 500 < rate < 5000:
            self.st['fx'] = dict(rate=float(rate), at=now, quote_t=meta.get('regularMarketTime'))
            self.dirty = True

    def refresh_official(self, now: float) -> None:
        today = et_date(now)
        for j, s in enumerate(SYMBOLS):
            try:
                closes = parse_daily(self.yahoo.chart(s, '5d', interval='1d', prepost=False))
            except YahooError as e:
                self.log(f'공식 종가 실패 {s}: {e}')
                continue
            for d, c in closes.items():
                if d < today:
                    self.market.set_official(d, j, c)

    def position_line(self) -> str:
        s = self.plans['final']
        fx = self.cfg['fx_krw_per_usd']
        A = s.pos
        if not A:
            return f'보유: 없음 (모델 현금 {s.cash * fx / 10000:,.0f}만 원)'
        sym = SYMBOLS[A['j']]
        lb = self.market.last_bar
        last = lb['close'][A['j']] if lb else A['px']
        mode = ' · 연장 모드' if A['mode'] == 'ext' else ''
        src = ' · 실제 체결가' if A.get('src') == 'actual' else ''
        return f"보유: {sym} {A['q']}주 @ {A['px']:.2f} · 최근 {last:.2f} ({N.pct(last / A['px'] - 1)}){mode}{src}"

    # ----- 점검 -----
    def in_session(self, now: float) -> bool:
        return self.cal.session_name(now) in ('pre', 'reg', 'post')

    def health(self, now: float) -> None:
        h = self.st['health']
        # (1) Yahoo 연속 실패
        lim = self.cfg['engine']['yahoo_fail_alert']
        if self.yahoo.fail_streak >= lim and not h['yahoo_alerted'] and self.in_session(now):
            self.queue(N.health_message(f'yahoo:{int(now)}', 'Yahoo 요청 실패',
                                        [f'{self.yahoo.fail_streak}번 연속 실패: {self.yahoo.last_error}',
                                         '신호 판단이 멈춰 있어요. 복구되면 밀린 봉부터 처리해요.'], now, self.app_url))
            h['yahoo_alerted'] = True
        elif self.yahoo.fail_streak == 0 and h['yahoo_alerted']:
            self.queue(N.health_message(f'yahoo-ok:{int(now)}', 'Yahoo 요청 복구', ['다시 데이터를 받고 있어요.'], now, self.app_url))
            h['yahoo_alerted'] = False
        # (2) 장중 데이터 멈춤
        miss = self.missing_since(now)
        stale_lim = self.cfg['engine']['stale_data_minutes'] * 60
        if miss is not None and now - (miss + 300) > stale_lim:
            key = f'stale:{self.st["last_bar_t"]}'
            if h.get('stale_key') != key:
                lb = self.st['last_bar_t']
                self.queue(N.health_message(key, '데이터 갱신 멈춤',
                                            [f'마지막 봉 {both_short(lb) if lb else "없음"}, {dur_ko(now - (miss + 300))}째 새 봉이 없어요.',
                                             'Yahoo 지연이나 거래 공백일 수 있어요. 웹앱에서 마지막 갱신 시각을 확인하세요.'], now, self.app_url))
                h['stale_key'] = key
        elif h.get('stale_key') and miss is None:
            self.queue(N.health_message(f'stale-ok:{self.st["last_bar_t"]}', '데이터 다시 들어옴',
                                        [f'마지막 봉 {both_short(self.st["last_bar_t"])}'], now, self.app_url))
            h['stale_key'] = None
        # (3) 늦게 처리된 봉
        if self.late:
            mx = max(d for _, d in self.late)
            first = self.late[0][0]
            self.queue(N.health_message(f'late:{first}', '봉 처리 지연',
                                        [f'봉 {len(self.late)}개를 늦게 처리했어요 (최대 {dur_ko(mx)} 늦음).',
                                         f'첫 봉 {both_short(first)}. 그동안의 신호는 늦게 도착했을 수 있어요.'], now, self.app_url))
            self.late = []

    def missing_since(self, now: float):
        """세션 중, 이미 완성됐어야 할 봉 가운데 아직 처리 못 한 가장 이른 봉 시각 (없으면 None)."""
        if not self.in_session(now):
            return None
        d = et_date(now)
        b = self.cal.session_bounds(d)
        last = self.st['last_bar_t'] or 0
        t = max(last + 300, b['pre'])
        t -= t % 300
        while t + 300 + self.grace <= now and t < b['post_end']:
            if et_minute(t) not in KNOWN_GAP_MIN:
                return t
            t += 300
        return None

    # ----- 실제 체결 입력: 알림 버튼·웹앱(ntfy 명령 토픽), GitHub manual 워크플로(inbox) -----
    def poll_commands(self, now: float) -> None:
        if self.cmds is None:
            return
        try:
            msgs = self.cmds.fetch(self.st.get('cmd_cursor') or '12h')
        except Exception as e:  # noqa: BLE001 - 다음 번에 다시 읽음
            self.log(f'명령 읽기 실패: {e}')
            return
        seen = self.st.setdefault('cmd_seen', [])
        for m in msgs:
            if not m.get('id') or m['id'] in seen:
                continue
            seen.append(m['id'])
            self.st['cmd_cursor'] = m['id']
            try:
                cmd = json.loads(m['message'])
            except ValueError:
                continue
            if isinstance(cmd, dict) and cmd.get('a'):
                self.run_command(dict(cmd, id=m['id'], at=m.get('time') or now, source='app'), now)
        self.st['cmd_seen'] = seen[-300:]

    def apply_commands(self, now: float) -> None:
        for path, cmd in self.data.inbox():
            self.run_command(dict(cmd, source=cmd.get('source', 'github')), now)
            os.remove(path)

    def run_command(self, cmd: dict, now: float) -> None:
        act = ACTIONS.get(str(cmd.get('action') or cmd.get('a') or '').strip())
        key = cmd.get('k')
        resp = self.st.setdefault('responses', {})
        if act in ('done', 'skip') and key and resp.get(key) == act:
            return      # 같은 버튼을 두 번 누름
        try:
            result = self.apply(cmd, now)
        except Exception as e:  # noqa: BLE001 - 잘못된 입력은 기록하고 넘어감
            result = f'반영 못 함: {e}'
        if act in ('done', 'skip') and key:
            resp[key] = act
            for k in list(resp)[:-200]:
                del resp[k]
        keep = {k: cmd.get(k) for k in ('a', 'action', 'k', 'sym', 'symbol', 'px', 'price', 'q', 'qty', 'source', 'id', 'at')}
        self.st['commands'] = (self.st['commands'] + [dict({k: v for k, v in keep.items() if v not in (None, '')},
                                                             applied_at=now, result=result)])[-100:]
        self.queue(N.msg(f'cmd:{cmd.get("id") or int(now)}', '[반영] ' + result, [self.position_line(), N.footer(None, now)],
                         N.NORMAL, ['memo'], self.app_url, now, 'control'))
        self.dirty = True

    def apply(self, cmd: dict, now: float) -> str:
        act = ACTIONS.get(str(cmd.get('action') or cmd.get('a') or '').strip())
        if act is None:
            raise ValueError(f"알 수 없는 입력 '{cmd.get('action') or cmd.get('a')}'")
        s = self.plans['final']
        key = cmd.get('k')
        sig = None
        try:   # 입력한 시각 (반영이 늦어져도 산·판 시각은 입력 시각으로)
            t_in = int(float(cmd.get('at') or now))
        except (TypeError, ValueError):
            t_in = int(now)
        t_in = min(t_in, int(now))
        if key and str(key).startswith('test:'):
            word = {'done': '그대로 했어요', 'skip': '건너뛰기'}.get(act, act)
            return f'테스트 버튼 "{word}"이 잘 들어왔어요 · 보유는 바뀌지 않아요'
        if key:
            typ, ksym, ksig = str(key).split(':')
            if ksym not in SYMBOLS:
                raise ValueError('알 수 없는 종목')
            sig = int(ksig)
        if act in ('done', 'skip'):
            if sig is None:
                raise ValueError('어느 알림에 대한 응답인지 몰라요')
            snooze = int(self.cfg['notify'].get('resell_after_skip_min', 30)) * 60
            result, _ = s.respond(typ, SYMBOLS.index(ksym), sig, act, et_date(sig), snooze)
            aw = self.st.get('awaiting')
            if aw and aw.get('key') == key:
                self.st['awaiting'] = None
            return result
        if act == 'pause':
            self.st['paused'] = True
            return '일시정지: 알림을 보내지 않고 기록만 해요'
        if act == 'resume':
            self.st['paused'] = False
            return '재개: 알림을 다시 보내요'
        fx = float(self.cfg['fx_krw_per_usd'])
        if act == 'cash':
            krw = float(str(cmd.get('krw') or '').replace(',', '') or 0)
            if not krw > 0:
                raise ValueError('운용 금액(원)을 넣어 주세요')
            delta = s.set_cash(krw / fx, t_in)
            return (f"운용 현금을 {krw:,.0f}원으로 맞췄어요 ({'+' if delta >= 0 else '−'}{abs(delta * fx):,.0f}원은 "
                    f"입출금으로 기록, 손익에는 안 넣어요)")
        if act == 'trade':
            tsym = str(cmd.get('sym') or cmd.get('symbol') or '').upper()
            if tsym not in SYMBOLS:
                raise ValueError('종목은 SOXL 또는 SOXS')
            q = int(float(cmd.get('q') or cmd.get('qty') or 0))
            bpx, spx = float(cmd.get('bpx') or 0), float(cmd.get('spx') or 0)
            if q <= 0 or bpx <= 0 or spx <= 0:
                raise ValueError('수량·산 가격·판 가격을 넣어 주세요')
            st_ = int(float(cmd.get('st') or t_in))
            bt = int(float(cmd.get('bt') or st_))
            tr = s.add_trade(SYMBOLS.index(tsym), q, bpx, spx, min(bt, st_), st_)
            return f"{tsym} {q}주 거래 기록: ${bpx:.2f} → ${spx:.2f} · {N.krw(tr['pnl_krw'])} (현금에 더했어요)"
        if act == 'reset':
            s.reset_position()
            self.st['awaiting'] = None
            return '보유 상태 초기화 (보유·대기 주문 지움)'
        sym = str(cmd.get('symbol') or cmd.get('sym') or '').upper()
        raw_px = str(cmd.get('price') or cmd.get('px') or '').strip()
        price = float(raw_px) if raw_px else None
        if price is not None and not price > 0:
            raise ValueError('가격은 0보다 커야 해요')
        if act == 'add':
            if sym not in SYMBOLS:
                raise ValueError('종목은 SOXL 또는 SOXS')
            q = int(float(cmd.get('qty') or cmd.get('q') or 0))
            if not price or q <= 0:
                raise ValueError('체결가와 수량을 넣어 주세요')
            had = s.pos is not None
            A = s.add_shares(SYMBOLS.index(sym), price, q, t_in // 300 * 300, date=self.decision_session(t_in))
            if self.st.get('awaiting') and self.st['awaiting'].get('typ') == 'buy':
                self.st['awaiting'] = None
            if had:
                return f"{sym} {q}주 @ ${price:.2f} 추가 매수 → 총 {A['q']}주 · 평단 ${A['px']:.2f}"
            return f'{sym} {q}주 @ ${price:.2f} 보유 중으로 기록했어요 · 이후 판단은 이 값 기준'
        if act == 'buy':
            if sym not in SYMBOLS:
                raise ValueError('종목은 SOXL 또는 SOXS')
            q = int(float(cmd.get('qty') or cmd.get('q') or 0))
            if not price or q <= 0:
                raise ValueError('매수 체결가와 수량을 넣어 주세요')
            j = SYMBOLS.index(sym)
            keep = s.pos is not None and s.pos['j'] == j
            s.set_actual_buy(j, price, q, t_in // 300 * 300, date=self.decision_session(t_in))
            if sig is not None and not keep:            # 알림의 '다르게 했어요': 그 신호의 체결로 본다
                s.pos['ft'], s.pos['sig'] = sig + 300, sig
            if self.st.get('awaiting') and (key is None or self.st['awaiting'].get('key') == key):
                self.st['awaiting'] = None
            return f'{sym} {q}주 @ ${price:.2f} 보유 중으로 기록했어요 · 이후 판단은 이 값 기준'
        if act == 'sell':
            if s.pos is None:
                tr = next((x for x in reversed(s.trades) if sig is not None and x['exit_sig_t'] == sig), None)
                if tr is not None and price:      # 이미 매도 기록된 거래의 실제 매도가 고치기
                    new = tr['shares'] * price * (1 - s.p.fee)
                    s.cash += new - tr['proceeds']
                    tr.update(exit_px=price, proceeds=new, pnl_usd=new - tr['cost'], pnl_krw=(new - tr['cost']) * s.p.fx,
                              ret=new / tr['cost'] - 1, src='actual')
                    return f"{tr['etf']} 매도가를 ${price:.2f}로 고쳤어요 · {N.krw(tr['pnl_krw'])}"
                return '보유가 없어 바꿀 것이 없어요'
            lb = self.market.last_bar
            last = lb['close'][s.pos['j']] if lb else None
            tr = s.set_actual_sell(price, t_in, last)
            if self.st.get('awaiting'):
                self.st['awaiting'] = None
            return f"{tr['etf']} {tr['shares']}주 매도 기록 @ ${tr['exit_px']:.2f} · {N.krw(tr['pnl_krw'])}"
        raise ValueError(act)

    def decision_session(self, now: float) -> str:
        """지금 판단 기준이 되는 미국 거래일. 장(애프터)이 끝났거나 휴장이면 다음 거래일.
        → 기준가 = 그 전 거래일 정규장 마지막 5분봉 종가, '오늘 이미 매수'도 그 거래일 기준."""
        d = et_date(now)
        if self.cal.is_session(d) and now <= self.cal.session_bounds(d)['post_end'] + self.cfg['engine']['window_end_after_post_min'] * 60:
            return d
        return self.cal.next_session(d)

    # ----- 화면용 요약 -----
    def update_view(self, now: float) -> None:
        sess_d = self.decision_session(now)
        b = self.cal.session_bounds(sess_d)
        p = self.params['final']
        ref = self.market.ref_close(sess_d)
        refd = self.cal.previous_session(sess_d)
        last = self.st['last_bar_t']
        nxt = (last + 600 + self.grace) if last else None
        if nxt is not None and nxt < b['pre'] + 300 + self.grace:
            nxt = b['pre'] + 300 + self.grace
        fx = self.cfg['fx_krw_per_usd']
        plans = {}
        for k, s in self.plans.items():
            tr = s.trades
            flows = s.flow_total()
            plans[k] = dict(cash_krw=s.cash * fx, eq_krw=s.eq * fx, net_krw=(s.eq - s.p.seed_usd - flows) * fx,
                            principal_krw=(s.p.seed_usd + flows) * fx, flows_krw=flows * fx,
                            trades=len(tr), wins=sum(x['pnl_usd'] > 0 for x in tr), mdd=s.mdd, pos=s.pos, pend=s.pend,
                            used=[SYMBOLS[j] for dd, j in s.used if dd == sess_d])
        self.st['view'] = dict(
            now=now, now_iso=utc_iso(now), session=self.cal.session_name(now), session_date=sess_d, ref_date=refd,
            ref=list(ref) if ref else None, official=self.market.official.get(refd),
            entry_line=[r * (1 + p.entry_rise) for r in ref] if ref else None,
            early_close=self.cal.is_early_close(sess_d), bounds=b, last_bar=self.market.last_bar,
            next_decision_at=nxt, paused=self.st['paused'], plans=plans, ref_mode=self.cfg['reference_price'],
            awaiting=self.st.get('awaiting'), resell_min=int(self.cfg['notify'].get('resell_after_skip_min', 30)),
            fx=self.st.get('fx'))
