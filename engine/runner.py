"""GitHub Actions 에서 도는 긴 실행 루프.

- 1분마다 tick (매분 5초에 시작 → 봉이 끝나고 약 65초 뒤 처리)
- 거래일 03:25 ~ 애프터 종료+5분(ET)만 돈다. 시작이 100분 안이면 기다리고(예약 지연 대비), 아니면 바로 끝낸다.
- 작업 시간 상한(6시간)보다 짧게(기본 345분) 끝내고 다음 실행을 직접 띄운다(workflow_dispatch).
- 상태가 바뀌면(새 봉·입력) 또는 10분마다 data 브랜치에 커밋한다.
- 하루 한 번 워크플로 '사용' API 를 불러 60일 비활성 정책에 대비한다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from .live import LiveEngine
from .notify import Ntfy, NtfyCommands
from .store import DataDir, Git
from .timeutil import both, et_date, et_epoch
from .yahoo import Yahoo

WAIT_MAX = 100 * 60   # GitHub 예약 시작이 1시간 넘게 늦을 때가 있어 일찍 띄워 기다린다


def window(cal, cfg: dict, now: float):
    """→ ('in', 끝 시각) 또는 ('wait', 다음 시작 시각)"""
    hh, mm = map(int, cfg['engine']['window_start_et'].split(':'))
    after = cfg['engine']['window_end_after_post_min'] * 60
    d = et_date(now)
    if cal.is_session(d):
        start, end = et_epoch(d, hh, mm), cal.session_bounds(d)['post_end'] + after
        if now < start:
            return 'wait', start
        if now <= end:
            return 'in', end
    nd = cal.next_session(d)
    return 'wait', et_epoch(nd, hh, mm)


def gh_api(method: str, path: str, body=None, repo: str = None):
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    repo = os.environ.get('GITHUB_REPOSITORY') or repo
    if not token or not repo:
        return None
    req = urllib.request.Request(f'https://api.github.com/repos/{repo}/{path}', method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
                                          'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'soxl-signal-engine'})
    with urllib.request.urlopen(req, timeout=20) as f:
        return f.status


def run_live(cfg: dict, cal, data_path: str, max_minutes: float = None, once: bool = False, use_git: bool = True, log=print) -> int:
    data = DataDir(data_path)
    git = Git(data_path, log) if use_git and os.path.isdir(os.path.join(data_path, '.git')) else None
    ntfy = Ntfy(cfg['notify']['server'], os.environ.get('NTFY_TOPIC') or None, os.environ.get('NTFY_TOKEN') or None, log=log)
    if ntfy.dry:
        log('NTFY_TOPIC 이 없어 알림은 보내지 않고 기록만 해요.')
    e = cfg['engine']
    started = time.time()
    max_sec = (max_minutes or e['max_run_minutes']) * 60
    if git:
        git.pull()
    cmds = NtfyCommands(cfg['notify']['server'], ntfy.topic, ntfy.token) if ntfy.topic else None
    eng = LiveEngine(cfg, cal, data, Yahoo(), ntfy, log=log, run_id=os.environ.get('GITHUB_RUN_ID', 'local'), cmds=cmds)
    last_commit, handoff = 0.0, False

    def commit(now, why):
        nonlocal last_commit
        eng.save()
        if git:
            git.commit_push(f'state {both(now)} ({why})')
        last_commit = now

    # 처음 한 번은 시간과 상관없이 돈다 (실제 체결 입력 반영, 데이터 확인)
    now = time.time()
    eng.tick(now)
    commit(now, 'start')
    while not once:
        if time.time() - started > max_sec:
            handoff = True
            log('작업 시간 상한 전에 다음 실행으로 넘깁니다.')
            break
        now = time.time()
        kind, at = window(cal, cfg, now)
        if kind == 'wait':
            if at - now <= WAIT_MAX and at < started + max_sec:
                log(f'시작까지 기다림: {both(at)}')
                time.sleep(max(1.0, at - now))
            else:
                log(f'루프 끝 (다음 시작 {both(at)}).')
                break
        else:
            poll = e['poll_seconds']
            time.sleep(max(1.0, poll - (time.time() % poll) + 5))
        now = time.time()
        if window(cal, cfg, now)[0] != 'in':
            continue
        if git:
            git.pull()
        eng.tick(now)
        if eng.dirty or now - last_commit > e['commit_every_minutes'] * 60:
            commit(now, 'tick')
    commit(time.time(), 'end')
    if handoff and window(cal, cfg, time.time())[0] == 'in':
        try:
            gh_api('POST', 'actions/workflows/engine.yml/dispatches', {'ref': 'main', 'inputs': {'reason': 'handoff'}}, cfg['repo'])
            log('다음 엔진 실행을 띄웠어요.')
        except Exception as ex:  # noqa: BLE001
            log(f'다음 실행 띄우기 실패 (감시용 cron 이 다시 띄워요): {ex}')
    keepalive(eng, cfg, log)
    return 0


def keepalive(eng: LiveEngine, cfg: dict, log) -> None:
    today = et_date(time.time())
    if eng.st['notices'].get('keepalive') == today:
        return
    for wf in ('engine.yml', 'cmd-watch.yml', 'manual.yml', 'test.yml', 'notify-test.yml'):
        try:
            gh_api('PUT', f'actions/workflows/{wf}/enable', None, cfg['repo'])
        except Exception as ex:  # noqa: BLE001
            log(f'워크플로 사용 설정 확인 실패 {wf}: {ex}')
    eng.st['notices']['keepalive'] = today
    eng.save()
