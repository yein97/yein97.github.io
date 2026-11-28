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


def event_message(ev: dict, p, now: float, app_url: str, plan: str = 'final'):
    """규칙 이벤트 → 알림 (보낼 필요 없는 이벤트면 None)."""
    sym = SYMBOLS[ev['j']]
    pre = '[기본안] ' if plan != 'final' else ''
    t = ev['t']
    if ev['type'] == 'buy_signal':
        c = ev['close']
        early_end = t + 300 + (p.early_min or 0) * 60
        lines = [f"{sym} {px(c)} 부근 매수 (기준 {px(ev['ref'])} 대비 {pct(ev['chg'])})",
                 f"현금 {int(p.size * 100)}% 약 {ev['est_q']}주 (약 ${ev['budget']:,.0f})",
                 f"익절 +{p.tp * 100:g}% {px(c * (1 + p.tp))} · 손절 −{p.sl * 100:g}% {px(c * (1 - p.sl))}"]
        if p.early_min:
            lines.append(f"조기손절 −{p.early_loss * 100:g}% {px(c * (1 - p.early_loss))} "
                         f"({kst_dt(early_end).strftime('%H:%M')} KST / {et_dt(early_end).strftime('%H:%M')} ET까지)")
        if ev.get('both'):
            lines.append(f"두 종목 동시 신호 → 더 많이 오른 {sym} 선택 ({SYMBOLS[1 - ev['j']]} {pct(ev['other_chg'])})")
        lines.append(footer(t, now))
        return msg(f'{plan}:buy:{sym}:{t}', f'{pre}[매수] {sym}', lines, HIGH, ['green_circle'], app_url, now, 'buy', plan)
    if ev['type'] == 'extend':
        base, peak = ev['px'], ev['close']
        lines = [f"{sym} {pct(ev['r'])} 도달 · 팔지 않고 보유 연장",
                 '탄력: ' + ' · '.join(WHY_KO[w] for w in ev['why']),
                 f"새 목표 +{p.tp2 * 100:g}% {px(base * (1 + p.tp2))} · 바닥선 +{p.floor * 100:g}% {px(base * (1 + p.floor))}",
                 f"추적: 연장 후 최고 종가 대비 −{(p.trail or 0) * 100:g}% (지금 {px(peak * (1 - (p.trail or 0)))} 이하면 매도)",
                 f"체결가 {px(base)} · 종가 {px(ev['close'])}",
                 footer(t, now)]
        return msg(f'{plan}:extend:{sym}:{t}', f'{pre}[보유 연장] {sym}', lines, HIGH, ['arrow_double_up'], app_url, now, 'extend', plan)
    if ev['type'] == 'sell_signal':
        lines = [f"이유: {REASON_KO[ev['kind']]}",
                 f"{sym} {px(ev['close'])} 부근 매도 (체결가 {px(ev['px'])} 대비 {pct(ev['r'])})",
                 f"모델 손익 약 {krw(ev['est_pnl'] * p.fx)} ({pct(ev['est_pnl'] / ev['cost'])}) · {ev['q']}주",
                 footer(t, now)]
        return msg(f'{plan}:sell:{sym}:{t}', f'{pre}[매도] {sym}', lines, HIGH, ['red_circle'], app_url, now, 'sell', plan)
    if ev['type'] == 'buy_cancel':
        lines = [f"데이터 공백으로 다음 봉이 {dur_ko(ev['late'])} 늦게 와서 모델 매수를 취소했어요.",
                 "이미 사셨다면 웹앱이나 GitHub의 '실제 체결 입력'으로 체결가·수량을 알려 주세요.",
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
        body = dict(topic=self.topic, title=m['title'], message=m['body'], priority=m['priority'], tags=m.get('tags') or [])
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
