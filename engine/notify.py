"""ntfy 알림: 한국어 문구 만들기와 보내기.

모든 알림에 KST/ET 시각, 신호 봉 시각, 데이터 지연 시간을 넣고, 누르면 웹앱이 열리게 한다.
우선순위: 매수·매도·보유 연장 4(높음), 하루 시작·점검·입력 확인 3(보통).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .strategy import REASON_KO, SYMBOLS
from .timeutil import WD_KO, bar_label, both, both_short, dur_ko, et_dt, kst_dt

HIGH, NORMAL, LOW = 4, 3, 2
WHY_KO = {'fast': '30분 안 도달', 'speed': '5분 +2%', 'volume': '거래량 2배'}


def px(x: float) -> str:
    return f'{x:,.2f}'


def pct(x: float, nd: int = 1) -> str:
    return f'{x * 100:+.{nd}f}%'.replace('-', '−')


def krw(x: float, sign: bool = True) -> str:
    s = f'{x:+,.0f}원' if sign else f'{x:,.0f}원'
    return s.replace('-', '−')


def footer(sig_t, now: float) -> str:
    if sig_t is None:
        return f'보냄 {both(now)}'
    return f'신호 봉 {bar_label(sig_t)} · 보냄 {both_short(now)} · 지연 {dur_ko(now - (sig_t + 300))}'


def msg(key: str, title: str, lines: list, priority: int, tags: list, app_url: str, now: float, kind: str, plan: str = 'final') -> dict:
    return dict(key=key, title=title, body='\n'.join(x for x in lines if x), priority=priority, tags=tags,
                click=app_url, created=now, kind=kind, plan=plan)


def man(x: float) -> str:
    """원 → '약 504만 원'"""
    return f'약 {x / 10000:,.0f}만 원'


def event_message(ev: dict, p, now: float, app_url: str, plan: str = 'final'):
    """규칙 이벤트 → 알림 (보낼 필요 없는 이벤트면 None). 매수·매도 알림에는 [그대로 했어요]/[건너뛰기] 버튼이 붙는다."""
    sym = SYMBOLS[ev['j']]
    pre = '[기본안] ' if plan != 'final' else ''
    t = ev['t']
    if ev['type'] == 'buy_signal':
        c, q = ev['close'], ev['est_q']
        early_end = t + 300 + (p.early_min or 0) * 60
        lines = [f"👉 {sym} {q}주를 ${px(c)} 부근에 사세요 ({man(q * c * p.fx)})",
                 f"기준가 ${px(ev['ref'])} 대비 {pct(ev['chg'])} (진입선 +{p.entry_rise * 100:g}% 돌파) · 모델 현금의 {int(p.size * 100)}%",
                 f"익절 +{p.tp * 100:g}% ${px(c * (1 + p.tp))} · 손절 −{p.sl * 100:g}% ${px(c * (1 - p.sl))}"]
        if p.early_min:
            lines.append(f"조기손절 −{p.early_loss * 100:g}% ${px(c * (1 - p.early_loss))} "
                         f"({kst_dt(early_end).strftime('%H:%M')} KST / {et_dt(early_end).strftime('%H:%M')} ET까지)")
        if ev.get('both'):
            lines.append(f"두 종목 동시 신호 → 더 많이 오른 {sym} 선택 ({SYMBOLS[1 - ev['j']]} {pct(ev['other_chg'])})")
        lines += ['샀으면 [그대로 샀어요], 안 샀으면 [건너뛰기]를 눌러 주세요. 버튼을 안 누르면 산 것으로 봐요.', footer(t, now)]
        m = msg(f'{plan}:buy:{sym}:{t}', f'{pre}[매수] {sym} {q}주 · ${px(c)} 부근', lines, HIGH, ['green_circle'], app_url, now, 'buy', plan)
        m['resp'] = dict(typ='buy', j=ev['j'], sig=t, q=q, px=c)
        return m
    if ev['type'] == 'extend':
        base, peak = ev['px'], ev['close']
        lines = [f"✋ {sym} 팔지 말고 계속 보유하세요 ({pct(ev['r'])} 도달)",
                 '탄력: ' + ' · '.join(WHY_KO[w] for w in ev['why']) + ' → 연장 모드',
                 f"새 목표 +{p.tp2 * 100:g}% ${px(base * (1 + p.tp2))} · 바닥선 +{p.floor * 100:g}% ${px(base * (1 + p.floor))}",
                 f"추적: 연장 후 최고 종가 대비 −{(p.trail or 0) * 100:g}% (지금 ${px(peak * (1 - (p.trail or 0)))} 이하면 매도)",
                 f"+{p.tp * 100:g}% 예약 매도를 걸어 두셨다면 취소하세요. 체결가 ${px(base)} · 종가 ${px(ev['close'])}",
                 footer(t, now)]
        return msg(f'{plan}:extend:{sym}:{t}', f'{pre}[보유 연장] {sym} 계속 보유', lines, HIGH, ['arrow_double_up'], app_url, now, 'extend', plan)
    if ev['type'] == 'sell_signal':
        q, c = ev['q'], ev['close']
        lines = [f"👉 {sym} {q}주 전부를 ${px(c)} 부근에 파세요 ({man(q * c * p.fx)})",
                 f"이유: {REASON_KO[ev['kind']]} · 체결가 ${px(ev['px'])} 대비 {pct(ev['r'])}",
                 f"모델 손익 약 {krw(ev['est_pnl'] * p.fx)} ({pct(ev['est_pnl'] / ev['cost'])})"]
        if ev.get('again'):
            lines.insert(1, '30분 전에 건너뛴 매도 조건이 아직 맞아서 다시 알려 드려요.')
        lines += ['팔았으면 [그대로 팔았어요], 계속 들고 있으면 [건너뛰기]를 눌러 주세요. 버튼을 안 누르면 판 것으로 봐요.', footer(t, now)]
        title = f"{pre}[매도{'·다시' if ev.get('again') else ''}] {sym} {q}주 · ${px(c)} 부근"
        m = msg(f'{plan}:sell:{sym}:{t}', title, lines, HIGH, ['red_circle'], app_url, now, 'sell', plan)
        m['resp'] = dict(typ='sell', j=ev['j'], sig=t, q=q, px=c)
        return m
    if ev['type'] == 'buy_cancel':
        lines = [f"데이터 공백으로 다음 봉이 {dur_ko(ev['late'])} 늦게 와서 모델 매수를 취소했어요.",
                 '이미 사셨다면 웹앱의 "직접 입력"에서 체결가·수량을 알려 주세요.',
                 footer(ev['sig'], now)]
        return msg(f'{plan}:cancel:{sym}:{ev["sig"]}', f'{pre}[매수 취소] {sym} (모델)', lines, NORMAL, ['warning'], app_url, now, 'cancel', plan)
    return None


def daily_message(date: str, ref, official, p, pos_line: str, early: bool, bounds: dict, now: float, app_url: str, paused: bool) -> dict:
    y, m, d = map(int, date.split('-'))
    import datetime as _d
    wd = WD_KO[_d.date(y, m, d).weekday()]
    lines = []
    if ref:
        for j, s in enumerate(SYMBOLS):
            lines.append(f"{s} 기준 {px(ref[j])} → 진입선 {px(ref[j] * (1 + p.entry_rise))} (+{p.entry_rise * 100:g}%)")
    else:
        lines.append('기준가를 아직 못 구했어요. 데이터가 들어오면 화면에 표시돼요.')
    if official and None not in official:
        lines.append(f"공식 종가 SOXL {px(official[0])} · SOXS {px(official[1])}")
    lines.append(pos_line)
    lines.append(f"프리장 {both_short(bounds['pre'])} 시작 · 애프터 {et_dt(bounds['post_end']).strftime('%H:%M')} ET까지")
    if early:
        lines.append(f"조기폐장일: 정규장 {et_dt(bounds['reg_close']).strftime('%H:%M')} ET에 끝나요.")
    if paused:
        lines.append('일시정지 중이에요.')
    lines.append(footer(None, now))
    return msg(f'daily:{date}', f'[오늘] {m}/{d}({wd}) 기준가·진입선', lines, NORMAL, ['sunrise'], app_url, now, 'daily')


def health_message(key: str, title: str, lines: list, now: float, app_url: str) -> dict:
    return msg(key, f'[점검] {title}', lines + [footer(None, now)], NORMAL, ['warning'], app_url, now, 'health')


def cmd_topic(topic: str) -> str:
    """버튼·웹앱 입력이 들어오는 명령 토픽 (알림 토픽 + '-cmd'). 토픽은 Secret 이라 파일·기록에 쓰지 않는다."""
    return topic + '-cmd'


def decorate(m: dict, server: str, topic: str) -> dict:
    """보내기 직전에만 붙이는 것: 누르면 웹앱이 열리며 이 폰을 연결하는 주소(#t=토픽), 매수·매도 버튼.
    (상태 파일은 공개라서 저장해 두는 알림에는 토픽이 들어가지 않게 한다.)"""
    from urllib.parse import quote
    out = dict(m)
    base = (m.get('click') or '').split('#')[0]
    if base and topic:
        out['click'] = base + '#t=' + quote(topic)
    r = m.get('resp')
    if r and topic:
        url = server.rstrip('/') + '/' + cmd_topic(topic)
        key = f"{r['typ']}:{SYMBOLS[r['j']]}:{r['sig']}"
        word = '샀어요' if r['typ'] == 'buy' else '팔았어요'
        out['actions'] = [
            dict(action='http', label=f'그대로 {word}', url=url, method='POST', clear=True,
                 body=json.dumps(dict(v=1, a='done', k=key), separators=(',', ':'))),
            dict(action='http', label='건너뛰기', url=url, method='POST', clear=True,
                 body=json.dumps(dict(v=1, a='skip', k=key), separators=(',', ':'))),
            dict(action='view', label='다르게 했어요', url=out.get('click', base) + '&in=' + quote(key)),
        ]
    return out


class Ntfy:
    def __init__(self, server: str, topic, token=None, timeout: float = 15.0, log=print, opener=None):
        self.server = server.rstrip('/')
        self.topic = topic
        self.token = token
        self.timeout = timeout
        self.log = log
        self.opener = opener or urllib.request.urlopen

    @property
    def dry(self) -> bool:
        return not self.topic

    def send(self, m: dict) -> None:
        if self.dry:
            self.log(f"[알림 미발송: 토픽 없음] {m['title']}\n{m['body']}")
            return
        m = decorate(m, self.server, self.topic)
        body = dict(topic=self.topic, title=m['title'], message=m['body'], priority=m['priority'], tags=m.get('tags') or [])
        if m.get('actions'):
            body['actions'] = m['actions']
        if m.get('click'):
            body['click'] = m['click']
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        req = urllib.request.Request(self.server + '/', data=json.dumps(body).encode(), headers=headers, method='POST')
        try:
            with self.opener(req, timeout=self.timeout) as f:
                f.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f'ntfy HTTP {e.code}') from None
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError('ntfy ' + type(e).__name__) from None


class NtfyCommands:
    """명령 토픽 읽기: 알림 버튼([그대로 했어요]/[건너뛰기])과 웹앱 입력이 여기로 들어온다."""

    def __init__(self, server: str, topic: str, token=None, timeout: float = 15.0, opener=None):
        self.url = server.rstrip('/') + '/' + cmd_topic(topic)
        self.token = token
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen

    def fetch(self, since: str) -> list:
        """since: 마지막으로 읽은 메시지 id 또는 '12h' 같은 기간. → [dict(id, time, message)]"""
        from urllib.parse import quote
        headers = {'Authorization': 'Bearer ' + self.token} if self.token else {}
        req = urllib.request.Request(f'{self.url}/json?poll=1&since={quote(str(since))}', headers=headers)
        out = []
        with self.opener(req, timeout=self.timeout) as f:
            for line in f.read().decode('utf-8', 'replace').splitlines():
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if j.get('event') == 'message':
                    out.append(dict(id=j.get('id'), time=j.get('time'), message=j.get('message') or ''))
        return out
